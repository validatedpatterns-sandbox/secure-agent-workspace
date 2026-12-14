"""Offline checks against an explicitly provided, verified OpenShell archive."""

import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from scripts.ci import check_upstream_openshell as pin

pytestmark = pytest.mark.ci_external
RELEASE = "saw-pilot-gateway"
NAMESPACE = "saw-pilot"
SANDBOX_API = "agents.x-k8s.io/v1beta1/Sandbox"


@pytest.fixture(scope="module")
def chart(tmp_path_factory):
    archive = os.environ.get("SAW_UPSTREAM_OPENSHELL_CHART")
    if not archive or not shutil.which("helm"):
        pytest.skip("Set SAW_UPSTREAM_OPENSHELL_CHART to the pinned .tgz and install Helm.")
    return pin.stage_chart(Path(archive), tmp_path_factory.mktemp("upstream-helm"))


def template(chart, *extra_args, api=SANDBOX_API):
    args = ["helm", "template", RELEASE, str(chart), "--namespace", NAMESPACE,
            "--values", str(pin.DEFAULT_VALUES)]
    if api:
        args.extend(["--api-versions", api])
    return subprocess.run([*args, *extra_args], capture_output=True, text=True, timeout=90)


@pytest.mark.parametrize("api", [None, "apps/v1/Deployment"])
def test_requires_agent_sandbox_discovery(chart, api):
    result = template(chart, api=api)
    assert result.returncode != 0
    assert "Agent Sandbox is required" in result.stderr


def test_single_gateway_render_is_deterministic(chart):
    first = template(chart)
    second = template(chart)
    assert first.returncode == second.returncode == 0
    assert first.stdout == second.stdout
    docs = list(filter(None, yaml.safe_load_all(first.stdout)))
    gateway = next(doc for doc in docs if doc["kind"] == "StatefulSet")
    assert gateway["spec"]["replicas"] == 1
    claims = gateway["spec"]["volumeClaimTemplates"]
    assert claims[0]["spec"]["accessModes"] == ["ReadWriteOnce"]
    assert not any(doc["kind"] == "Secret" for doc in docs)


@pytest.mark.parametrize(("overrides", "error"), [
    (("replicaCount=2",), "multiple gateway replicas cannot share the default per-pod SQLite"),
    (("workload.kind=deployment", "replicaCount=2"), "deployment requires server.externalDbSecret"),
    (("workload.kind=deployment", "server.externalDbSecret=bad/name"), "valid Kubernetes Secret name"),
])
def test_refuses_invalid_database_configuration(chart, overrides, error):
    args = [argument for override in overrides for argument in ("--set", override)]
    result = template(chart, *args)
    assert result.returncode != 0
    assert error in result.stderr


def test_external_postgres_ha_wires_peers_and_secret_reference(chart):
    result = template(chart, "--set", "workload.kind=deployment", "--set", "replicaCount=2",
                      "--set", "server.externalDbSecret=saw-pilot-db",
                      "--set", "rbac.create=true", "--set", "rbac.clusterScoped.create=true")
    assert result.returncode == 0
    docs = {(doc["kind"], doc["metadata"]["name"]): doc
            for doc in yaml.safe_load_all(result.stdout) if doc}
    assert not {"StatefulSet", "PersistentVolumeClaim", "Secret"} & {kind for kind, _ in docs}
    gateway = docs["Deployment", RELEASE]["spec"]
    assert gateway["replicas"] == 2
    pod = gateway["template"]["spec"]
    env = {item["name"]: item for item in pod["containers"][0]["env"]}
    assert env["OPENSHELL_DB_URL"]["valueFrom"]["secretKeyRef"] == {
        "name": "saw-pilot-db", "key": "uri",
    }
    assert env["OPENSHELL_POD_NAME"]["valueFrom"]["fieldRef"]["fieldPath"] == "metadata.name"
    assert env["OPENSHELL_PEER_TLS_SERVER_NAME"]["value"] == f"{RELEASE}.{NAMESPACE}.svc.cluster.local"
    assert {"OPENSHELL_PEER_TLS_CA_FILE", "OPENSHELL_PEER_TLS_CERT_FILE",
            "OPENSHELL_PEER_TLS_KEY_FILE"} <= env.keys()
    assert docs["Service", RELEASE + "-peer"]["spec"]["clusterIP"] == "None"
    volumes = {volume["name"]: volume for volume in pod["volumes"]}
    token = volumes["gateway-peer-token"]["projected"]["sources"][0]["serviceAccountToken"]
    assert token["audience"] == "openshell-gateway-peer"
    cluster_rules = docs["ClusterRole", f"{RELEASE}-node-reader-{NAMESPACE}"]["rules"]
    assert any(rule["apiGroups"] == ["authentication.k8s.io"] and
               rule["resources"] == ["tokenreviews"] and rule["verbs"] == ["create"]
               for rule in cluster_rules)
