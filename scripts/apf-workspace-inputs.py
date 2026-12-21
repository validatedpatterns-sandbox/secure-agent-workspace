"""Prepare NVIDIA APF runtime inputs using an OpenShell gateway's public identity."""

import argparse
import base64
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import os
import re
import secrets
import subprocess
from tempfile import TemporaryDirectory

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, ed25519, rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
import yaml

ROOT = Path(__file__).resolve().parents[1]
GUEST_IDENTITY = (
    "cd ~/.local/state/openshell/tls/jwt && cat kid && printf '\\n' && cat public.pem"
)
LISTENERS = {"admission": "interceptor", "egress": "middleware"}


def certificate(name, key, issuer, issuer_key, is_ca):
    now = datetime.now(timezone.utc)
    valid_from = now - timedelta(minutes=5)
    valid_until = now + timedelta(days=90)
    if issuer is not None:
        valid_from = max(valid_from, issuer.not_valid_before_utc)
        valid_until = min(valid_until, issuer.not_valid_after_utc)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    builder = (
        x509.CertificateBuilder().subject_name(subject)
        .issuer_name(issuer.subject if issuer else subject)
        .public_key(key.public_key()).serial_number(x509.random_serial_number())
               .not_valid_before(valid_from)
               .not_valid_after(valid_until)
        .add_extension(x509.BasicConstraints(ca=is_ca, path_length=0 if is_ca else None), critical=True)
    )
    if not is_ca:
        builder = builder.add_extension(x509.SubjectAlternativeName([x509.DNSName(name)]), critical=False)
        builder = builder.add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
    return builder.sign(issuer_key, hashes.SHA256()).public_bytes(serialization.Encoding.PEM)


def gateway_identity(workspace):
    result = subprocess.run(
        [str(ROOT / "scripts/openshell-saw-vm-ssh.sh"), GUEST_IDENTITY],
        env={**os.environ, "SAW_NS": f"saw-{workspace}", "VM_NAME": workspace},
        capture_output=True, text=True, check=False,
    )
    if result.returncode:
        raise SystemExit("Could not read the gateway public identity. Check VM SSH access.")
    kid, _, pem = result.stdout.partition("\n")
    return validate_identity(kid, pem)


def validate_identity(kid, pem, *, check_fingerprint=False):
    kid, pem = kid.strip(), pem.strip()
    if not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", kid):
        raise SystemExit("Invalid OpenShell gateway signing key ID")
    try:
        key = serialization.load_pem_public_key(pem.encode())
    except ValueError:
        raise SystemExit("Invalid OpenShell gateway public key") from None
    if not isinstance(key, ed25519.Ed25519PublicKey):
        raise SystemExit("OpenShell extension authentication requires an Ed25519 public key")
    if check_fingerprint:
        der = key.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
        if hashlib.sha256(der).hexdigest()[:32] != kid:
            raise SystemExit("The gateway signing key ID does not match its public key")
    return kid, key.public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode()


def kubernetes_gateway_identity(workspace):
    namespace = f"saw-{workspace}"
    gateway = f"{namespace}-gateway"
    name = f"{gateway}-apf-jwt-public"
    try:
        result = subprocess.run(
            ["oc", "get", "configmap", name, "-n", namespace, "-o", "json"],
            capture_output=True, text=True, check=True, timeout=30,
        )
        config = json.loads(result.stdout)
        metadata, data = config["metadata"], config["data"]
        if (config.get("kind") != "ConfigMap" or config.get("immutable") is not True
                or config.get("binaryData") or set(data) != {"kid", "public.pem"}
                or metadata.get("name") != name or metadata.get("namespace") != namespace
                or metadata.get("ownerReferences") or metadata.get("deletionTimestamp")
                or metadata.get("labels", {}).get("saw.redhat.com/gateway-pki") != gateway
                or not all(isinstance(value, str) for value in data.values())):
            raise ValueError()
    except (OSError, ValueError, TypeError, KeyError, AttributeError, subprocess.SubprocessError):
        raise SystemExit(f"Could not read the immutable public gateway identity {namespace}/{name}.") from None
    return validate_identity(data["kid"], data["public.pem"], check_fingerprint=True)


