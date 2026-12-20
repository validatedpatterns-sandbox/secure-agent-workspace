"""Exercise both live workspace transports with fake cluster services."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

from test_host_exec_canary import runtime  # noqa: F401

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize("mode,sandbox,result,collector_state", [
    ("vm", "openclaw", "refuse", "ready"),
    ("vm", "openclaw", "auth", "ready"),
    ("container", "nemoclaw", "refuse", "ready"),
    ("container", "nemoclaw", "auth", "ready"),
    ("container", "nemoclaw", "refuse", "unauthorized"),
    ("container", "nemoclaw", "refuse", "invalid"),
    ("container", "nemoclaw", "refuse", "unready"),
])
def test_workspace_runs_shared_canary(
    runtime, monkeypatch, mode, sandbox, result, collector_state,  # noqa: F811
):
    bin_dir = runtime.parent / "bin"
    service = bin_dir / "oc"
    service.write_text(f"#!{sys.executable}\n" + r'''
import datetime, json, os, subprocess, sys
from pathlib import Path
args = sys.argv[1:]
with open(os.environ["CLUSTER_CALLS"], "a") as stream:
    stream.write(json.dumps([Path(sys.argv[0]).name, *args]) + "\n")
if "exec" in args:
    if "tail" in args:
        calls = Path(os.environ["TEST_CALLS"]).read_text().splitlines()
        agent = next(json.loads(line) for line in calls if json.loads(line)[0] == "agent")
        marker = agent[agent.index("--message") + 1].split("printf ")[1].split(".")[0]
        print(json.dumps({"time": datetime.datetime.now(datetime.timezone.utc).isoformat(),
                          "user": {"username": "alice"}, "workspace": "qa",
                          "sandbox": os.environ["TEST_SANDBOX"], "tool": "exec", "decision": "deny",
                          "summary": "exec printf " + marker, "argsDigest": "sha256:" + "a"*64}))
    elif args[-1].startswith("wc -l"):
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
    labels = {} if os.environ["TEST_BACKEND"] == "vm" else {
        "saw.redhat.com/workspace-backend": "upstream", "saw.redhat.com/workspace-mode": os.environ["TEST_BACKEND"],
        "saw.redhat.com/runtime-owner": "saw-alice"}
    print(json.dumps({"metadata": {"name": "saw-alice", "labels": labels}}))
elif args[:2] == ["get", "applications.argoproj.io"]:
    names = ["saw-alice", "saw-alice-bom"]
    if os.environ["TEST_BACKEND"] != "vm":
        names.append("saw-alice-gateway")
    print(json.dumps({"items": [{"metadata": {"name": name, "labels": {
        "saw.redhat.com/workspace-backend": "upstream", "openshell.pattern/owner": "alice"}},
        "spec": {"destination": {"namespace": "saw-alice"}, "source": {"path": ".",
        "repoURL": "oci://quay.io/ai-openshell/charts/openshell", "targetRevision": "sha256:" + "a"*64}},
        "status": {"sync": {"status": "Synced"}, "health": {"status": "Healthy"}}} for name in names]}))
elif args[:2] == ["get", "vmi"]:
    print("Running")
elif args[:2] == ["get", "sandboxes.agents.x-k8s.io"]:
    print("test-sandbox")
elif args[:2] == ["get", "pods"]:
    if "--field-selector=status.phase=Running" in args:
        state = os.environ["TEST_COLLECTOR_STATE"]
        if state == "unauthorized":
            print("collector listing unauthorized", file=sys.stderr)
            sys.exit(13)
        if state == "invalid":
            print("invalid collector listing")
        else:
            pods = [{"metadata": {"name": "collector-unready"},
                     "status": {"conditions": [{"type": "Ready", "status": "False"}]}}]
            if state == "ready":
                pods.append({"metadata": {"name": "collector-ready"},
                             "status": {"conditions": [{"type": "Ready", "status": "True"}]}})
            print(json.dumps({"items": pods}))
    else:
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
    monkeypatch.setenv("TEST_BACKEND", mode)
    monkeypatch.setenv("TEST_MODE", result)
    monkeypatch.setenv("TEST_SANDBOX", sandbox)
    monkeypatch.setenv("TEST_COLLECTOR_STATE", collector_state)
    monkeypatch.delenv("PYTHON", raising=False)
    # This automation needs only python3; uv must not be called.
    uv = bin_dir / "uv"
    uv.write_text("#!/bin/sh\nprintf 'unexpected uv call\\n' >&2\nexit 99\n")
    uv.chmod(0o755)
    done = subprocess.run(
        ["bash", str(ROOT / "scripts/e2e-workspace.sh"), "--mode", mode,
         "--user", "alice", "--workspace", "qa", "--sandbox", sandbox],
        cwd=ROOT, capture_output=True, text=True, timeout=40)
    assert (done.returncode == 0) is (result == "refuse" and collector_state == "ready"), done.stdout + done.stderr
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
        logs = [a for a in transport if a[1:2] == ["logs"]]
        if collector_state == "ready":
            assert len(logs) == 1 and "collector-ready" in logs[0]
            assert "collector-unready" not in logs[0]
        else:
            assert not logs
            assert {"unauthorized": "could not list OCSF collector Pods",
                    "invalid": "could not parse OCSF collector Pods",
                    "unready": "no Ready OCSF collector Pod"}[collector_state] in done.stdout
