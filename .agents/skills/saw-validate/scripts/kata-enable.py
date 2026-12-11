#!/usr/bin/env python3
"""Turn the pattern's saw-kata application on or off in values-prod.yaml.

  kata-enable.py on [--single-node]
                        add the `enabled: "true"` override (marked) to saw-kata;
                        --single-node also points the saw-kata RuntimeClass at
                        the master node (overrides/saw-kata-single-node.yaml):
                        on a single-node cluster the operator installs Kata on
                        the master pool, and saw-kata's default selector
                        (node-role.kubernetes.io/kata-oc) matches no node
  kata-enable.py off    remove exactly what `on` added
  kata-enable.py status print KATA_APP=on|off

The pattern always installs the OpenShift sandboxed containers operator, but
the Kata runtime needs a KataConfig, which saw-kata creates only when enabled.
Creating it reboots the selected workers once (one machine config pool at a
time); removing it later uninstalls the runtime and reboots them again.
Edits the file only; committing and pushing is up to the caller.
"""
import re
import sys
from pathlib import Path

import yaml

FILE = Path(__file__).resolve().parents[4] / "values-prod.yaml"
MARK = "# saw-validate: kata"
BLOCK = (f"      {MARK}\n"
         "      overrides:\n"
         '        - {name: enabled, value: "true"}\n')
SNO_FILE = FILE.parent / "overrides" / "saw-kata-single-node.yaml"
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


def app(doc):
    return ((doc.get("clusterGroup") or {}).get("applications") or {}).get("saw-kata") or {}


def is_on(text):
    for o in app(yaml.safe_load(text) or {}).get("overrides") or []:
        if o.get("name") == "enabled" and str(o.get("value")).lower() == "true":
            return True
    return False


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else "status"
    text = FILE.read_text()
    if cmd == "status":
        print(f"KATA_APP={'on' if is_on(text) else 'off'}")
    elif cmd == "on":
        single = "--single-node" in sys.argv[2:]
        if is_on(text) and (not single or SNO_BLOCK in text):
            print("saw-kata already enabled; nothing to change")
            return
        if not is_on(text):
            if app(yaml.safe_load(text)).get("overrides"):
                sys.exit("saw-kata already has overrides; add `- {name: enabled, value: \"true\"}` by hand")
            text, n = re.subn(r"(\n    saw-kata:\n(?:      .*\n)*?      path: charts/saw-kata\n)",
                              lambda m: m.group(1) + BLOCK, text, count=1)
            if n != 1:
                sys.exit("could not find the saw-kata application in values-prod.yaml")
        if single and SNO_BLOCK not in text:
            if app(yaml.safe_load(text)).get("extraValueFiles"):
                sys.exit("saw-kata already has extraValueFiles; add /overrides/saw-kata-single-node.yaml by hand")
            text = text.replace(BLOCK, BLOCK + SNO_BLOCK, 1)
            SNO_FILE.write_text(SNO_VALUES)
        assert is_on(text)
        yaml.safe_load(text)
        FILE.write_text(text)
        print("saw-kata enabled in values-prod.yaml" + (" (single-node selector)" if single else ""))
    elif cmd == "off":
        new = text.replace(SNO_BLOCK, "").replace(BLOCK, "")
        if new == text:
            print("no saw-validate kata override found; nothing to change")
            return
        FILE.write_text(new)
        if SNO_FILE.exists():
            SNO_FILE.unlink()
        print("saw-validate kata override removed from values-prod.yaml")
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main()
