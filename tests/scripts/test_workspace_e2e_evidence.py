import json
import os
from pathlib import Path
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[2]
CHECKER = ROOT / "scripts/check-workspace-e2e.py"
NS = "saw-alice"
START = "2026-12-14T08:30:00Z"
MARKER = "DENY_SAW_E2E_ABCD"


def applications():
    return [{"metadata": {"name": name, "labels": {"saw.redhat.com/workspace-backend": "upstream",
                                                   "openshell.pattern/owner": "alice"}},
             "spec": {"destination": {"namespace": NS}, "source": {
                 "repoURL": "oci://quay.io/ai-openshell/charts/openshell", "path": ".",
                 "targetRevision": "sha256:" + "a" * 64,
             }}, "status": {"sync": {"status": "Synced"}, "health": {"status": "Healthy"}}}
            for name in (NS, NS + "-gateway", NS + "-bom")]


def run(*args, evidence):
    return subprocess.run([sys.executable, str(CHECKER), *args], input=evidence, text=True, capture_output=True)


def test_named_workspace_requires_the_exact_ready_gateway_app(tmp_path):
    apps = applications()
    assert run("apps", NS, evidence=json.dumps({"items": apps})).returncode == 0
    apps.pop(1)
    oc = tmp_path / "oc"
    oc.write_text("""#!/bin/sh
case "$*" in
  'get namespace saw-alice -o json') printf '%s' "$NAMESPACE";;
  'get applications.argoproj.io -n vp-gitops -o json') printf '%s' "$APPLICATIONS";;
  *) echo unexpected-oc-command >&2; exit 22;;
esac
""")
    oc.chmod(0o755)
    env = dict(os.environ, PATH=f"{tmp_path}:{os.environ['PATH']}", APPLICATIONS=json.dumps({"items": apps}),
               NAMESPACE=json.dumps({"metadata": {"labels": {"saw.redhat.com/workspace-backend": "upstream",
                                                             "saw.redhat.com/runtime-owner": NS}}}))
    result = subprocess.run([str(ROOT / "scripts/e2e-workspace.sh"), "--mode", "container", "--user", "alice",
                             "--backend", "upstream"], text=True, env=env, capture_output=True)
    assert result.returncode == 1
    assert "Missing Application saw-alice-gateway" in result.stderr
    assert "unexpected-oc-command" not in result.stderr


def test_audit_check_requires_fresh_denial_for_the_intended_owner_slot_and_turn():
    command = ("audit", START, "alice", "default", "notebook", MARKER)
    record = {"time": "2026-12-14T08:30:05Z", "user": {"username": "alice"}, "workspace": "default",
              "sandbox": "notebook", "tool": "exec", "decision": "deny", "summary": "exec printf " + MARKER,
              "argsDigest": "sha256:" + "a" * 64}
    for changed in ({"time": "2026-12-14T08:29:00Z"}, {"decision": "allow"}, {"sandbox": "other"},
                    {"user": {"username": "other"}}, {"summary": "exec date"}):
        assert run(*command, evidence=json.dumps(record | changed)).returncode == 1
    assert run(*command, evidence="invalid row\n" + json.dumps(record)).returncode == 0
