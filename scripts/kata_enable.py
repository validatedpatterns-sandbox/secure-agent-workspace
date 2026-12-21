#!/usr/bin/env python3
"""Turn the Kata runtime on (or off) for a running pattern install.

Sets global.kata.enabled in the Pattern's extraParameters, keeping every other
parameter, so the saw-kata application creates (or removes) the KataConfig.
Either change reboots the plain workers once.
"""
import argparse
import importlib.util
import json
import os
import subprocess
import sys
import time
from pathlib import Path

PATTERN = "secure-agent-workspace"
PATTERN_NS = "patterns-operator"
PATTERNS = "patterns.gitops.hybrid-cloud-patterns.io"
KEY = "global.kata.enabled"
KATACONFIG = "saw-kata-pool"  # charts/saw-kata values.yaml name
# The workers charts/saw-kata puts in the Kata pool (its poolSelector).
# A single-node cluster (overrides/confidential-single-node.example.yaml) names
# its one node explicitly with KATA_SINGLE_NODE, as make kata-worker-check does.
WORKERS = ("node-role.kubernetes.io/worker,!node-role.kubernetes.io/control-plane,"
           "!node-role.kubernetes.io/master")
# Confidential hardware turns saw-kata on by itself (charts/saw-kata saw-kata.enabled).
CONFIDENTIAL_HARDWARE = ("amd-snp", "intel-tdx", "azure-peerpods")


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


def get_json(*args):
    raw = oc("get", *args, "--ignore-not-found", "-o", "json")
    return json.loads(raw) if raw.strip() else None


def mco_problem(operator):
    """The Machine Config Operator's Degraded message, or None when it is healthy."""
    for c in (operator or {}).get("status", {}).get("conditions", []):
        if c.get("type") == "Degraded" and c.get("status") == "True":
            return c.get("message") or "Degraded"
    return None


def kata_state(config):
    """(started, ready, summary) for the KataConfig, or None before Argo creates it."""
    if config is None:
        return None
    status = config.get("status", {})
    nodes = status.get("kataNodes", {})
    total, ready_nodes = nodes.get("nodeCount", 0), nodes.get("readyNodeCount", 0)
    in_progress = any(c.get("type") == "InProgress" and c.get("status") == "True"
                      for c in status.get("conditions", []))
    started = total > 0 or status.get("waitingForMcoToStart") is False
    ready = total > 0 and ready_nodes == total and not in_progress
    return started, ready, f"{ready_nodes}/{total} workers ready" + (", installing" if in_progress else "")


def parameter(pattern, name):
    for p in pattern["spec"].get("extraParameters") or []:
        if p.get("name") == name:
            return str(p.get("value", ""))
    return ""


def confidential_hardware(pattern):
    """The hardware that keeps Kata on whatever global.kata.enabled says, or None."""
    hardware = parameter(pattern, "global.confidential.hardware")
    if parameter(pattern, "global.confidential.enabled") == "true" and hardware in CONFIDENTIAL_HARDWARE:
        return hardware
    return None


def pool():
    """The MachineConfigPool the KataConfig uses: the single node's master pool, else kata-oc."""
    return "master" if single_node() else "kata-oc"


def wait_for_start(timeout=300, sleep=time.sleep, monotonic=time.monotonic):
    """Wait until the KataConfig exists and the MCO has started on it. Returns a
    warning when it doesn't within the timeout; never raises for a slow cluster."""
    deadline = monotonic() + timeout
    while True:
        state = kata_state(get_json("kataconfig", KATACONFIG))
        if state and state[0]:
            return None
        if monotonic() >= deadline:
            if state is None:
                return ("Argo CD has not created the KataConfig yet. Refresh the pattern's "
                        "parent application and check the saw-kata application.")
            problem = mco_problem(get_json("clusteroperator", "machine-config"))
            return ("The KataConfig exists but the Machine Config Operator has not started on it"
                    + (f": {problem}" if problem else f"; check oc get mcp {pool()}."))
        sleep(10)


def schedulable(runtime_class):
    """Ready, schedulable nodes the RuntimeClass's nodeSelector matches."""
    labels = (runtime_class.get("scheduling") or {}).get("nodeSelector") or {}
    if not labels:
        return []
    selector = ",".join(f"{k}={v}" if v else k for k, v in labels.items())
    nodes = json.loads(oc("get", "nodes", "--selector", selector, "-o", "json"))["items"]
    return sorted(n["metadata"]["name"] for n in nodes
                  if not n["spec"].get("unschedulable")
                  and any(c.get("type") == "Ready" and c.get("status") == "True"
                          for c in n["status"].get("conditions", [])))


