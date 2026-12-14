#!/usr/bin/env python3
"""Validate and package explicit per-chip SNP VCEKs for Vault/ESO.

Adapted from CoCo c39c7ab1's collection/download/override helpers. No fallback
to every node, no provider material, and no automatic certificate approval.
"""
import argparse
import base64
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
from urllib.parse import parse_qs, urlsplit
import urllib.request

from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.x509.oid import ObjectIdentifier


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        raise ValueError("KDS redirects are not permitted")


def parse_url(url):
    parsed = urlsplit(url)
    match = re.fullmatch(r"/vcek/v1/(Milan|Genoa)/([a-fA-F0-9]{128})", parsed.path)
    query = parse_qs(parsed.query, strict_parsing=True)
    if (parsed.scheme != "https" or parsed.netloc != "kdsintf.amd.com" or parsed.fragment or not match
            or set(query) != {"blSPL", "teeSPL", "snpSPL", "ucodeSPL"}
            or any(len(value) != 1 or not re.fullmatch(r"[0-9]{1,3}", value[0]) or int(value[0]) > 255
                   for value in query.values())):
        raise ValueError("invalid explicit AMD KDS VCEK URL")
    return match[1], match[2].lower(), {key: int(value[0]) for key, value in query.items()}


def fetch(url):
    with urllib.request.build_opener(NoRedirect()).open(url, timeout=30) as response:
        body = response.read(1024 * 1024 + 1)
    if len(body) > 1024 * 1024:
        raise ValueError("KDS response too large")
    return body


def collect(args):
    if not 1 <= args.expected_chips <= 32:
        raise ValueError("a positive bounded chip count is required")
    urls = set()
    for node in args.node:
        if not re.fullmatch(r"[a-z0-9]([-a-z0-9.]*[a-z0-9])?", node):
            raise ValueError("explicit node name required")
        observed = json.loads(subprocess.check_output(["oc", "get", "node", node, "-o", "json"], text=True))
        labels = observed["metadata"]["labels"]
        if labels.get("amd.feature.node.kubernetes.io/snp") != "true":
            raise ValueError("selected node is not labeled SNP-capable")
        probe = Path(__file__).with_name("snp-host-inventory.py").read_text()
        output = subprocess.check_output(["oc", "debug", "node/" + node, "--", "chroot", "/host",
                                          "python3", "-c", probe], text=True, timeout=120)
        inventory = json.loads(output)
        if inventory.get("schemaVersion") != 1 or not isinstance(inventory.get("urls"), list):
            raise ValueError("invalid public host inventory")
        entries = inventory["urls"]
        if not entries or inventory.get("firmwareIdentityCount") != len(entries) or len(set(entries)) != len(entries):
            raise ValueError("invalid host endorsement identity inventory")
        for url in entries:
            parse_url(url)
            urls.add(url)
    if len(urls) != args.expected_chips:
        raise ValueError("collected chip count differs from the approved inventory; collect missing chips explicitly")
    args.output.write_text("\n".join(sorted(urls)) + "\n")


def validate_certificate(der, hwid, tcb, root, intermediate, directory):
    """Verify signatures with an independently supplied AMD root and ASK.

    Trustee independently verifies the certificate, chip ID and report TCB at
    release time. Packaging rejects a cache for a different chip/TCB early.
    """
    cert = x509.load_der_x509_certificate(der)
    hw = cert.extensions.get_extension_for_oid(ObjectIdentifier("1.3.6.1.4.1.3704.1.4")).value.value
    if hw not in (bytes.fromhex(hwid), b"\x04\x40" + bytes.fromhex(hwid)):
        raise ValueError("VCEK hardware ID differs from the requested chip")
    for field, oid in {"blSPL": 1, "teeSPL": 2, "snpSPL": 3, "ucodeSPL": 8}.items():
        encoded = cert.extensions.get_extension_for_oid(ObjectIdentifier("1.3.6.1.4.1.3704.1.3." + str(oid))).value.value
        expected = tcb[field]
        # DER INTEGER, including the required positive-sign octet for >=128.
        value = bytes([expected]) if expected < 128 else bytes([0, expected])
        if encoded != bytes([2, len(value)]) + value:
            raise ValueError("VCEK TCB differs from the requested firmware version")
    pem = directory / "vcek.pem"
    pem.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    subprocess.run(["openssl", "verify", "-CAfile", str(root), "-untrusted", str(intermediate), str(pem)],
                   capture_output=True, check=True, timeout=15)


