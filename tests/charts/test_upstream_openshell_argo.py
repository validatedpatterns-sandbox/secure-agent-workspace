import copy
import json
from pathlib import Path
import subprocess
import sys

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from scripts.ci import check_upstream_openshell_argo as argo
from scripts.ci import check_upstream_openshell as pin


@pytest.fixture
def app():
    return yaml.safe_load((ROOT / "tests/fixtures/upstream-openshell-application.yaml").read_text())


def test_exact_native_oci_source(app):
    assert argo.check_application(app) == ("saw-pilot-gateway", "saw-pilot")
    assert "automated" not in app["spec"].get("syncPolicy", {})


@pytest.mark.parametrize("source_override", [
    {"targetRevision": pin.CHART_VERSION},
    {"targetRevision": pin.PACKAGE_DIGEST},
    {"repoURL": "quay.io/ai-openshell/charts", "chart": "openshell"},
    {"path": "openshell"},
    {"chart": "openshell"},
])
def test_rejects_mutable_or_wrong_oci_source(app, source_override):
    app["spec"]["source"].update(source_override)
    with pytest.raises(pin.CheckError, match="pinned native OCI source"):
        argo.check_application(app)


def test_rejects_synthetic_api_capabilities_on_live_probe(app):
    app["spec"]["source"]["helm"]["apiVersions"] = ["agents.x-k8s.io/v1beta1/Sandbox"]
    with pytest.raises(pin.CheckError, match="synthetic capabilities"):
        argo.check_application(app, live=True)


def test_live_probes_use_approved_context_and_pin_without_exporting_manifests(monkeypatch, capsys, app):
    calls = []
    monkeypatch.setenv("ARGOCD_OPTS", "--core")

    def run(args, **kwargs):
        calls.append(args)
        assert "ARGOCD_OPTS" not in kwargs["env"]
        if "get" in args:
            return subprocess.CompletedProcess(args, 0, stdout=json.dumps(app))
        return subprocess.CompletedProcess(args, 0, stdout="""\
kind: Service
metadata:
  name: saw-pilot-gateway
---
kind: ConfigMap
metadata:
  name: saw-pilot-gateway-config
data:
  gateway.toml: |
    [openshell]
    version = 2
    [openshell.drivers.kubernetes]
    namespace = "saw-pilot"
""")

    monkeypatch.setattr(argo.subprocess, "run", run)
    assert argo.main(["--argocd-context", "approved-test", "--argocd-app", "saw-pilot-gateway"]) == 0
    assert len(calls) == 2
    assert all("--argocd-context=approved-test" in call for call in calls)
    assert all("--refresh" not in call and "sync" not in call for call in calls)
    assert calls[1][-4:] == ["--source", "git", "--revision", pin.MANIFEST_DIGEST]
    assert "gateway.toml" not in capsys.readouterr().out


def test_live_stops_before_manifest_request_on_source_mismatch(monkeypatch, capsys, app):
    changed = copy.deepcopy(app)
    changed["spec"]["source"]["targetRevision"] = "fake-untrusted-value"
    calls = []

    def run(args, **kwargs):
        calls.append(args)
        return subprocess.CompletedProcess(args, 0, stdout=json.dumps(changed))

    monkeypatch.setattr(argo.subprocess, "run", run)
    assert argo.main(["--argocd-context", "approved", "--argocd-app", "saw-pilot-gateway"]) == 1
    assert len(calls) == 1
    assert "fake-untrusted-value" not in capsys.readouterr().err


def test_repo_server_probe_refuses_secret_objects():
    with pytest.raises(pin.CheckError, match="includes a Secret object"):
        argo.check_manifests("""
kind: Secret
metadata:
  name: saw-pilot-credential
data:
  token: synthetic
""", "saw-pilot-gateway", "saw-pilot")
