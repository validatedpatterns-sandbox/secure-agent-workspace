#!/usr/bin/env python3
"""Validate workspace namespace, Argo and tool-gate evidence from stdin."""

import argparse
import datetime
import json
import re
import sys


def check_namespace(resource, namespace, mode):
    metadata = resource["metadata"]
    labels = metadata.get("labels", {})
    if metadata.get("name") != namespace:
        return ["Namespace evidence has an unexpected name"]
    backend = labels.get("saw.redhat.com/workspace-backend")
    if mode == "vm":
        return [] if backend in (None, "legacy") else ["Namespace is not a VM workspace"]
    gaps = []
    if backend != "upstream" or labels.get("saw.redhat.com/workspace-mode") != mode:
        gaps.append(f"Namespace must identify an OpenShell {mode} workspace")
    if "saw.redhat.com/registration" in labels:
        gaps.append("Namespace has an unexpected enrollment registration label")
    if labels.get("saw.redhat.com/runtime-owner") != namespace:
        gaps.append("OpenShell workspace namespace has no owner fence")
    return gaps


def check_apps(items, namespace, mode):
    names = {namespace, namespace + "-bom"}
    if mode != "vm":
        names.add(namespace + "-gateway")
    by_name = {app["metadata"]["name"]: app for app in items if
               app.get("spec", {}).get("destination", {}).get("namespace") == namespace}
    gaps = [f"Missing Application {name}" for name in sorted(names - by_name.keys())]
    if mode != "vm":
        gaps.extend("Unexpected Application targeting the named workspace" for _ in by_name.keys() - names)
    for name in sorted(names & by_name.keys()):
        app = by_name[name]
        labels = app["metadata"].get("labels", {})
        spec = app.get("spec", {})
        source = spec.get("source", {})
        if mode != "vm" and (labels.get("saw.redhat.com/workspace-backend") != "upstream"
                or labels.get("openshell.pattern/owner") != namespace.removeprefix("saw-")):
            gaps.append(f"Application {name} is not owned by the named OpenShell workspace")
        if name == namespace + "-gateway" and (source.get("path") != "."
                or source.get("repoURL") != "oci://quay.io/ai-openshell/charts/openshell"
                or not re.fullmatch(r"sha256:[a-f0-9]{64}", str(source.get("targetRevision")))):
            gaps.append(f"Application {name} does not use the digest-pinned upstream gateway chart")
        status = app.get("status", {})
        if status.get("sync", {}).get("status") != "Synced" or status.get("health", {}).get("status") != "Healthy":
            gaps.append(f"Application {name} must be Synced and Healthy")
    return gaps


def time_at(value):
    return datetime.datetime.fromisoformat(value.replace("Z", "+00:00"))


def has_local_denial(lines, *, start, user, workspace, sandbox, marker):
    earliest = time_at(start)
    for line in lines:
        try:
            entry = json.loads(line)
            if (time_at(entry["time"]) >= earliest and entry["user"]["username"] == user
                    and entry["workspace"] == workspace and entry["sandbox"] == sandbox
                    and (entry["tool"], entry["decision"], entry["summary"]) == ("exec", "deny", "exec printf " + marker)
                    and re.fullmatch(r"sha256:[0-9a-f]{64}", entry["argsDigest"])):
                return True
        except (KeyError, AttributeError, TypeError, ValueError):
            continue
    return False


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="check", required=True)
    for check in ("namespace", "apps"):
        command = commands.add_parser(check)
        command.add_argument("namespace")
        command.add_argument("--mode", choices=("container", "kata", "vm"), default="container")
    audit = commands.add_parser("audit")
    for arg in ("start", "user", "workspace", "sandbox", "marker"):
        audit.add_argument(arg)
    args = parser.parse_args()
    if args.check in ("namespace", "apps"):
        try:
            evidence = json.load(sys.stdin)
            if args.check == "apps":
                gaps = check_apps(evidence["items"], args.namespace, args.mode)
            else:
                gaps = check_namespace(evidence, args.namespace, args.mode)
        except (KeyError, AttributeError, TypeError, ValueError):
            gaps = ["Could not validate the workspace's Kubernetes evidence"]
        for gap in gaps:
            print(gap, file=sys.stderr)
        return int(bool(gaps))
    return int(not has_local_denial(sys.stdin, start=args.start, user=args.user, workspace=args.workspace,
                                    sandbox=args.sandbox, marker=args.marker))


if __name__ == "__main__":
    raise SystemExit(main())
