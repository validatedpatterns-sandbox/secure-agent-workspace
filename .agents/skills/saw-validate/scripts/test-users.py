#!/usr/bin/env python3
"""Add or remove the validation users.

  test-users.py add --users vm:valvm,container:valpod,kata:valkata \
      --profile data-science [--subject valpod=<sub> ...] \
      [--generation valpod=2] [--custom-url https://host/v1 --model <name>] [--file overrides/saw-users.yaml]
  test-users.py remove [--file overrides/saw-users.yaml]
  test-users.py standalone --user valpod --mode container --profile data-science \
      --subject <sub> --out validation-results/valpod-users.yaml [--custom-url .. --model ..]

`add` writes the entries between "# saw-validate: begin/end" markers, so
`remove` takes out exactly what it added and leaves the rest of the file (and
its comments) alone. Every test user gets pruneOnRemove: true, so removing the
entry also deletes its VM or namespace.

`standalone` writes a users file for the manual quickstart path
(make saw-create DEPLOYMENT_MODE=container|kata SAW_USERS_VALUES_FILE=...). It
turns on autoApprove for that file only: development clusters only.
"""
import argparse
import re
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[4]
BEGIN, END = "  # saw-validate: begin", "  # saw-validate: end"


def entry(name, mode, profile, subject, url, model, generation=None):
    e = {"name": name, "profiles": [profile], "pruneOnRemove": True}
    if generation and int(generation) > 1:
        # a new registration: needed after a runtime image change
        # (CompiledPlanMismatch); remove the old entry and let Argo delete it first
        e["generation"] = int(generation)
    if mode in ("container", "kata"):
        if not subject:
            sys.exit(f"{name}: a {mode} user needs --subject {name}=<keycloak subject>")
        e["ownerSubject"] = subject
        e["vaultPrefix"] = "secret/data/hub"
        e["values"] = {"deployment": {"mode": mode}}
    if url:
        e["customInferenceURL"] = url
    if model:
        e["modelInputs"] = {"inference.model": model}
    return e


def block(entries):
    text = yaml.safe_dump(entries, sort_keys=False, default_flow_style=None)
    body = "\n".join("  " + line if line else line for line in text.rstrip().splitlines())
    return f"{BEGIN}\n{body}\n{END}\n"


def strip_block(text):
    return re.sub(rf"{re.escape(BEGIN)}\n.*?{re.escape(END)}\n", "", text, flags=re.S)


def cmd_add(a):
    path = ROOT / a.file
    text = strip_block(path.read_text())
    subjects = dict(s.split("=", 1) for s in a.subject)
    generations = dict(g.split("=", 1) for g in a.generation)
    entries = []
    for pair in a.users.split(","):
        mode, name = pair.split(":", 1)
        if mode not in ("vm", "container", "kata"):
            sys.exit(f"bad mode {mode}")
        entries.append(entry(name, mode, a.profile, subjects.get(name), a.custom_url, a.model,
                             generations.get(name)))

    if re.search(r"^users:[ \t]*\[\][ \t]*$", text, flags=re.M):
        text = re.sub(r"^users:[ \t]*\[\][ \t]*$", "users:\n" + block(entries).rstrip("\n"), text, count=1, flags=re.M)
    elif re.search(r"^users:[ \t]*$", text, flags=re.M):
        text = re.sub(r"^users:[ \t]*$", "users:\n" + block(entries).rstrip("\n"), text, count=1, flags=re.M)
    else:
        sys.exit(f"no top-level 'users:' key in {a.file}")

    # make sure the result still parses and has no duplicate names
    names = [u["name"] for u in yaml.safe_load(text)["users"]]
    dups = {n for n in names if names.count(n) > 1}
    if dups:
        sys.exit(f"user names already in {a.file}: {', '.join(sorted(dups))}")
    path.write_text(text)
    print(f"added {', '.join(e['name'] for e in entries)} to {a.file}")


def cmd_remove(a):
    path = ROOT / a.file
    before = path.read_text()
    text = strip_block(before)
    if text == before:
        print("no saw-validate block found; nothing to remove")
        return
    if (yaml.safe_load(text) or {}).get("users") is None:
        text = re.sub(r"^users:[ \t]*$", "users: []", text, count=1, flags=re.M)
    path.write_text(text)
    print(f"removed the saw-validate users from {a.file}")


def cmd_standalone(a):
    doc = {
        "users": [entry(a.user, a.mode, a.profile, a.subject, a.custom_url, a.model)],
        # dev/test clusters only: skip the operator boundary review
        "containerDefaults": {"automaticEnrollment": {"enabled": True, "autoApprove": True}},
    }
    out = ROOT / a.out
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("# Written by the saw-validate skill. Development clusters only.\n"
                   + yaml.safe_dump(doc, sort_keys=False))
    print(f"wrote {a.out}")


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("add", "standalone"):
        p = sub.add_parser(name)
        p.add_argument("--profile", default="data-science")
        p.add_argument("--custom-url")
        p.add_argument("--model")
    add = sub.choices["add"]
    add.add_argument("--users", required=True)
    add.add_argument("--subject", action="append", default=[])
    add.add_argument("--generation", action="append", default=[], metavar="NAME=N",
                     help="re-enroll NAME as generation N (after a runtime image change)")
    add.add_argument("--file", default="overrides/saw-users.yaml")
    rm = sub.add_parser("remove")
    rm.add_argument("--file", default="overrides/saw-users.yaml")
    st = sub.choices["standalone"]
    st.add_argument("--user", required=True)
    st.add_argument("--mode", required=True, choices=["container", "kata"])
    st.add_argument("--subject", required=True)
    st.add_argument("--out", required=True)
    a = ap.parse_args()
    {"add": cmd_add, "remove": cmd_remove, "standalone": cmd_standalone}[a.cmd](a)


if __name__ == "__main__":
    main()
