import json
import os
from pathlib import Path
import subprocess
import sys

import pytest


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


def workspace_namespace(mode):
    return {"metadata": {"name": NS, "labels": {
        "saw.redhat.com/workspace-backend": "upstream",
        "saw.redhat.com/workspace-mode": mode,
        "saw.redhat.com/runtime-owner": NS,
    }}}


def shell_check(tmp_path, mode, namespace, apps, *extra):
    oc = tmp_path / "oc"
    oc.write_text("""#!/bin/sh
printf '%s\n' "$*" >> "$OC_LOG"
case "$*" in
  'get namespace saw-alice -o json') printf '%s' "$NAMESPACE";;
  'get applications.argoproj.io -n vp-gitops -o json') printf '%s' "$APPLICATIONS";;
  *) echo unexpected-oc-command >&2; exit 22;;
esac
""")
    oc.chmod(0o755)
    log = tmp_path / "calls"
    env = dict(os.environ, PATH=f"{tmp_path}:{os.environ['PATH']}", APPLICATIONS=json.dumps({"items": apps}),
               NAMESPACE=json.dumps(namespace), OC_LOG=str(log), SAW_WORKSPACE_BACKEND="auto",
               SANDBOX="notebook", WORKSPACE="default", ARGO_NAMESPACE="vp-gitops")
    result = subprocess.run([str(ROOT / "scripts/e2e-workspace.sh"), "--mode", mode, "--user", "alice", *extra],
                            text=True, env=env, capture_output=True)
    return result, log.read_text().splitlines() if log.exists() else []


@pytest.mark.parametrize("mode,flag", [("container", "upstream"), ("kata", "auto")])
def test_kubernetes_workspace_requires_the_exact_ready_gateway_app(tmp_path, mode, flag):
    apps = applications()
    assert run("apps", NS, "--mode", mode, evidence=json.dumps({"items": apps})).returncode == 0
    apps.pop(1)
    result, calls = shell_check(tmp_path, mode, workspace_namespace(mode), apps, "--backend", flag)
    assert result.returncode == 1
    assert "Missing Application saw-alice-gateway" in result.stderr
    assert calls == ["get namespace saw-alice -o json", "get applications.argoproj.io -n vp-gitops -o json"]


@pytest.mark.parametrize("label,value,error", [
    ("saw.redhat.com/registration", "", "unexpected enrollment registration label"),
    ("saw.redhat.com/workspace-backend", "legacy", "must identify an OpenShell container workspace"),
    ("saw.redhat.com/workspace-mode", "kata", "must identify an OpenShell container workspace"),
    ("saw.redhat.com/runtime-owner", "saw-other", "has no owner fence"),
])
def test_kubernetes_workspace_rejects_legacy_or_wrong_namespace_before_argo(tmp_path, label, value, error):
    namespace = workspace_namespace("container")
    namespace["metadata"]["labels"][label] = value
    result, calls = shell_check(tmp_path, "container", namespace, applications())
    assert result.returncode == 1
    assert error in result.stderr
    assert calls == ["get namespace saw-alice -o json"]


def test_legacy_backend_flag_rejects_kata_before_api_access(tmp_path):
    result, calls = shell_check(tmp_path, "kata", workspace_namespace("kata"), applications(), "--backend", "legacy")
    assert result.returncode == 2
    assert not calls


def test_vm_checks_its_workspace_and_bom_without_a_gateway_application():
    apps = applications()
    del apps[1]
    for app in apps:
        app["metadata"].pop("labels")
    assert run("apps", NS, "--mode", "vm", evidence=json.dumps({"items": apps})).returncode == 0
    apps[1]["status"]["health"]["status"] = "Degraded"
    result = run("apps", NS, "--mode", "vm", evidence=json.dumps({"items": apps}))
    assert result.returncode == 1
    assert "Application saw-alice-bom must be Synced and Healthy" in result.stderr


def test_audit_check_requires_fresh_denial_for_the_intended_owner_slot_and_turn():
    command = ("audit", START, "alice", "default", "notebook", MARKER)
    record = {"time": "2026-12-14T08:30:05Z", "user": {"username": "alice"}, "workspace": "default",
              "sandbox": "notebook", "tool": "exec", "decision": "deny", "summary": "exec printf " + MARKER,
              "argsDigest": "sha256:" + "a" * 64}
    for changed in ({"time": "2026-12-14T08:29:00Z"}, {"decision": "allow"}, {"sandbox": "other"},
                    {"user": {"username": "other"}}, {"summary": "exec date"}):
        assert run(*command, evidence=json.dumps(record | changed)).returncode == 1
    assert run(*command, evidence="invalid row\n" + json.dumps(record)).returncode == 0
