"""Offline checks against an explicitly provided, verified OpenShell archive."""

import os
from pathlib import Path
import shutil
import subprocess
import sys
import tomllib

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from scripts.ci import check_upstream_openshell as pin

pytestmark = pytest.mark.ci_external
RELEASE = "saw-pilot-gateway"
NAMESPACE = "saw-pilot"


@pytest.fixture(scope="module")
def chart(tmp_path_factory):
    archive = os.environ.get("SAW_UPSTREAM_OPENSHELL_CHART")
    if not archive or not shutil.which("helm"):
        pytest.skip("Set SAW_UPSTREAM_OPENSHELL_CHART to the pinned .tgz and install Helm.")
    return pin.stage_chart(Path(archive), tmp_path_factory.mktemp("upstream-helm"))


@pytest.fixture(scope="module")
def gateway_values(chart):
    app, _ = pin.workspace_applications(chart.parent, release=RELEASE, namespace=NAMESPACE, mode="container")
    return app["spec"]["source"]["helm"]["valuesObject"]


def template(chart, values, *extra_args, api=pin.SANDBOX_API):
    values_file = chart.parent / "gateway-values.yaml"
    values_file.write_text(yaml.safe_dump(values), encoding="utf-8")
    args = ["helm", "template", RELEASE, str(chart), "--namespace", NAMESPACE,
            "--values", str(values_file)]
    if api:
        args.extend(["--api-versions", api])
    return subprocess.run([*args, *extra_args], capture_output=True, text=True, timeout=90)


@pytest.mark.parametrize("api", [None, "apps/v1/Deployment"])
def test_requires_agent_sandbox_discovery(chart, gateway_values, api):
    result = template(chart, gateway_values, api=api)
    assert result.returncode != 0
    assert "Agent Sandbox is required" in result.stderr


def test_single_gateway_render_is_deterministic(chart, gateway_values):
    first = template(chart, gateway_values)
    second = template(chart, gateway_values)
    assert first.returncode == second.returncode == 0
    assert first.stdout == second.stdout
    docs = list(filter(None, yaml.safe_load_all(first.stdout)))
    gateway = next(doc for doc in docs if doc["kind"] == "StatefulSet")
    assert gateway["spec"]["replicas"] == 1
    claims = gateway["spec"]["volumeClaimTemplates"]
    assert claims[0]["spec"]["accessModes"] == ["ReadWriteOnce"]
    assert not any(doc["kind"] == "Secret" for doc in docs)


def test_workspace_gateway_configures_ocsf_export(chart, gateway_values):
    export = {"enabled": True, "endpoint": "http://saw-ocsf-collector.openshell-agents.svc:4317"}
    assert gateway_values["gatewayConfig"]["openshell.gateway.otlp.ocsf"] == export
    docs = pin.parse_render(template(chart, gateway_values))
    config = next(doc for doc in docs if doc["kind"] == "ConfigMap" and doc["metadata"]["name"] == RELEASE + "-config")
    assert tomllib.loads(config["data"]["gateway.toml"])["openshell"]["gateway"]["otlp"] == {"ocsf": export}


@pytest.mark.parametrize(("invalid", "message"), [
    ("missing-source", "relay sources must match the configured browser slots"),
    ("missing-secret", "Helm template failed"),
    ("empty-egress", "Helm template failed"),
])
def test_workspace_check_validates_generated_relay_sources(chart, monkeypatch, invalid, message):
    context = {"release": RELEASE, "namespace": NAMESPACE, "mode": "container"}
    gateway, companion = pin.workspace_applications(chart.parent, **context)
    sources = companion["spec"]["sources"]
    relay = next(source for source in sources if source["path"] == "charts/saw-workspace-relay")
    if invalid == "missing-source":
        sources.remove(relay)
    elif invalid == "missing-secret":
        relay["helm"]["valuesObject"]["keycloakProvisionerSecret"] = ""
    else:
        relay["helm"]["valuesObject"]["egress"] = []
    monkeypatch.setattr(pin, "workspace_applications", lambda *args, **kwargs: (gateway, companion))

    with pytest.raises(pin.CheckError, match=message):
        pin.render_workspace(chart, **context)


@pytest.mark.parametrize("mode", ["container", "kata"])
def test_standard_workspace_matches_pinned_gateway_contract(chart, mode):
    context = {"release": RELEASE, "namespace": NAMESPACE, "mode": mode}
    documents = pin.render_workspace(chart, **context)
    assert pin.check_render(documents, require_companion=True, **context) == []


def test_workspace_checker_rejects_unfenced_public_identity_writes(chart):
    context = {"release": RELEASE, "namespace": NAMESPACE, "mode": "container"}
    documents = pin.render_workspace(chart, **context)
    policy = next(doc for doc in documents if doc["kind"] == "ValidatingAdmissionPolicy"
                  and doc["metadata"]["name"] == f"{RELEASE}-apf-jwt-public")
    policy["spec"]["matchConditions"] = []
    assert "Companion PKI must restrict public ConfigMap creation to the exact workspace identity." in pin.check_render(
        documents, require_companion=True, **context)


@pytest.mark.parametrize(("overrides", "error"), [
    (("replicaCount=2",), "multiple gateway replicas cannot share the default per-pod SQLite"),
    (("workload.kind=deployment", "replicaCount=2"), "deployment requires server.externalDbSecret"),
    (("workload.kind=deployment", "server.externalDbSecret=bad/name"), "valid Kubernetes Secret name"),
])
def test_refuses_invalid_database_configuration(chart, gateway_values, overrides, error):
    args = [argument for override in overrides for argument in ("--set", override)]
    result = template(chart, gateway_values, *args)
    assert result.returncode != 0
    assert error in result.stderr