def generate(workspace, output, kid, public_key, *, gateway_id=None, listener_ca=None):
    gateway_id = gateway_id or workspace
    namespace = f"saw-{workspace}"
    host = f"saw-apf.{namespace}.svc.cluster.local"
    if listener_ca is None:
        ca_key = ec.generate_private_key(ec.SECP256R1())
        ca_pem = certificate("SAW APF " + workspace, ca_key, None, ca_key, True)
        ca = x509.load_pem_x509_certificate(ca_pem)
    else:
        ca, ca_key = listener_ca
        ca_pem = ca.public_bytes(serialization.Encoding.PEM)
    document_key = ed25519.Ed25519PrivateKey.generate().private_bytes_raw()
    inputs = {
        "document_signing_seed": b"ed25519:" + base64.b64encode(document_key) + b"\n",
        "token": secrets.token_urlsafe(32).encode() + b"\n",
    }
    for listener, surface in LISTENERS.items():
        key = ec.generate_private_key(ec.SECP256R1())
        inputs[f"{listener}_cert"] = certificate(host, key, ca, ca_key, False)
        inputs[f"{listener}_key"] = key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption(),
        )
        inputs[f"{listener}_trust"] = (
            f'issuer = "openshell-gateway:{gateway_id}"\n'
            f'audience = "urn:openshell:extension:{surface}:{gateway_id}"\n'
            f'kid = "{kid}"\npublic_key_pem = """\n{public_key}"""\n'
            "max_lifetime_secs = 3600\nleeway_secs = 60\n"
        ).encode()

    with TemporaryDirectory(prefix="saw-apf-", dir=output.parent) as temp:
        stage = Path(temp) / "inputs"
        stage.mkdir(mode=0o700)
        for name, data in inputs.items():
            (stage / name).write_bytes(data)
        (stage / "ca.pem").write_bytes(ca_pem)
        (stage / "workspace").write_text(workspace + "\n")
        (stage / "gateway-id").write_text(gateway_id + "\n")
        (stage / "gateway-kid").write_text(kid + "\n")
        (stage / "gateway.pub").write_text(public_key)
        loader = {
            "version": "2.0",
            "backingStore": "vault",
            "secrets": [{
                "name": "apf-runtime", "vaultPrefixes": [f"hub/{namespace}"],
                "fields": [{"name": name, "path": str(output / name)} for name in inputs],
            }],
        }
        (stage / "values-secret.yaml").write_text(yaml.safe_dump(loader, sort_keys=False))
        stage.rename(output)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workspace")
    parser.add_argument("output", type=Path)
    parser.add_argument("--runtime", choices=("vm", "kubernetes"), default="vm")
    parser.add_argument("--listener-ca-cert", type=Path, help="operator's pre-issued public CA certificate")
    parser.add_argument("--listener-ca-key", type=Path, help="offline private key for the listener CA")
    args = parser.parse_args()
    if not re.fullmatch(r"[a-z]([a-z0-9-]{0,17}[a-z0-9])?", args.workspace):
        parser.error("workspace must be a DNS label of at most 19 characters")
    os.umask(0o077)
    output = args.output.expanduser().resolve()
    if output.is_relative_to(ROOT):
        parser.error("put APF runtime keys outside the Git checkout")
    listener_ca = None
    if args.listener_ca_cert or args.listener_ca_key:
        if not args.listener_ca_cert or not args.listener_ca_key:
            parser.error("supply both the listener CA certificate and private key")
        ca_path, key_path = args.listener_ca_cert.resolve(), args.listener_ca_key.resolve()
        if key_path.is_relative_to(ROOT):
            parser.error("put the listener CA private key outside the Git checkout")
        try:
            ca = x509.load_pem_x509_certificate(ca_path.read_bytes())
            key = serialization.load_pem_private_key(key_path.read_bytes(), password=None)
            now = datetime.now(timezone.utc)
            if not isinstance(key, (ec.EllipticCurvePrivateKey, rsa.RSAPrivateKey)):
                raise ValueError()
            if not ca.not_valid_before_utc <= now < ca.not_valid_after_utc:
                raise ValueError()
            if not ca.extensions.get_extension_for_class(x509.BasicConstraints).value.ca:
                raise ValueError()
            if ca.public_key() != key.public_key():
                raise ValueError()
        except (OSError, ValueError, TypeError, x509.ExtensionNotFound):
            parser.error("the listener CA must be a valid certificate and matching EC or RSA private key")
        listener_ca = (ca, key)
    kubernetes = args.runtime == "kubernetes"
    gateway_id = f"saw-{args.workspace}-gateway" if kubernetes else args.workspace
    identity = kubernetes_gateway_identity if kubernetes else gateway_identity
    kid, public_key = identity(args.workspace)
    if output.exists():
        previous_gateway = output / "gateway-id"
        if ((output / "workspace").read_text().strip() != args.workspace
                or (previous_gateway.read_text().strip() if previous_gateway.is_file() else args.workspace) != gateway_id
                or (output / "gateway-kid").read_text().strip() != kid
                or (output / "gateway.pub").read_text() != public_key):
            parser.error("APF inputs trust a different gateway identity. Generate a new input directory.")
        if listener_ca and (output / "ca.pem").read_bytes() != ca.public_bytes(serialization.Encoding.PEM):
            parser.error("APF inputs use a different listener CA. Generate a new input directory.")
    else:
        output.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        generate(args.workspace, output, kid, public_key, gateway_id=gateway_id, listener_ca=listener_ca)
    print(f"APF inputs ready in {output}")


if __name__ == "__main__":
    main()
