#!/usr/bin/env python3
"""Read-only confidential setup check; never installs operators or changes nodes."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "kubernetes-runtime"))
from saw_kubernetes.confidential import ConfidentialError, platform, settings  # noqa: E402


def get(*resource):
    result = subprocess.run(["oc", "--request-timeout=15s", "get", *resource, "-o", "json"],
                            capture_output=True, text=True, timeout=20)
    if result.returncode:
        raise ConfidentialError("cannot read confidential setup prerequisites from the selected cluster")
    return json.loads(result.stdout)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--values", type=Path, default=ROOT / "values-global.yaml")
    parser.add_argument("--ready", action="store_true", help="also require TEE labels and RuntimeClass")
    args = parser.parse_args()
    try:
        conf = settings(yaml.safe_load(args.values.read_text()) or {}, os.environ)
        if not conf["enabled"]:
            return
        version = get("clusterversion", "version").get("status", {}).get("desired", {}).get("version")
        result = platform(conf, version, get("nodes").get("items", []),
                          get("runtimeclasses").get("items", []) if args.ready else (), ready=args.ready)
        print(json.dumps(result, sort_keys=True))
    except (ConfidentialError, OSError, ValueError, subprocess.SubprocessError) as exc:
        message = str(exc) if isinstance(exc, ConfidentialError) else "cannot validate confidential setup inputs"
        raise SystemExit("Confidential preflight: " + message) from None


if __name__ == "__main__":
    main()
