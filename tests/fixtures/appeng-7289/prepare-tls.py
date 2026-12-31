"""Create short-lived credentials for the isolated collector, never production.

Run with uv. The output directory must not exist. Keep it outside the
repository and outside the sanitized evidence directory.
"""

import argparse
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID


HOST = "collector.saw-a7289-fixtures.svc.cluster.local"


def prepare(directory):
    directory.mkdir(mode=0o700)
    now = datetime.now(timezone.utc)
    expiry = now + timedelta(days=2)

    def key():
        return rsa.generate_private_key(public_exponent=65537, key_size=2048)

    def name(common_name):
        return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common_name)])

    def certificate(subject, subject_key, issuer, issuer_key, *, ca=False, server=False):
        builder = (x509.CertificateBuilder().subject_name(subject).issuer_name(issuer)
                   .public_key(subject_key.public_key()).serial_number(x509.random_serial_number())
                   .not_valid_before(now - timedelta(minutes=1)).not_valid_after(expiry)
                   .add_extension(x509.BasicConstraints(ca=ca, path_length=0 if ca else None), critical=True)
                   .add_extension(x509.SubjectKeyIdentifier.from_public_key(subject_key.public_key()), critical=False)
                   .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(issuer_key.public_key()), critical=False)
                   .add_extension(x509.KeyUsage(
                       digital_signature=not ca, content_commitment=False,
                       key_encipherment=not ca, data_encipherment=False,
                       key_agreement=False, key_cert_sign=ca, crl_sign=ca,
                       encipher_only=None, decipher_only=None,
                   ), critical=True))
        if not ca:
            builder = builder.add_extension(x509.ExtendedKeyUsage([
                ExtendedKeyUsageOID.SERVER_AUTH if server else ExtendedKeyUsageOID.CLIENT_AUTH,
            ]), critical=False)
        if server:
            builder = builder.add_extension(x509.SubjectAlternativeName([x509.DNSName(HOST)]), critical=False)
        return builder.sign(issuer_key, hashes.SHA256())

    def write(path, data):
        with path.open("xb") as handle:
            os.chmod(path, 0o600)
            handle.write(data)

    def pem(cert):
        return cert.public_bytes(serialization.Encoding.PEM)

    def private_bytes(private_key):
        return private_key.private_bytes(serialization.Encoding.PEM,
                                         serialization.PrivateFormat.PKCS8,
                                         serialization.NoEncryption())

    ca_key, other_key = key(), key()
    ca_name, other_name = name("APPENG-7289 disposable CA"), name("APPENG-7289 untrusted CA")
    ca_cert = certificate(ca_name, ca_key, ca_name, ca_key, ca=True)
    for folder, principal, server in [
        ("collector-tls", HOST, True),
        ("vm-tls", "a7289-v-native-gateway", False),
        ("observer-tls", "a7289-observer-control", False),
    ]:
        target = directory / folder
        target.mkdir(mode=0o700)
        leaf_key = key()
        leaf = certificate(name(principal), leaf_key, ca_name, ca_key, server=server)
        stem = "server" if server else "client"
        write(target / "ca.crt", pem(ca_cert))
        write(target / (stem + ".crt"), pem(leaf))
        write(target / (stem + ".key"), private_bytes(leaf_key))
        if folder == "observer-tls":
            rejected_key = key()
            rejected = certificate(name("a7289-untrusted-control"), rejected_key, other_name, other_key)
            write(target / "untrusted.crt", pem(rejected))
            write(target / "untrusted.key", private_bytes(rejected_key))
    # The signing keys stay in memory. The run does not need them again.
    return {"server_dns": HOST, "expires": expiry.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "scope": "disposable APPENG-7289 collector only", "ca_signing_key_saved": False}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    print(json.dumps(prepare(args.output)))
