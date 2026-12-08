#!/usr/bin/env python3
"""Create the infrastructure EC attestation signer once; never replace a key."""
import argparse
import base64
from datetime import datetime, timedelta, timezone
import json
import re
import subprocess

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--namespace", default="trustee-operator-system")
    parser.add_argument("--name", default="saw-trustee-token")
    args = parser.parse_args()
    for value in (args.namespace, args.name):
        if not re.fullmatch(r"[a-z0-9]([-a-z0-9]*[a-z0-9])?", value):
            parser.error("valid namespace and Secret names required")
    existing = subprocess.run(["oc", "get", "secret", args.name, "-n", args.namespace, "--ignore-not-found",
                               "-o", "jsonpath={.data.tls\\.crt}"], capture_output=True, check=True, text=True)
    if existing.stdout:
        cert = x509.load_pem_x509_certificate(base64.b64decode(existing.stdout, validate=True))
        if not isinstance(cert.public_key(), ec.EllipticCurvePublicKey) or cert.public_key().curve.name != "secp256r1":
            raise SystemExit("Existing attestation certificate is not ECDSA P-256; explicit operator maintenance is required")
        now = datetime.now(timezone.utc)
        before = getattr(cert, "not_valid_before_utc", None)
        after = getattr(cert, "not_valid_after_utc", None)
        if before is None:  # cryptography 41 compatibility
            before, after = cert.not_valid_before.replace(tzinfo=timezone.utc), cert.not_valid_after.replace(tzinfo=timezone.utc)
        if not before <= now < after:
            raise SystemExit("Existing attestation certificate is outside its validity period; explicit operator maintenance is required")
        print("Existing EC attestation signer retained")
        return
    key = ec.generate_private_key(ec.SECP256R1())
    now = datetime.now(timezone.utc)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, args.name)])
    cert = (x509.CertificateBuilder().subject_name(subject).issuer_name(subject).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - timedelta(minutes=5))
            .not_valid_after(now + timedelta(days=90)).add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .sign(key, hashes.SHA256()))
    body = {"apiVersion": "v1", "kind": "Secret", "metadata": {"name": args.name, "namespace": args.namespace},
            "type": "kubernetes.io/tls", "data": {
                "tls.crt": base64.b64encode(cert.public_bytes(serialization.Encoding.PEM)).decode(),
                "tls.key": base64.b64encode(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                                               serialization.NoEncryption())).decode()}}
    # Create, not apply: races fail instead of rotating an existing identity.
    # Private bytes travel only through the child process's stdin.
    subprocess.run(["oc", "create", "-f", "-"], input=json.dumps(body), text=True,
                   check=True, capture_output=True)
    print("EC attestation signer created; record its expiry and plan explicit rotation")


if __name__ == "__main__":
    main()