def download(args):
    entries = [line.strip() for line in args.urls.read_text().splitlines() if line.strip()]
    if not 1 <= args.expected_chips <= 32 or len(set(entries)) != len(entries) or len(entries) != args.expected_chips:
        raise ValueError("URL list must contain every approved chip exactly once")
    args.output.mkdir(parents=True, exist_ok=False)
    records = []
    chips = set()
    for url in entries:
        product, hwid, tcb = parse_url(url)
        if hwid in chips:
            raise ValueError("duplicate chip identity")
        chips.add(hwid)
        directory = args.output / hwid
        directory.mkdir()
        der = fetch(url)
        validate_certificate(der, hwid, tcb, args.amd_root, args.amd_ask, directory)
        (directory / "vcek.der").write_bytes(der)
        records.append({"hwid": hwid, "product": product, "tcb": tcb,
                        "sha256": hashlib.sha256(der).hexdigest(), "file": hwid + "/vcek.der"})
    (args.output / "manifest.json").write_text(json.dumps({"schemaVersion": 1, "chips": records}, indent=2) + "\n")


def package(args):
    manifest = json.loads((args.directory / "manifest.json").read_text())
    if (manifest.get("schemaVersion") != 1 or not 1 <= len(manifest["chips"]) <= 32
            or not re.fullmatch(r"[a-zA-Z0-9_-]+(/[a-zA-Z0-9_-]+)*", args.vault_prefix)):
        raise ValueError("invalid chip manifest or Vault prefix")
    overrides, secrets = [], []
    seen = set()
    for record in manifest["chips"]:
        hwid = record["hwid"]
        if (not re.fullmatch(r"[a-f0-9]{128}", hwid) or record["file"] != hwid + "/vcek.der"
                or hwid in seen):
            raise ValueError("invalid chip manifest")
        seen.add(hwid)
        der = (args.directory / record["file"]).read_bytes()
        if hashlib.sha256(der).hexdigest() != record["sha256"]:
            raise ValueError("VCEK cache changed after verification")
        name = "saw-vcek-" + hashlib.sha256(hwid.encode()).hexdigest()[:32]
        path = args.vault_prefix.rstrip("/") + "/" + name
        overrides.append({"hwid": hwid, "secretName": name, "vaultPath": path})
        secrets.append({"path": path, "data": {"vcek.der": base64.b64encode(der).decode()}})
    args.output.write_text(json.dumps({"trustee": {"configuration": {"snpVcekSecrets": overrides}}}, indent=2) + "\n")
    # Public certificates only. Pipe this JSON to an authenticated Vault import
    # process; do not put an administrator token in argv or in this file.
    args.vault_data.write_text(json.dumps(secrets, indent=2) + "\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    command = commands.add_parser("collect")
    command.add_argument("--node", action="append", required=True)
    command.add_argument("--expected-chips", type=int, required=True)
    command.add_argument("--output", type=Path, required=True)
    command.set_defaults(run=collect)
    command = commands.add_parser("download")
    command.add_argument("--urls", type=Path, required=True)
    command.add_argument("--expected-chips", type=int, required=True)
    command.add_argument("--amd-root", type=Path, required=True)
    command.add_argument("--amd-ask", type=Path, required=True)
    command.add_argument("--output", type=Path, required=True)
    command.set_defaults(run=download)
    command = commands.add_parser("package")
    command.add_argument("--directory", type=Path, required=True)
    command.add_argument("--vault-prefix", required=True)
    command.add_argument("--output", type=Path, required=True)
    command.add_argument("--vault-data", type=Path, required=True)
    command.set_defaults(run=package)
    args = parser.parse_args()
    try:
        args.run(args)
    except (ValueError, KeyError, OSError, subprocess.SubprocessError, x509.ExtensionNotFound):
        print("VCEK collection/verification rejected; inspect the approved chip inventory, chain and TCB", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
