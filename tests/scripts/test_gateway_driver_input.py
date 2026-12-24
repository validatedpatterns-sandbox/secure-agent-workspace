"""Measured blueprints must reproduce the gateway's public environment overrides."""
import copy
import importlib.util
import re
from pathlib import Path

import pytest

SPEC = importlib.util.spec_from_file_location(
    "gateway_driver_input", Path(__file__).resolve().parents[2] / "tools/confidential/gateway-driver-input.py")
driver = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(driver)


def inputs():
    config = {"kind": "ConfigMap", "metadata": {"name": "alice-gateway-config", "namespace": "saw-alice"},
              "data": {"gateway.toml": "[openshell.drivers.kubernetes]\ngateway_id = 'alice'\n"
                       "sandbox_attach_request_timeout_seconds = 30\n"}}
    statefulset = {"kind": "StatefulSet", "metadata": {"name": "alice-gateway", "namespace": "saw-alice"},
                   "spec": {"template": {"spec": {"containers": [{"name": "gateway", "env": [
                       {"name": "OPENSHELL_ATTACH_REQUEST_TIMEOUT_SECONDS", "value": "900"},
                       {"name": "UNRELATED_KEY", "valueFrom": {"secretKeyRef": {"name": "never-read", "key": "key"}}}]}]}}}}
    return config, statefulset


@pytest.mark.parametrize("container_name", ["gateway", "openshell-gateway"])
def test_effective_environment_takes_precedence_and_does_not_read_secrets(container_name):
    cm, sts = inputs()
    sts["spec"]["template"]["spec"]["containers"][0]["name"] = container_name
    before = copy.deepcopy((cm, sts))
    result = driver.resolve(cm, sts)
    assert result["driver"] == {"gateway_id": "alice", "sandbox_attach_request_timeout_seconds": 900}
    assert result["provenance"]["overrides"] == {"OPENSHELL_ATTACH_REQUEST_TIMEOUT_SECONDS": 900}
    assert result["provenance"]["openshellCommit"] == driver.OPENSHELL_COMMIT
    assert (cm, sts) == before


def test_no_override_preserves_the_toml_driver():
    cm, sts = inputs()
    sts["spec"]["template"]["spec"]["containers"][0]["env"] = []
    assert driver.resolve(cm, sts)["driver"]["sandbox_attach_request_timeout_seconds"] == 30


@pytest.mark.parametrize("value", ["0", "-1", "900s", "100000", ""])
def test_invalid_timeout_cannot_create_a_misleading_blueprint(value):
    cm, sts = inputs()
    sts["spec"]["template"]["spec"]["containers"][0]["env"][0]["value"] = value
    with pytest.raises(ValueError, match="timeout"):
        driver.resolve(cm, sts)


@pytest.mark.parametrize("mutation", ["secret", "duplicate", "envFrom", "namespace", "name", "container", "ambiguous"])
def test_ambiguous_or_foreign_public_inputs_are_rejected(mutation):
    cm, sts = inputs()
    containers = sts["spec"]["template"]["spec"]["containers"]
    container = containers[0]
    if mutation == "secret":
        container["env"][0] = {"name": "OPENSHELL_ATTACH_REQUEST_TIMEOUT_SECONDS", "valueFrom": {"secretKeyRef": {"name": "do-not-read", "key": "key"}}}
    elif mutation == "duplicate":
        container["env"].append(copy.deepcopy(container["env"][0]))
    elif mutation == "envFrom":
        container["envFrom"] = [{"secretRef": {"name": "do-not-read"}}]
    elif mutation == "container":
        container["name"] = "sidecar"
    elif mutation == "ambiguous":
        containers.append({"name": "openshell-gateway"})
    else:
        cm["metadata"][mutation] = "foreign"
    with pytest.raises(ValueError):
        driver.resolve(cm, sts)


def test_blueprint_tools_require_review_when_the_openshell_pin_changes():
    root = Path(__file__).resolve().parents[2]
    pins = [driver.OPENSHELL_COMMIT]
    for component in ["supervisor", "gateway"]:
        dockerfile = (root / f"openshell-{component}-carry/Dockerfile").read_text()
        pins.append(re.search(r"^ARG OPENSHELL_COMMIT=([a-f0-9]{40})$", dockerfile, re.M)[1])
    emitter = (root / "tools/confidential/blueprint-emitter.rs").read_text()
    pins.append(re.search(r'const REVIEWED_OPENSHELL_COMMIT: &str = "([a-f0-9]{40})";', emitter)[1])
    workflow = (root / ".github/workflows/confidential-source-tests.yml").read_text()
    pins.append(re.search(r"git checkout --detach ([a-f0-9]{40})", workflow)[1])
    assert len(set(pins)) == 1, (
        "OpenShell changed: review OVERRIDES and the blueprint-emitter Pod constructor, "
        "then update their reviewed commits together with both carries and source CI")
