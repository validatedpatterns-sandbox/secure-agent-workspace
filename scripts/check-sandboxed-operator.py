#!/usr/bin/env python3
"""Check the OpenShift Sandboxed Containers installation without changing it."""
import argparse
import json
import subprocess


OSC_NAMESPACE = "openshift-sandboxed-containers-operator"
OSC_API = "/apis/operators.coreos.com/v1alpha1/namespaces/" + OSC_NAMESPACE
OSC_SUBSCRIPTIONS_PATH = OSC_API + "/subscriptions"
OSC_CSVS_PATH = OSC_API + "/clusterserviceversions"


def sandboxed_operator_ready(subscriptions, csvs):
    """Require the OSC Subscription's installed CSV, not a leftover Kata CRD."""
    if not isinstance(subscriptions, list) or not isinstance(csvs, list):
        return False
    installed = set()
    for csv in csvs:
        if not isinstance(csv, dict):
            continue
        metadata, status = csv.get("metadata") or {}, csv.get("status") or {}
        if (isinstance(metadata, dict) and isinstance(status, dict)
                and metadata.get("namespace") == OSC_NAMESPACE
                and not metadata.get("deletionTimestamp")
                and status.get("phase") == "Succeeded"):
            name = metadata.get("name")
            if isinstance(name, str):
                installed.add(name)
    for subscription in subscriptions:
        if not isinstance(subscription, dict):
            continue
        metadata = subscription.get("metadata") or {}
        spec, status = subscription.get("spec") or {}, subscription.get("status") or {}
        if not all(isinstance(value, dict) for value in (metadata, spec, status)):
            continue
        if (metadata.get("namespace") != OSC_NAMESPACE or metadata.get("deletionTimestamp")
                or spec.get("name") != "sandboxed-containers-operator"):
            continue
        conditions = status.get("conditions") or []
        if not isinstance(conditions, list) or any(
                isinstance(item, dict) and item.get("status") == "True"
                and item.get("type") in {"ResolutionFailed", "InstallPlanFailed"}
                for item in conditions):
            continue
        name = status.get("installedCSV")
        if isinstance(name, str) and name in installed:
            return True
    return False


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--context", help="Kubernetes context; does not change the current context")
    args = parser.parse_args()
    command = ["oc"] + (["--context", args.context] if args.context else [])
    facts = []
    try:
        for path in (OSC_SUBSCRIPTIONS_PATH, OSC_CSVS_PATH):
            result = subprocess.run([*command, "get", "--raw", path], capture_output=True,
                                    text=True, timeout=30, check=True)
            payload = json.loads(result.stdout)
            facts.append(payload.get("items") if isinstance(payload, dict) else None)
        ready = sandboxed_operator_ready(*facts)
    except (OSError, ValueError, subprocess.SubprocessError):
        ready = False
    if not ready:
        print("SandboxedContainersUnavailable: install the sandboxed-containers-operator "
              "Subscription in openshift-sandboxed-containers-operator and wait for its "
              "installed CSV to reach Succeeded (docs/kata-workspaces.md).")
        return 1
    print("OpenShift sandboxed containers Operator: Succeeded. "
          "KataConfig and worker/runtime readiness are checked separately.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
