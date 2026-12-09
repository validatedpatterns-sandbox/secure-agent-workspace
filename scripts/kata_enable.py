#!/usr/bin/env python3
"""Turn the Kata runtime on (or off) for a running pattern install.

Sets global.kata.enabled in the Pattern's extraParameters, keeping every other
parameter, so the saw-kata application creates (or removes) the KataConfig.
Either change reboots the plain workers once.
"""
import argparse
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

PATTERN = "secure-agent-workspace"
PATTERN_NS = "patterns-operator"
PATTERNS = "patterns.gitops.hybrid-cloud-patterns.io"
KEY = "global.kata.enabled"
# The workers charts/saw-kata puts in the Kata pool (its poolSelector).
WORKERS = ("node-role.kubernetes.io/worker,!node-role.kubernetes.io/control-plane,"
           "!node-role.kubernetes.io/master")


def oc(*args, body=None):
    result = subprocess.run(["oc", "--request-timeout=30s", *args], text=True, capture_output=True,
                            input=json.dumps(body) if body is not None else None)
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or "OpenShift API request failed")
    return result.stdout


def edits(pattern, value):
    """JSON patch that sets KEY to value and leaves the other parameters alone."""
    spec = pattern["spec"]
    params = spec.get("extraParameters") or []
    out = [{"op": "test", "path": "/metadata/uid", "value": pattern["metadata"]["uid"]}]
    if "extraParameters" not in spec or spec["extraParameters"] is None:
        out.append({"op": "add", "path": "/spec/extraParameters", "value": []})
    matches = [i for i, p in enumerate(params) if p.get("name") == KEY]
    if len(matches) > 1:
        raise RuntimeError(f"the Pattern sets {KEY} more than once; fix it by hand")
    if not matches:
        out.append({"op": "add", "path": "/spec/extraParameters/-", "value": {"name": KEY, "value": value}})
    elif params[matches[0]].get("value") != value:
        out.append({"op": "replace", "path": f"/spec/extraParameters/{matches[0]}/value", "value": value})
    else:
        return []
    return out


def kvm_workers(server):
    """Probe the workers the KataConfig will select; fail if any lacks /dev/kvm."""
    path = Path(__file__).with_name("kata_worker_check.py")
    spec = importlib.util.spec_from_file_location("kata_worker_check", path)
    worker_check = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(worker_check)
    try:
        return worker_check.check(server, WORKERS)
    except (ValueError, KeyError, OSError, subprocess.CalledProcessError) as exc:
        raise SystemExit(f"Kata can't run on these workers: {exc}\n"
                         "Kata needs KVM on every plain worker (bare metal or nested "
                         "virtualization). Nothing changed.")


def confirm(enable, server, nodes):
    action = "install the Kata runtime on" if enable else "remove the Kata runtime from"
    print(f"Cluster: {server}")
    print(f"This will {action} these workers: {', '.join(nodes) or 'none'}")
    print("Each reboots once, one at a time; workloads on it are drained first.")
    if not sys.stdin.isatty():
        raise SystemExit("Not a terminal: re-run with YES=1 to confirm.")
    return input("Type yes to continue: ").strip() == "yes"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--disable", action="store_true", help="turn Kata off instead")
    parser.add_argument("--yes", action="store_true", help="do not ask for confirmation")
    args = parser.parse_args()
    enable = not args.disable

    raw = oc("get", PATTERNS, PATTERN, "-n", PATTERN_NS, "--ignore-not-found", "-o", "json")
    if not raw.strip():
        raise SystemExit(f"No Pattern {PATTERN} in {PATTERN_NS}: install the pattern first "
                         "(./pattern.sh make install).")
    pattern = json.loads(raw)
    patch = edits(pattern, "true" if enable else "false")
    if not patch:
        print(f"Kata is already {'on' if enable else 'off'}.")
        return
    server = oc("whoami", "--show-server").strip()
    if enable:
        check = Path(__file__).with_name("check-sandboxed-operator.py")
        if subprocess.run([sys.executable, str(check)]).returncode:
            raise SystemExit("The OpenShift sandboxed containers operator is not ready yet; "
                             "wait for the pattern install to finish and retry.")
        print("Checking the workers for KVM...")
        nodes = kvm_workers(server)
    else:
        nodes = sorted(n["metadata"]["name"] for n in json.loads(
            oc("get", "nodes", "--selector", WORKERS, "-o", "json"))["items"])
    if not args.yes and not confirm(enable, server, nodes):
        raise SystemExit("Cancelled; nothing changed.")
    oc("patch", PATTERNS, PATTERN, "-n", PATTERN_NS, "--type", "json", "--patch-file", "/dev/stdin",
       body=patch)
    if enable:
        print("Kata is turning on. The saw-kata application creates the KataConfig; follow it with:")
        print("  oc get kataconfig saw-kata-pool -w")
        print("  oc get mcp")
        print("When the KataConfig reports installed, add users with deployment: {mode: kata}.")
    else:
        print("Kata is turning off; the workers reboot once more as the runtime is removed.")


if __name__ == "__main__":
    try:
        main()
    except RuntimeError as exc:
        raise SystemExit(str(exc))
