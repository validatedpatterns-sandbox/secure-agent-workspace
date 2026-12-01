"""The optional Trustee capability selects scoped values and starts denied."""
from pathlib import Path
import subprocess

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
CHART = ROOT / "charts/saw-trustee"


def render(*args):
    result = subprocess.run(["helm", "template", "saw-trustee", str(CHART),
                             "--namespace", "trustee-operator-system", *args],
                            text=True, capture_output=True)
    return result, [obj for obj in yaml.safe_load_all(result.stdout) if obj]


def selected_overlay(tmp_path, enabled):
    # Execute the real sharedValueFiles expression with Helm, as the Patterns
    # Operator does. Do not implement a second Python selector for this test.
    chart = tmp_path / "selector"
    (chart / "templates").mkdir(parents=True)
    (chart / "Chart.yaml").write_text("apiVersion: v2\nname: selector\nversion: 0.1.0\n")
    (chart / "templates/selection.yaml").write_text(
        'apiVersion: v1\nkind: ConfigMap\nmetadata: {name: selection}\ndata:\n'
        '  path: {{ tpl (index .Values.clusterGroup.sharedValueFiles 0) . | quote }}\n')
    result = subprocess.run(["helm", "template", "selector", str(chart),
                             "-f", str(ROOT / "values-global.yaml"),
                             "-f", str(ROOT / "values-prod.yaml"),
                             "--set", "global.confidential.enabled=" + enabled],
                            capture_output=True, text=True)
    return result


def test_default_chart_has_no_resources():
    result, documents = render("-f", str(ROOT / "values-global.yaml"),
                               "-f", str(ROOT / "overrides/values-confidential-disabled.yaml"))
    assert result.returncode == 0, result.stderr
    assert documents == []


@pytest.mark.parametrize("enabled", ["true", "false"])
def test_global_selects_an_existing_scoped_overlay(tmp_path, enabled):
    result = selected_overlay(tmp_path, enabled)
    assert result.returncode == 0, result.stderr
    selected = yaml.safe_load(result.stdout)["data"]["path"]
    path = ROOT / selected.lstrip("/")
    values = yaml.safe_load(path.read_text())
    assert "enabled" not in values  # would activate unrelated charts
    if enabled == "false":
        assert values == {}
    else:
        group = values["clusterGroup"]
        assert group["subscriptions"]["trustee"]["name"] == "trustee-operator"
        assert group["subscriptions"]["trustee"]["installPlanApproval"] == "Manual"
        assert group["applications"]["saw-trustee"]["path"] == "charts/saw-trustee"
        # Installing Trustee must not activate a worker runtime or create users.
        assert "saw-kata" not in group["applications"]
        assert "users" not in values
    result, docs = render("-f", str(ROOT / "values-global.yaml"), "-f", str(path),
                          "--set", "global.confidential.enabled=" + enabled)
    assert result.returncode == 0, result.stderr
    assert len(docs) == (2 if enabled == "true" else 0)


def test_enabled_config_requires_https_and_denies_every_resource():
    result, docs = render("--set", "global.confidential.enabled=true")
    assert result.returncode == 0, result.stderr
    policy, config = docs
    assert policy["kind"] == "NetworkPolicy"
    assert policy["spec"] == {"podSelector": {"matchLabels": {"app": "kbs"}},
                              "policyTypes": ["Ingress"], "ingress": []}
    assert policy["metadata"]["annotations"]["argocd.argoproj.io/sync-wave"] == "-1"
    assert config["kind"] == "TrusteeConfig"
    assert config["spec"]["profileType"] == "Restricted"
    assert config["spec"]["kbsServiceType"] == "ClusterIP"
    assert config["spec"]["httpsSpec"]["tlsSecretName"] == "saw-trustee-https"
    assert config["spec"]["attestationTokenVerificationSpec"]["tlsSecretName"] == "saw-trustee-token"
    assert all("Prune=false" in obj["metadata"]["annotations"]["argocd.argoproj.io/sync-options"]
               for obj in docs)
    assert not any(obj["kind"] in {"Secret", "ConfigMap", "KataConfig", "RuntimeClass", "Route"} for obj in docs)


@pytest.mark.parametrize("override", ["trustee.httpsSecretName=", "trustee.attestationTokenSecretName=",
                                     "trustee.name=../other"])
def test_invalid_secret_references_and_names_fail(override):
    result, _ = render("--set", "global.confidential.enabled=true", "--set", override)
    assert result.returncode != 0


def test_string_boolean_is_rejected():
    result, _ = render("--set-string", "global.confidential.enabled=false")
    assert result.returncode != 0
