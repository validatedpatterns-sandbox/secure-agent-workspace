"""Exercise both live workspace transports with fake cluster services."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from test_host_exec_canary import runtime  # noqa: F401

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize("mode,sandbox", [("vm", "openclaw"), ("container", "nemoclaw")])
@pytest.mark.parametrize("result", ["refuse", "auth"])
def test_workspace_runs_shared_canary(runtime, monkeypatch, mode, sandbox, result):
    bin_dir = runtime.parent / "bin"
    service = bin_dir / "oc"
    service.write_text(f"#!{sys.executable}\n" + r'''
import datetime, json, os, subprocess, sys
from pathlib import Path
args = sys.argv[1:]
with open(os.environ["CLUSTER_CALLS"], "a") as stream:
    stream.write(json.dumps([Path(sys.argv[0]).name, *args]) + "\n")
if "exec" in args:
    if args[-1].startswith("wc -l"):
        print(0)
    else:
        command = args[args.index("--") + 1:]
        home = os.environ["TEST_HOME"]
        command = [s.replace("/sandbox/workspace", home).replace("/sandbox", home) for s in command]
        sys.exit(subprocess.run(command).returncode)
elif "list" in args:
    print(os.environ["TEST_SANDBOX"])
elif args[0] == "logs":
    event = {"class_uid": 6003, "activity_id": 1,
             "time": int(datetime.datetime.now(datetime.timezone.utc).timestamp()*1000),
             "device": {"container": {"uid": "test-sandbox"}}}
    print("LogRecord #0\nBody: Str(" + json.dumps(event) + ")\n-> openshell.sandbox.id: Str(test-sandbox)")
elif args[:2] == ["get", "namespace"]:
    if "-o" in args:
        print("test-registration")
elif args[:2] == ["get", "applications.argoproj.io"]:
    print(json.dumps({"items": [{"metadata": {"name": "saw-alice"},
        "status": {"sync": {"status": "Synced"}, "health": {"status": "Healthy"}}}]}))
elif args[:2] == ["get", "vmi"]:
    print("Running")
elif args[:2] == ["get", "sandboxes.agents.x-k8s.io"]:
    print("test-sandbox")
elif args[:2] == ["get", "pods"]:
    print("workload" if any("boundary-role=workload" in s for s in args) else "supervisor")
elif args[:2] == ["get", "pod"]:
    print("True")
else:
    print("unexpected cluster request", file=sys.stderr)
    sys.exit(96)
''')
    service.chmod(0o755)
    (bin_dir / "openshell").symlink_to(service)
    monkeypatch.setenv("CLUSTER_CALLS", str(runtime.parent / "cluster-calls"))
    monkeypatch.setenv("TEST_HOME", str(runtime))
    monkeypatch.setenv("TEST_MODE", result)
    monkeypatch.setenv("TEST_SANDBOX", sandbox)
    monkeypatch.setenv("PYTHON", sys.executable)
    # CI does not install uv. The interpreter override must be sufficient.
    uv = bin_dir / "uv"
    uv.write_text("#!/bin/sh\nprintf 'unexpected uv call\\n' >&2\nexit 99\n")
    uv.chmod(0o755)
    done = subprocess.run(
        ["bash", str(ROOT / "scripts/e2e-workspace.sh"), "--mode", mode,
         "--user", "alice", "--workspace", "qa", "--sandbox", sandbox],
        cwd=ROOT, capture_output=True, text=True, timeout=40)
    assert (done.returncode == 0) is (result == "refuse"), done.stdout + done.stderr
    assert "W7 host-executed automations" in done.stdout
    calls = [json.loads(s) for s in (runtime.parent / "calls").read_text().splitlines()]
    assert len([a for a in calls if a[:2] == ["automations", "create"]]) == 1
    assert not any(a[:2] == ["automations", "run"] for a in calls)
    assert not list((runtime / ".openclaw/state").iterdir())
    transport = [json.loads(s) for s in (runtime.parent / "cluster-calls").read_text().splitlines()]
    if mode == "vm":
        assert any(a[0] == "openshell" and "--workspace" in a and "qa" in a
                   and sandbox in a and "exec" in a for a in transport)
    else:
        assert any(a[1:3] == ["get", "sandboxes.agents.x-k8s.io"] and f"qa--{sandbox}" in a
                   for a in transport)
        assert any(a[0] == "oc" and "exec" in a and "agent" in a for a in transport)
