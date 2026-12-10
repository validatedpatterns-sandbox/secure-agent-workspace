#!/usr/bin/env python3
"""Build deterministic measured initdata from an explicitly approved guest policy.

No policy, image, certificate or credential is fetched from a live guest.
The supplied policy must be generated/reviewed for the actual OCI requests.
"""
import argparse
import base64
import gzip
import hashlib
import json
from pathlib import Path
import re
import ssl
import sys
import tomllib
from urllib.parse import urlsplit


def generate(hardware, url, ca, policy, policy_sha256):
    parsed = urlsplit(url)
    if (hardware not in {"amd-snp", "intel-tdx", "azure-peerpods"}
            or parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password
            or parsed.path not in ("", "/") or parsed.query or parsed.fragment or parsed.port not in (None, 443)):
        raise ValueError("a verified HTTPS KBS origin on port 443 is required")
    ssl.create_default_context(cadata=ca)
    if hashlib.sha256(policy.encode()).hexdigest() != policy_sha256:
        raise ValueError("guest policy digest does not match its approval")
    # Reject the prototype's unrestricted policy. This is an additional guard;
    # it cannot replace review/tests of the generated OCI policy.
    for request in ("ExecProcessRequest", "SetPolicyRequest", "CreateContainerRequest", "CopyFileRequest"):
        if re.search(r"(?m)^\s*(?:default\s+)?" + request + r"\s*(?::=|=)\s*true\s*$", policy):
            raise ValueError("unrestricted guest request in measured policy")
    if "package agent_policy" not in policy or "CreateContainerRequest" not in policy:
        raise ValueError("a reviewed agent policy with container authorization is required")
    aa = '[token_configs.coco_as]\nurl = ' + json.dumps(url.rstrip("/")) + '\n'
    aa += '[token_configs.kbs]\nurl = ' + json.dumps(url.rstrip("/")) + '\ncert = ' + json.dumps(ca) + '\n'
    cdh = "socket = 'unix:///run/confidential-containers/cdh.sock'\ncredentials = []\n[kbc]\nname = 'cc_kbc'\n"
    cdh += 'url = ' + json.dumps(url.rstrip("/")) + '\nkbs_cert = ' + json.dumps(ca) + '\n'
    # JSON strings are valid TOML basic strings. Use exact, deterministic bytes.
    toml = 'algorithm = "sha256"\nversion = "0.1.0"\n\n[data]\n'
    for name, content in (("aa.toml", aa), ("cdh.toml", cdh), ("policy.rego", policy)):
        toml += json.dumps(name) + ' = ' + json.dumps(content) + '\n'
    tomllib.loads(toml)
    raw = toml.encode()
    digest = hashlib.sha256(raw).digest()
    pcr08 = hashlib.sha256(bytes(32) + digest).hexdigest()
    init_data = {"amd-snp": digest.hex(), "intel-tdx": (digest + bytes(16)).hex(),
                 "azure-peerpods": pcr08}[hardware]
    return raw, {"hardware": hardware, "initdataSHA256": digest.hex(),
                 "pcr08": pcr08, "initData": init_data,
                 "policySHA256": policy_sha256,
                 "annotation": base64.b64encode(gzip.compress(raw, mtime=0)).decode()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hardware", required=True, choices=("amd-snp", "intel-tdx", "azure-peerpods"))
    parser.add_argument("--kbs-url", required=True)
    parser.add_argument("--ca", type=Path, required=True)
    parser.add_argument("--policy", type=Path, required=True)
    parser.add_argument("--policy-sha256", required=True)
    parser.add_argument("--output", type=Path, required=True, help="new directory for public measured artifacts")
    args = parser.parse_args()
    try:
        raw, manifest = generate(args.hardware, args.kbs_url, args.ca.read_text(), args.policy.read_text(), args.policy_sha256)
        args.output.mkdir(parents=True, exist_ok=False)
        (args.output / "initdata.toml").write_bytes(raw)
        (args.output / "initdata.json").write_text(json.dumps(manifest, indent=2) + "\n")
    except (ValueError, OSError):
        print("Initdata rejected: check the origin, CA, policy approval and output path", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
