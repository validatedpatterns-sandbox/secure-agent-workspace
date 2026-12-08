#!/usr/bin/env python3
"""Assemble reviewed public measurement outputs; never approve guest observations."""
import argparse
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "charts/saw-trustee/files"))
from configure import canonical, validate_bundle
from bridge import BridgeError


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bridge-config", type=Path, required=True, help="public config.json rendered by saw-trustee")
    parser.add_argument("--firmware", type=Path, required=True, help="reviewed veritas reference JSON")
    parser.add_argument("--registrations", type=Path, required=True, help="explicit registration/initdata approvals JSON")
    parser.add_argument("--hardware", required=True, choices=("amd-snp", "intel-tdx", "azure-peerpods"))
    parser.add_argument("--release-image", required=True, help="exact OCP release image digest")
    parser.add_argument("--source-revision", required=True)
    parser.add_argument("--expires", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        bridge = json.loads(args.bridge_config.read_text())
        config = {"hardware": args.hardware, "resources": bridge["resources"]}
        bundle = {"schemaVersion": 1, "hardware": args.hardware, "releaseImage": args.release_image,
                  "sourceRevision": args.source_revision, "expires": args.expires,
                  "referenceValues": json.loads(args.firmware.read_text()),
                  "registrations": json.loads(args.registrations.read_text())}
        validate_bundle(bundle, config)
        raw = canonical(bundle).encode()
        with args.output.open("xb") as output:
            output.write(raw)
        print("referenceSHA256=" + hashlib.sha256(raw).hexdigest())
    except (BridgeError, ValueError, KeyError, TypeError, OSError):
        print("Reference bundle rejected: review complete hardware and registration approvals", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
