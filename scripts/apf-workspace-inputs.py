"""Prepare NVIDIA APF runtime inputs using an OpenShell gateway's public identity."""

import argparse
import base64
from datetime import datetime, timedelta, timezone
from pathlib import Path
import os
import re
import secrets
import subprocess
from tempfile import TemporaryDirectory

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, ed25519
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
import yaml

ROOT = Path(__file__).resolve().parents[1]
GUEST_IDENTITY = (
    "cd ~/.local/state/openshell/tls/jwt && cat kid && printf '\\n' && cat public.pem"
)
LISTENERS = {"admission": "interceptor", "egress": "middleware"}


def certificate(name, key, issuer, issuer_key, is_ca):
    now = datetime.now(timezone.utc)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    builder = (
        x509.CertificateBuilder().subject_name(subject)
        .issuer_name(issuer.subject if issuer else subject)
        .public_key(key.public_key()).serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=90))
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
    kid, pem = kid.strip(), pem.strip()
    if not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", kid):
        raise SystemExit("Invalid OpenShell gateway signing key ID")
    try:
        key = serialization.load_pem_public_key(pem.encode())
    except ValueError:
        raise SystemExit("Invalid OpenShell gateway public key") from None
    if not isinstance(key, ed25519.Ed25519PublicKey):
        raise SystemExit("OpenShell extension authentication requires an Ed25519 public key")
    return kid, key.public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode()


def generate(workspace, output, kid, public_key):
    namespace = f"saw-{workspace}"
    host = f"saw-apf.{namespace}.svc.cluster.local"
    ca_key = ec.generate_private_key(ec.SECP256R1())
    ca_pem = certificate("SAW APF " + workspace, ca_key, None, ca_key, True)
    ca = x509.load_pem_x509_certificate(ca_pem)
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
            f'issuer = "openshell-gateway:{workspace}"\n'
            f'audience = "urn:openshell:extension:{surface}:{workspace}"\n'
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
    args = parser.parse_args()
    if not re.fullmatch(r"[a-z]([a-z0-9-]{0,17}[a-z0-9])?", args.workspace):
        parser.error("workspace must be a DNS label of at most 19 characters")
    os.umask(0o077)
    output = args.output.expanduser().resolve()
    if output.is_relative_to(ROOT):
        parser.error("put APF runtime keys outside the Git checkout")
    kid, public_key = gateway_identity(args.workspace)
    if output.exists():
        if ((output / "workspace").read_text().strip() != args.workspace
                or (output / "gateway-kid").read_text().strip() != kid
                or (output / "gateway.pub").read_text() != public_key):
            parser.error("APF inputs trust a different gateway identity. Generate a new input directory.")
    else:
        output.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        generate(args.workspace, output, kid, public_key)
    print(f"APF inputs ready in {output}")


if __name__ == "__main__":
    main()
