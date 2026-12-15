#!/usr/bin/env python3
"""Turn the pattern's Kata runtime on or off in Git, for a validation branch.

  kata-enable.py status               print KATA_APP=on|off and KATA_SWITCH=global|override
  kata-enable.py on [--single-node]   turn it on (marked lines, so `off` removes exactly them)
  kata-enable.py off                  remove what `on` added

The switch is `global.kata.enabled` in values-global.yaml (the pattern forwards
it to the saw-kata application). `make kata-enable` sets the same switch in the
Pattern's extraParameters instead, which the next `./pattern.sh make install`
drops; a validation run re-installs once per engine, so it sets it in Git.
On a branch without that switch (saw-kata has no `global.kata.enabled`
override in values-prod.yaml) this falls back to an `enabled: "true"` override
on the saw-kata application.

--single-node: on a single-node cluster the operator installs Kata on the
master pool, and saw-kata's RuntimeClass selects node-role.kubernetes.io/kata-oc,
which no node has. This adds overrides/saw-kata-single-node.yaml (the
RuntimeClass selects the master node; nothing else changes, so no reboot when
Kata is already installed) to the saw-kata application.
overrides/confidential-single-node.example.yaml is the confidential variant: it
also needs Node Feature Discovery's runtime.kata label on the node.

Installing the runtime reboots the Kata pool's nodes once (the only node, on a
single-node cluster); removing it reboots them again. Edits files only.
"""
import re
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[4]
PROD = ROOT / "values-prod.yaml"
GLOBAL = ROOT / "values-global.yaml"
MARK = "# saw-validate: kata"
OLD_BLOCK = (f"      {MARK}\n"
             "      overrides:\n"
             '        - {name: enabled, value: "true"}\n')
SNO_FILE = ROOT / "overrides" / "saw-kata-single-node.yaml"
SNO_BLOCK = (f"      {MARK} single-node\n"
             "      extraValueFiles:\n"
             "        - /overrides/saw-kata-single-node.yaml\n")
SNO_VALUES = """# Written by the saw-validate skill (kata-enable.py on --single-node).
# Single-node cluster: the sandboxed containers operator installs Kata on the
# master pool and its own `kata` RuntimeClass selects the master node. Point
# saw-kata at the same node; null removes the chart's kata-oc selector.
runtimeClass:
  nodeSelector:
    node-role.kubernetes.io/kata-oc: null
    node-role.kubernetes.io/master: ""
"""
GLOBAL_LINE = f"    enabled: true  {MARK}\n"


def app(doc):
    return ((doc.get("clusterGroup") or {}).get("applications") or {}).get("saw-kata") or {}


def has_global_switch(prod_text):
    return any("global.kata.enabled" in str(o.get("value"))
               for o in app(yaml.safe_load(prod_text) or {}).get("overrides") or [])


def is_on(prod_text, global_text):
    if has_global_switch(prod_text):
        return ((yaml.safe_load(global_text) or {}).get("global") or {}).get("kata", {}).get("enabled") is True
    return any(o.get("name") == "enabled" and str(o.get("value")).lower() == "true"
               for o in app(yaml.safe_load(prod_text) or {}).get("overrides") or [])


def set_global(text, on):
    """Set global.kata.enabled in values-global.yaml text; marked when set by us."""
    if on:
        if re.search(r"^  kata:\n    enabled: (false|true)[^\n]*\n", text, flags=re.M):
            return re.sub(r"^(  kata:\n)    enabled: (false|true)[^\n]*\n",
                          lambda m: m.group(1) + GLOBAL_LINE, text, count=1, flags=re.M)
        return re.sub(r"^global:\n", "global:\n  kata:\n" + GLOBAL_LINE, text, count=1, flags=re.M)
    return text.replace(GLOBAL_LINE, "    enabled: false\n")


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else "status"
    prod, glob = PROD.read_text(), GLOBAL.read_text()
    switch = "global" if has_global_switch(prod) else "override"
    if cmd == "status":
        print(f"KATA_APP={'on' if is_on(prod, glob) else 'off'}")
        print(f"KATA_SWITCH={switch}")
        print(f"KATA_SINGLE_NODE_OVERRIDE={'yes' if SNO_BLOCK in prod else 'no'}")
        return
    if cmd == "on":
        single = "--single-node" in sys.argv[2:]
        if not is_on(prod, glob):
            if switch == "global":
                glob = set_global(glob, True)
            else:
                if app(yaml.safe_load(prod)).get("overrides"):
                    sys.exit("saw-kata already has overrides; set enabled by hand")
                prod, n = re.subn(r"(\n    saw-kata:\n(?:      .*\n)*?      path: charts/saw-kata\n)",
                                  lambda m: m.group(1) + OLD_BLOCK, prod, count=1)
                if n != 1:
                    sys.exit("could not find the saw-kata application in values-prod.yaml")
        if single and SNO_BLOCK not in prod:
            if app(yaml.safe_load(prod)).get("extraValueFiles"):
                sys.exit("saw-kata already has extraValueFiles; add /overrides/saw-kata-single-node.yaml by hand")
            prod, n = re.subn(r"(\n    saw-kata:\n(?:      .*\n)*?      path: charts/saw-kata\n)",
                              lambda m: m.group(1) + SNO_BLOCK, prod, count=1)
            if n != 1:
                sys.exit("could not find the saw-kata application in values-prod.yaml")
            SNO_FILE.write_text(SNO_VALUES)
        assert is_on(prod, glob), "switch did not take"
        yaml.safe_load(prod), yaml.safe_load(glob)
        PROD.write_text(prod)
        GLOBAL.write_text(glob)
        print(f"Kata on in Git ({'global.kata.enabled' if switch == 'global' else 'saw-kata override'}"
              f"{', single-node selector' if single else ''}). Commit values-global.yaml, values-prod.yaml"
              f"{' and overrides/saw-kata-single-node.yaml' if single else ''}.")
    elif cmd == "off":
        new_prod = prod.replace(SNO_BLOCK, "").replace(OLD_BLOCK, "")
        new_glob = set_global(glob, False)
        if new_prod == prod and new_glob == glob:
            print("no saw-validate Kata change found; nothing to change")
            return
        PROD.write_text(new_prod)
        GLOBAL.write_text(new_glob)
        if SNO_FILE.exists():
            SNO_FILE.unlink()
        print("saw-validate Kata changes removed")
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main()
