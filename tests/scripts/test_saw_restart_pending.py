"""scripts/saw-restart-pending.sh against a fake `oc`: which SAW VMs wait
for a restart, and a VMI list too large to pass as one argument."""
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "saw-restart-pending.sh"

pytestmark = pytest.mark.skipif(not shutil.which("jq"), reason="needs jq")


def vm(ns, name, checksums, restart_required=False):
    return {"metadata": {"namespace": ns, "name": name},
            "spec": {"template": {"metadata": {"annotations": checksums}}},
            "status": {"conditions": [{"type": "RestartRequired", "status": "True"}]
                       if restart_required else []}}


def vmi(ns, name, checksums, padding=""):
    # Running instances carry the chart's other annotations too (cloud-init,
    # inputs); padding stands in for them.
    return {"metadata": {"namespace": ns, "name": name,
                         "annotations": {**checksums, "openshell.pattern/cloud-init": padding}}}


def run(tmp_path, vms, vmis):
    (tmp_path / "vm.json").write_text(json.dumps({"items": vms}))
    (tmp_path / "vmi.json").write_text(json.dumps({"items": vmis}))
    oc = tmp_path / "oc"
    oc.write_text(f'#!/bin/sh\ncase "$2" in vm) cat {tmp_path}/vm.json;; vmi) cat {tmp_path}/vmi.json;; esac\n')
    oc.chmod(0o755)
    return subprocess.run(["bash", str(SCRIPT)], capture_output=True, text=True, timeout=60,
                          env={**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}"})


def test_lists_vms_with_a_restart_pending(tmp_path):
    old = {"openshell.pattern/inputs-checksum": "a"}
    new = {"openshell.pattern/inputs-checksum": "b"}
    done = run(tmp_path,
               [vm("saw-alice", "alice", new), vm("saw-bob", "bob", old),
                vm("saw-carol", "carol", old, restart_required=True)],
               [vmi("saw-alice", "alice", old), vmi("saw-bob", "bob", old), vmi("saw-carol", "carol", old)])
    assert done.returncode == 0, done.stderr
    listed = [line.split() for line in done.stdout.splitlines() if line.startswith("  ")]
    assert sorted(listed) == [["alice", "saw-alice"], ["carol", "saw-carol"]]
    assert "CONFIRM=yes" in done.stdout


def test_a_large_vmi_list_is_not_passed_as_one_argument(tmp_path):
    """Found in review: ~40 chart-derived VMIs (~200 KB) exceeded the
    per-argument limit, so the script failed before listing anything."""
    old = {"openshell.pattern/inputs-checksum": "a"}
    new = {"openshell.pattern/inputs-checksum": "b"}
    names = [f"user{i:02d}" for i in range(40)]
    vmis = [vmi(f"saw-{n}", n, old, padding="x" * 5000) for n in names]
    assert len(json.dumps({"items": vmis})) > 131072, "larger than one argument may be"
    done = run(tmp_path, [vm(f"saw-{n}", n, new) for n in names], vmis)
    assert done.returncode == 0, done.stderr
    assert sum(line.startswith("  ") for line in done.stdout.splitlines()) == 40


def test_nothing_pending(tmp_path):
    same = {"openshell.pattern/inputs-checksum": "a"}
    done = run(tmp_path, [vm("saw-alice", "alice", same)], [vmi("saw-alice", "alice", same)])
    assert done.returncode == 0 and "No SAW VM is waiting for a restart." in done.stdout
