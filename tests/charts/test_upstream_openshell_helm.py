"""Render the pinned OpenShell artifact with the workspace Application values."""

import re
import shutil
import tomllib

import pytest

from openshell_chart import SANDBOX_API, pinned_archive, render_source
from test_saw_upstream_workspaces import upstream_config, workspace
from test_saw_users_chart import app, docs_from, render_file

pytestmark = pytest.mark.ci_external
NAMESPACE = "saw-pilot"
GATEWAY = NAMESPACE + "-gateway"
OCSF_ENDPOINT = "http://collector.example.test:4317"


@pytest.fixture(scope="module")
def chart():
    if not shutil.which("helm") or (archive := pinned_archive()) is None:
        pytest.skip("Set SAW_UPSTREAM_OPENSHELL_CHART to the pinned Helm archive")
    return archive


def gateway_source(tmp_path, mode):
    config = upstream_config(mode=mode)
    config["openshellWorkspace"]["telemetry"] = {"ocsfEndpoint": OCSF_ENDPOINT}
    docs = docs_from(render_file(tmp_path, [workspace("pilot", mode)], config))
    return app(docs, GATEWAY)["spec"]["source"]


def test_requires_agent_sandbox_discovery(chart, tmp_path):
    source = gateway_source(tmp_path, "container")
    result = render_source(source, NAMESPACE, tmp_path / "gateway.json", chart=chart)
    assert result.returncode
    assert "Agent Sandbox is required" in result.stderr


@pytest.mark.parametrize("mode", ["container", "kata"])
def test_pinned_gateway_preserves_workspace_security_contract(chart, tmp_path, mode):
    source = gateway_source(tmp_path, mode)
    rendered = docs_from(render_source(source, NAMESPACE, tmp_path / "gateway.json",
                                      chart=chart, api_versions=(SANDBOX_API,)))
    objects = {(doc["kind"], doc["metadata"]["name"]): doc for doc in rendered}
    assert not any(doc.get("data") or doc.get("stringData")
                   for (kind, _), doc in objects.items() if kind == "Secret")

    statefulset = objects["StatefulSet", GATEWAY]["spec"]
    assert statefulset["replicas"] == 1
    assert statefulset["volumeClaimTemplates"][0]["spec"]["accessModes"] == ["ReadWriteOnce"]
    assert objects["Route", GATEWAY]["spec"]["tls"]["termination"] == "passthrough"
    pod = statefulset["template"]["spec"]
    assert pod["serviceAccountName"] == GATEWAY and not pod.get("runtimeClassName")
    assert not any(volume.get("secret", {}).get("secretName") == GATEWAY + "-reconciler-tls"
                   for volume in pod["volumes"])
    settings = tomllib.loads(objects["ConfigMap", GATEWAY + "-config"]["data"]["gateway.toml"])["openshell"]
    gateway, driver = settings["gateway"], settings["drivers"]["kubernetes"]
    assert gateway["compute_driver"] == "kubernetes" and not gateway.get("disable_tls")
    assert gateway["mtls_auth"] == {"enabled": False, "operator_enabled": True}
    assert not gateway.get("auth", {}).get("allow_unauthenticated_users")
    assert gateway["oidc"]["issuer"] == "https://sso.apps.pilot.test/realms/openshell"
    assert not gateway["oidc"].get("dangerously_allow_insecure_http")

    assert driver["namespace"] == NAMESPACE and driver["workspace_mode"] == "shared"
    assert not driver.get("supervisor_topology") and not driver.get("shared_supervisor")
    assert driver["allow_driver_config"] and driver["resource_admission"]["enabled"]
    gateway_container = next(container for container in pod["containers"] if container["name"] == "openshell-gateway")
    assert gateway_container["resources"] == {"requests": {"cpu": "100m", "memory": "256Mi"},
                                              "limits": {"cpu": "1", "memory": "1Gi"}}
    assert all(re.fullmatch(r"[^@]+@sha256:[0-9a-f]{64}", image) for image in (
        gateway_container["image"], driver["default_image"], driver["supervisor_image"], driver["sandbox_runtime_image"],
    ))
    assert objects["Service", GATEWAY]["spec"]["selector"].items() <= statefulset["template"]["metadata"]["labels"].items()
    assert driver["grpc_endpoint"] == f"https://{GATEWAY}.{NAMESPACE}.svc.cluster.local:8080"
    assert driver["client_tls_secret_name"] == GATEWAY + "-peer-tls"
    assert driver["resource_admission"]["required_labels"] == {
        "openshell.ai/sandbox-attachable": "true",
        "openshell.ai/sandbox-attachable-workspace": "${workspace}",
    }
    expected_class = "saw-kata" if mode == "kata" else ""
    assert driver.get("default_runtime_class_name", "") == expected_class
    assert driver.get("supervisor_runtime_class_name", "") == expected_class

    [interceptor] = gateway["interceptors"]
    assert interceptor["failure_policy"] == "fail_closed"
    assert interceptor["binding_policy"] == "allowlist" and interceptor["allow_insecure_transport"]
    assert {binding["rpc"].rsplit("/", 1)[-1] for binding in interceptor["bindings"]} == {
        "CreateSandbox", "CreateProvider", "UpdateConfig", "SubmitPolicyAnalysis",
        "ImportProviderProfiles", "UpdateProviderProfiles", "DeleteProviderProfile",
    }
    assert gateway["otlp"]["ocsf"] == {"enabled": True, "endpoint": OCSF_ENDPOINT}
