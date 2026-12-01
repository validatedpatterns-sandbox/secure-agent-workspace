#!/usr/bin/env python3
"""Read-only OSC installation check; uses the same gate as workspace enrollment."""
import argparse
import importlib.util
import json
from pathlib import Path
import subprocess


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--context", help="Kubernetes context; does not change the current context")
    args = parser.parse_args()
    source = Path(__file__).resolve().parents[1] / "charts/saw-users/files/preflight.py"
    spec = importlib.util.spec_from_file_location("preflight", source)
    preflight = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(preflight)
    command = ["oc"] + (["--context", args.context] if args.context else [])
    facts = []
    try:
        for path in (preflight.OSC_SUBSCRIPTIONS_PATH, preflight.OSC_CSVS_PATH):
            result = subprocess.run([*command, "get", "--raw", path], capture_output=True,
                                    text=True, timeout=30, check=True)
            facts.append(json.loads(result.stdout).get("items"))
        ready = preflight.sandboxed_operator_ready(*facts)
    except (OSError, ValueError, subprocess.SubprocessError):
        ready = False
    if not ready:
        print("SandboxedContainersUnavailable: install the sandboxed-containers-operator "
              "Subscription in openshift-sandboxed-containers-operator and wait for its "
              "installed CSV to reach Succeeded (docs/kata-workspaces.md).")
        return 1
    print("OpenShift sandboxed containers Operator: Succeeded. "
          "KataConfig and worker/runtime readiness are checked separately during enrollment.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