def report():
    """Print where the installation is; exit 0 only when Kata users can be added."""
    state = kata_state(get_json("kataconfig", KATACONFIG))
    if state is None:
        print("Kata is off (no KataConfig). Turn it on with: make kata-enable")
        return 1
    started, ready, summary = state
    print(f"KataConfig {KATACONFIG}: {summary}")
    runtime_class = get_json("runtimeclass", "saw-kata") if ready else None
    if runtime_class:
        if schedulable(runtime_class):
            print("Kata is ready: add users with deployment: {mode: kata}.")
            return 0
        selector = (runtime_class.get("scheduling") or {}).get("nodeSelector") or {}
        print(f"The runtime is installed, but the saw-kata RuntimeClass selects {selector}, "
              "which no Ready node has, so Kata workspaces can't be scheduled.")
        print("On a single-node cluster, load overrides/kata-single-node.example.yaml "
              "(docs/kata-workspaces.md, \"Single-node clusters\").")
        return 1
    if not started:
        problem = mco_problem(get_json("clusteroperator", "machine-config"))
        print("Waiting for the Machine Config Operator to start" + (f": {problem}" if problem else "."))
    else:
        print("Still installing: the workers reboot one at a time. Check again later.")
    return 1


def single_node():
    return os.environ.get("KATA_SINGLE_NODE", "").strip() or None


def selector():
    node = single_node()
    return f"kubernetes.io/hostname={node}" if node else WORKERS


def kvm_workers(server):
    """Probe the workers the KataConfig will select; fail if any lacks /dev/kvm."""
    path = Path(__file__).with_name("kata_worker_check.py")
    spec = importlib.util.spec_from_file_location("kata_worker_check", path)
    worker_check = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(worker_check)
    try:
        node = single_node()
        if node:
            return worker_check.check(server, f"kubernetes.io/hostname={node}", single_node=node)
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
    parser.add_argument("--status", action="store_true", help="report the installation and exit")
    args = parser.parse_args()
    if args.status:
        raise SystemExit(report())
    enable = not args.disable

    raw = oc("get", PATTERNS, PATTERN, "-n", PATTERN_NS, "--ignore-not-found", "-o", "json")
    if not raw.strip():
        raise SystemExit(f"No Pattern {PATTERN} in {PATTERN_NS}: install the pattern first "
                         "(./pattern.sh make install).")
    pattern = json.loads(raw)
    hardware = confidential_hardware(pattern)
    if not enable and hardware:
        raise SystemExit(f"Kata stays on: confidential containers ({hardware}) need the Kata runtime, "
                         "so turning off global.kata.enabled would not remove it. Nothing changed.")
    patch = edits(pattern, "true" if enable else "false")
    if not patch:
        print(f"Kata is already {'on' if enable else 'off'}.")
        return
    patch_args = ("patch", PATTERNS, PATTERN, "-n", PATTERN_NS, "--type", "json", "--patch-file", "/dev/stdin")
    try:
        oc(*patch_args, "--dry-run=server", body=patch)
    except RuntimeError as exc:
        if "patterns-cr-creation" in str(exc):
            raise SystemExit(f"{exc}\nUse oc auth whoami to check the groups in your current session. "
                             "Ask your platform administrator to make this change with an identity accepted "
                             "by the Patterns operator, or use the Git-managed switch in docs/kata-workspaces.md.") from exc
        raise
    server = oc("whoami", "--show-server").strip()
    if enable:
        check = Path(__file__).with_name("check-sandboxed-operator.py")
        if subprocess.run([sys.executable, str(check)]).returncode:
            raise SystemExit("The OpenShift sandboxed containers operator is not ready yet; "
                             "wait for the pattern install to finish and retry.")
        problem = mco_problem(get_json("clusteroperator", "machine-config"))
        if problem:
            raise SystemExit("The Machine Config Operator is degraded, so the Kata runtime can't "
                             f"be installed until it is fixed: {problem}\nNothing changed.")
        print("Checking the workers for KVM...")
        nodes = kvm_workers(server)
    else:
        nodes = sorted(n["metadata"]["name"] for n in json.loads(
            oc("get", "nodes", "--selector", selector(), "-o", "json"))["items"])
    if not args.yes and not confirm(enable, server, nodes):
        raise SystemExit("Cancelled; nothing changed.")
    oc(*patch_args, body=patch)
    if enable:
        print("Kata is turning on. Waiting for the installation to start (up to 5 minutes)...")
        warning = wait_for_start()
        if warning:
            print(f"WARNING: {warning}")
        else:
            print("The installation has started.")
        print("WAIT before adding Kata users: the workers reboot one at a time, which takes")
        print("about 20 to 40 minutes. Check with: make kata-status")
        print("A Kata user added before it reports ready fails enrollment (KataConfigNotReady).")
        if single_node():
            print("Single node: load overrides/kata-single-node.example.yaml, and give each Kata "
                  f"user's site singleNodeKata: {{nodeName: {single_node()}}} "
                  "(docs/kata-workspaces.md, \"Single-node clusters\").")
    else:
        print("Kata is turning off; the workers reboot once more as the runtime is removed.")


if __name__ == "__main__":
    try:
        main()
    except RuntimeError as exc:
        raise SystemExit(str(exc))
