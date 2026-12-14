#!/usr/bin/env python3
"""Read JSON evidence from stdin and report a named workspace's pilot checks."""

import argparse
import datetime
import json
import re
import sys


def check_apps(items, namespace):
    names = {namespace, namespace + "-gateway", namespace + "-bom"}
    by_name = {app["metadata"]["name"]: app for app in items if
               app.get("spec", {}).get("destination", {}).get("namespace") == namespace}
    gaps = [f"Missing Application {name}" for name in sorted(names - by_name.keys())]
    gaps.extend("Unexpected Application targeting the named workspace" for _ in by_name.keys() - names)
    for name in sorted(names & by_name.keys()):
        app = by_name[name]
        labels = app["metadata"].get("labels", {})
        spec = app.get("spec", {})
        source = spec.get("source", {})
        if labels.get("saw.redhat.com/workspace-backend") != "upstream" or labels.get("openshell.pattern/owner") != namespace.removeprefix("saw-"):
            gaps.append(f"Application {name} is not owned by the named upstream workspace")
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
    apps = commands.add_parser("apps")
    apps.add_argument("namespace")
    audit = commands.add_parser("audit")
    for arg in ("start", "user", "workspace", "sandbox", "marker"):
        audit.add_argument(arg)
    args = parser.parse_args()
    if args.check == "apps":
        try:
            gaps = check_apps(json.load(sys.stdin)["items"], args.namespace)
        except (KeyError, AttributeError, TypeError, ValueError):
            gaps = ["Could not validate the Argo CD Application inventory"]
        for gap in gaps:
            print(gap, file=sys.stderr)
        return int(bool(gaps))
    return int(not has_local_denial(sys.stdin, start=args.start, user=args.user, workspace=args.workspace,
                                    sandbox=args.sandbox, marker=args.marker))


if __name__ == "__main__":
    raise SystemExit(main())
