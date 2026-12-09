"""The optional Trustee capability selects scoped values and starts denied."""
from pathlib import Path
import json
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
    assert len(docs) == (9 if enabled == "true" else 0)


def test_enabled_config_requires_https_and_denies_every_resource():
    result, docs = render("--set", "global.confidential.enabled=true")
    assert result.returncode == 0, result.stderr
    policy = next(x for x in docs if x["kind"] == "NetworkPolicy" and x["metadata"]["name"].endswith("-bootstrap-deny"))
    config = next(x for x in docs if x["kind"] == "TrusteeConfig")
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
               for obj in (policy, config))
    assert not any(obj["kind"] in {"Secret", "Service", "KataConfig", "RuntimeClass", "Route"} for obj in docs)


@pytest.mark.parametrize("activate", [False, True])
def test_internal_tls_stages_service_and_switches_only_the_https_certificate(activate):
    result, docs = render(
        "--set", "global.confidential.enabled=true",
        "--set", "trustee.internalTLS.enabled=true",
        "--set", "trustee.internalTLS.useForKBS=" + str(activate).lower(),
        "--set", "trustee.internalTLS.apiServerEndpoints[0].cidr=192.0.2.20/32",
        "--set", "trustee.internalTLS.apiServerEndpoints[0].port=6443",
    )
    assert result.returncode == 0, result.stderr
    service, = [obj for obj in docs if obj["kind"] == "Service"]
    assert service["metadata"] == {
        "name": "saw-trustee-internal",
        "namespace": "trustee-operator-system",
        "annotations": {
            "service.beta.openshift.io/serving-cert-secret-name": "saw-trustee-internal-service-tls",
            "argocd.argoproj.io/sync-options": "Prune=false,Delete=false",
        },
    }
    assert service["spec"] == {
        "type": "ClusterIP",
        "selector": {"app": "kbs"},
        "ports": [{"name": "https", "protocol": "TCP", "port": 443, "targetPort": 8080}],
    }
    config, = [obj for obj in docs if obj["kind"] == "TrusteeConfig"]
    assert config["spec"]["profileType"] == "Restricted"
    assert config["spec"]["kbsServiceType"] == "ClusterIP"
    assert config["spec"]["httpsSpec"]["tlsSecretName"] == (
        "saw-trustee-internal-service-tls" if activate else "saw-trustee-https"
    )
    assert config["spec"]["attestationTokenVerificationSpec"]["tlsSecretName"] == "saw-trustee-token"
    kbs_ingress, = [
        obj for obj in docs if obj["kind"] == "NetworkPolicy"
        and obj["spec"]["podSelector"] == {"matchLabels": {"app": "kbs"}}
    ]
    assert kbs_ingress["spec"]["ingress"] == []
    assert not any(obj["kind"] in {"Secret", "Route", "KataConfig", "RuntimeClass"} for obj in docs)
    rollout = [obj for obj in docs if obj["kind"] == "CronJob"
               and obj["metadata"]["name"] == "saw-trustee-tls-rollout"]
    assert len(rollout) == (1 if activate else 0)


def test_internal_tls_rollout_is_gated_and_has_only_named_read_patch_access():
    result, docs = render(
        "--set", "global.confidential.enabled=true",
        "--set", "trustee.internalTLS.enabled=true",
        "--set", "trustee.internalTLS.useForKBS=true",
        "--set", "trustee.internalTLS.apiServerEndpoints[0].cidr=192.0.2.20/32",
        "--set", "trustee.internalTLS.apiServerEndpoints[0].port=443",
        "--set", "trustee.internalTLS.apiServerEndpoints[1].cidr=198.51.100.20/32",
        "--set", "trustee.internalTLS.apiServerEndpoints[1].port=6443",
        "--set", "trustee.internalTLS.apiServerEndpoints[2].cidr=198.51.100.21/32",
        "--set", "trustee.internalTLS.apiServerEndpoints[2].port=6443",
    )
    assert result.returncode == 0, result.stderr
    sa, = [x for x in docs if x["kind"] == "ServiceAccount"
           and x["metadata"]["name"] == "saw-trustee-tls-rollout"]
    assert sa["automountServiceAccountToken"] is False
    role, = [x for x in docs if x["kind"] == "Role" and x["metadata"]["name"] == "saw-trustee-tls-rollout"]
    assert role["rules"] == [
        {"apiGroups": ["confidentialcontainers.org"], "resources": ["trusteeconfigs"],
         "resourceNames": ["saw-trustee"], "verbs": ["get"]},
        {"apiGroups": ["confidentialcontainers.org"], "resources": ["kbsconfigs"],
         "resourceNames": ["saw-trustee-kbs-config"], "verbs": ["get"]},
        {"apiGroups": [""], "resources": ["configmaps"],
         "resourceNames": ["saw-trustee-kbs-config"], "verbs": ["get", "patch"]},
    ]
    assert not any(x["kind"] in {"ClusterRole", "ClusterRoleBinding"} for x in docs)
    assert not any("secrets" in rule["resources"] for rule in role["rules"])
    policy, = [x for x in docs if x["kind"] == "NetworkPolicy"
               and x["metadata"]["name"] == "saw-trustee-tls-rollout-egress"]
    assert policy["spec"] == {
        "podSelector": {"matchLabels": {"saw.redhat.com/trustee-tls-rollout": "saw-trustee"}},
        "policyTypes": ["Ingress", "Egress"],
        "ingress": [],
        "egress": [
            {"to": [{"ipBlock": {"cidr": "192.0.2.20/32"}}],
             "ports": [{"protocol": "TCP", "port": 443}]},
            {"to": [{"ipBlock": {"cidr": "198.51.100.20/32"}}],
             "ports": [{"protocol": "TCP", "port": 6443}]},
            {"to": [{"ipBlock": {"cidr": "198.51.100.21/32"}}],
             "ports": [{"protocol": "TCP", "port": 6443}]},
        ],
    }
    cron, = [x for x in docs if x["kind"] == "CronJob"
             and x["metadata"]["name"] == "saw-trustee-tls-rollout"]
    assert cron["spec"]["suspend"] is False
    assert cron["spec"]["concurrencyPolicy"] == "Forbid"
    pod = cron["spec"]["jobTemplate"]["spec"]["template"]["spec"]
    assert pod["serviceAccountName"] == "saw-trustee-tls-rollout"
    container, = pod["containers"]
    assert container["securityContext"]["readOnlyRootFilesystem"] is True
    assert "rotate-certificate" in container["command"]
    cert_volume, = [x for x in pod["volumes"] if x["name"] == "certificate"]
    assert cert_volume["secret"]["secretName"] == "saw-trustee-internal-service-tls"
    assert cert_volume["secret"]["items"] == [{"key": "tls.crt", "path": "tls.crt"}]
    config, = [x for x in docs if x["kind"] == "ConfigMap"
               and x["metadata"]["name"] == "saw-trustee-bridge"]
    assert json.loads(config["data"]["config.json"])["internalTLS"] == {
        "enabled": True, "secretName": "saw-trustee-internal-service-tls"}


@pytest.mark.parametrize("override", [
    "trustee.internalTLS.useForKBS=true",
    "trustee.internalTLS.useForKBS=true,trustee.internalTLS.apiServerEndpoints[0].cidr=0.0.0.0/0,trustee.internalTLS.apiServerEndpoints[0].port=443",
    "trustee.internalTLS.useForKBS=true,trustee.internalTLS.apiServerEndpoints[0].cidr=192.0.2.20/32,trustee.internalTLS.apiServerEndpoints[0].port=80",
])
def test_internal_tls_rollout_requires_narrow_api_egress(override):
    result, _ = render("--set", "global.confidential.enabled=true,trustee.internalTLS.enabled=true",
                       "--set", override)
    assert result.returncode != 0


@pytest.mark.parametrize(("override", "reason"), [
    ("trustee.internalTLS.enabled=false,trustee.internalTLS.useForKBS=true",
     "enable the internal TLS Service before selecting its certificate for KBS"),
    ("trustee.internalTLS.serviceName=kbs-service", "requires a separate Service"),
    ("trustee.internalTLS.secretName=saw-trustee-https", "requires a separate TLS Secret name"),
    ("trustee.internalTLS.secretName=saw-trustee-token", "requires a separate TLS Secret name"),
    ("trustee.internalTLS.serviceName=../invalid", "serviceName"),
    ("trustee.internalTLS.secretName=../invalid", "secretName"),
])
def test_internal_tls_rejects_invalid_settings(override, reason):
    result, docs = render(
        "--set", "global.confidential.enabled=true,trustee.internalTLS.enabled=true",
        "--set", "trustee.internalTLS.apiServerEndpoints[0].cidr=192.0.2.20/32",
        "--set", "trustee.internalTLS.apiServerEndpoints[0].port=6443",
        "--set", override,
    )
    assert result.returncode != 0
    assert reason in result.stderr
    assert docs == []


@pytest.mark.parametrize("override", ["trustee.httpsSecretName=", "trustee.attestationTokenSecretName=",
                                     "trustee.name=../other"])
def test_invalid_secret_references_and_names_fail(override):
    result, _ = render("--set", "global.confidential.enabled=true", "--set", override)
    assert result.returncode != 0


def test_string_boolean_is_rejected():
    result, _ = render("--set-string", "global.confidential.enabled=false")
    assert result.returncode != 0


def bridge_render(*args):
    return render("-f", str(ROOT / "tests/fixtures/trustee-bridge-values.yaml"), *args)


def test_bridge_scopes_each_registration_and_role_to_one_vault_field():
    result, docs = bridge_render()
    assert result.returncode == 0, result.stderr
    config = json.loads(next(x for x in docs if x["kind"] == "ConfigMap")["data"]["config.json"])
    resources = config["resources"]
    assert len(resources) == 3
    assert len({x["name"] for x in resources}) == 3
    assert len({x["vaultPath"] for x in resources}) == 3
    for resource in resources:
        name = resource["name"]
        assert len(name) == 63
        assert resource["registrationID"] in resource["vaultPath"]
        assert f'/{resource["guestRole"]}/' in resource["vaultPath"]
        store = next(x for x in docs if x["kind"] == "SecretStore" and x["metadata"]["name"] == name)
        vault = store["spec"]["provider"]["vault"]
        assert vault["server"].startswith("https://")
        assert vault["version"] == "v2"
        assert vault["auth"]["kubernetes"]["role"] == name
        assert vault["auth"]["kubernetes"]["serviceAccountRef"] == {"name": name, "audiences": ["vault"]}
        es = next(x for x in docs if x["kind"] == "ExternalSecret" and x["metadata"]["name"] == name)
        assert "dataFrom" not in es["spec"]
        assert es["spec"]["data"][0]["remoteRef"]["key"] == resource["vaultPath"]
        assert es["spec"]["data"][0]["remoteRef"]["property"] == resource["vaultProperty"]
        target = es["spec"]["target"]
        assert target["creationPolicy"] == "Owner" and target["deletionPolicy"] == "Retain"
        assert list(target["template"]["data"]) == ["value"]
        assert 'index .credential 0' in target["template"]["data"]["value"]
        assert resource["kbsResource"] == f"default/{name}/value"
    assert not any(x["kind"] in {"Secret", "KbsConfig", "Deployment", "Route"} for x in docs)
    bootstrap = next(x for x in docs if x["kind"] == "NetworkPolicy" and x["metadata"]["name"].endswith("-bootstrap-deny"))
    assert bootstrap["spec"]["ingress"] == []


def test_bridge_permissions_are_named_and_never_allow_workload_administration():
    result, docs = bridge_render()
    assert result.returncode == 0, result.stderr
    assert not any(x["kind"] in {"ClusterRole", "ClusterRoleBinding"} for x in docs)
    role = next(x for x in docs if x["kind"] == "Role")
    for rule in role["rules"]:
        assert rule["resourceNames"]
        assert set(rule["verbs"]) <= {"get", "patch"}
        assert not set(rule["resources"]) & {"pods", "deployments", "roles", "secrets/token"}
        if "secrets" in rule["resources"]:
            assert rule["verbs"] == ["get"]
            assert all(name.startswith("saw-cc-") for name in rule["resourceNames"])
    cron = next(x for x in docs if x["kind"] == "CronJob")
    assert cron["spec"]["concurrencyPolicy"] == "Forbid"
    pod = cron["spec"]["jobTemplate"]["spec"]["template"]["spec"]
    assert pod["automountServiceAccountToken"] is False
    assert len(pod["containers"]) == 1
    assert pod["containers"][0]["image"].split("@sha256:")[1]
    assert pod["containers"][0]["securityContext"]["readOnlyRootFilesystem"] is True


def test_provider_egress_only_allows_the_eso_controller_to_the_vault_server():
    result, docs = bridge_render()
    assert result.returncode == 0, result.stderr
    policy = next(x for x in docs if x["kind"] == "NetworkPolicy" and x["metadata"]["name"].endswith("-vault-egress"))
    assert policy["metadata"]["namespace"] == "external-secrets"
    assert policy["spec"] == {
        "podSelector": {"matchLabels": {"app.kubernetes.io/name": "external-secrets"}},
        "policyTypes": ["Egress"], "egress": [{"to": [{
            "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "vault"}},
            "podSelector": {"matchLabels": {"app.kubernetes.io/name": "vault", "component": "server"}}}],
            "ports": [{"protocol": "TCP", "port": 8200}]}]}
    result, external = bridge_render("--set", "trustee.credentialBridge.vaultEgress.enabled=false")
    assert result.returncode == 0, result.stderr
    policy = next(x for x in external if x["metadata"]["name"].endswith("-vault-egress"))
    assert policy["spec"]["egress"] == []


@pytest.mark.parametrize("credential", ["", "synthetic-value", "unicode-ערך"])
def test_eso_template_accepts_nonempty_strings_and_rejects_empty_values(tmp_path, credential):
    _, docs = bridge_render()
    es = next(x for x in docs if x["kind"] == "ExternalSecret")
    expression = es["spec"]["target"]["template"]["data"]["value"]
    chart = tmp_path / "template-test"
    (chart / "templates").mkdir(parents=True)
    (chart / "Chart.yaml").write_text("apiVersion: v2\nname: template-test\nversion: 0.1.0\n")
    (chart / "values.yaml").write_text(yaml.safe_dump({"expression": expression, "credential": credential}))
    (chart / "templates/result.yaml").write_text(
        'apiVersion: v1\nkind: ConfigMap\nmetadata: {name: result}\ndata:\n'
        '  value: {{ tpl .Values.expression (dict "credential" .Values.credential) | quote }}\n')
    result = subprocess.run(["helm", "template", "test", str(chart)], capture_output=True, text=True)
    if credential:
        assert result.returncode == 0, result.stderr
        assert yaml.safe_load(result.stdout)["data"]["value"] == credential
    else:
        assert result.returncode != 0
        assert "index out of range" in result.stderr


def test_empty_bridge_inventory_does_not_grant_access_to_every_secret(tmp_path):
    values = yaml.safe_load((ROOT / "tests/fixtures/trustee-bridge-values.yaml").read_text())
    values["trustee"]["credentialBridge"]["registrations"] = {}
    path = tmp_path / "empty.yaml"
    path.write_text(yaml.safe_dump(values))
    result, docs = render("-f", str(path))
    assert result.returncode == 0, result.stderr
    role = next(x for x in docs if x["kind"] == "Role")
    assert not any("secrets" in r["resources"] or "externalsecrets" in r["resources"] for r in role["rules"])


def test_owner_change_cannot_alias_an_existing_vault_path_or_kbs_resource(tmp_path):
    _, original = bridge_render()
    values = yaml.safe_load((ROOT / "tests/fixtures/trustee-bridge-values.yaml").read_text())
    values["trustee"]["credentialBridge"]["registrations"]["a8cb6cbd0eb62f31"]["owner"]["subject"] = "different-owner"
    path = tmp_path / "changed-owner.yaml"
    path.write_text(yaml.safe_dump(values))
    result, changed = render("-f", str(path))
    assert result.returncode == 0, result.stderr
    def resources(docs):
        config = json.loads(next(x for x in docs if x["kind"] == "ConfigMap")["data"]["config.json"])
        return [r for r in config["resources"] if r["registrationID"] == "a8cb6cbd0eb62f31"]
    before, after = resources(original), resources(changed)
    assert not {r["kbsResource"] for r in before} & {r["kbsResource"] for r in after}
    assert not {r["vaultPath"] for r in before} & {r["vaultPath"] for r in after}


@pytest.mark.parametrize("override", ["global.confidential.enabled=false",
                                     "trustee.credentialBridge.installationID=",
                                     "trustee.credentialBridge.vault.server=http://vault:8200",
                                     "trustee.credentialBridge.vault.prefix=hub/*",
                                     "trustee.credentialBridge.registrations.a8cb6cbd0eb62f31.resources.inference.guestRole=notebook",
                                     "trustee.credentialBridge.refreshInterval=0s",
                                     "trustee.credentialBridge.image=python:latest"])
def test_unsafe_bridge_configuration_is_rejected(override):
    result, _ = bridge_render("--set", override)
    assert result.returncode != 0


@pytest.mark.parametrize("with_previous_values", [False, True])
def test_disabled_bridge_suspends_cron_revokes_permissions_and_closes_egress(with_previous_values):
    result, docs = (bridge_render if with_previous_values else render)(
        "--set", "global.confidential.enabled=true", "--set", "trustee.credentialBridge.enabled=false")
    assert result.returncode == 0, result.stderr
    cron = next(x for x in docs if x["kind"] == "CronJob")
    assert cron["spec"]["suspend"] is True
    assert next(x for x in docs if x["kind"] == "Role")["rules"] == []
    config = json.loads(next(x for x in docs if x["kind"] == "ConfigMap")["data"]["config.json"])
    assert config["enabled"] is False and config["resources"] == []
    policies = [x for x in docs if x["kind"] == "NetworkPolicy" and not x["metadata"]["name"].endswith("-bootstrap-deny")]
    assert len(policies) == 2 and all(x["spec"]["egress"] == [] for x in policies)
    assert not any(x["kind"] in {"ExternalSecret", "SecretStore"} for x in docs)


def test_bridge_egress_allows_only_explicit_api_ip_and_port_pairs():
    result, docs = bridge_render()
    assert result.returncode == 0, result.stderr
    policy = next(x for x in docs if x["kind"] == "NetworkPolicy" and x["metadata"]["name"] == "saw-trustee-bridge")
    assert set(policy["spec"]["policyTypes"]) == {"Ingress", "Egress"}
    assert policy["spec"]["ingress"] == []
    assert policy["spec"]["egress"] == [
        {"to": [{"ipBlock": {"cidr": "172.30.0.1/32"}}], "ports": [{"protocol": "TCP", "port": 443}]},
        {"to": [{"ipBlock": {"cidr": "192.0.2.10/32"}}], "ports": [{"protocol": "TCP", "port": 6443}]}]
    role = next(x for x in docs if x["kind"] == "Role")
    assert any("secretstores" in rule["resources"] and rule["verbs"] == ["get"] for rule in role["rules"])


@pytest.mark.parametrize("endpoints", [[], [{"cidr": "0.0.0.0/0", "port": 443}],
                                       [{"cidr": "::/0", "port": 443}]])
def test_enabled_bridge_requires_narrow_api_allowlist(tmp_path, endpoints):
    values = yaml.safe_load((ROOT / "tests/fixtures/trustee-bridge-values.yaml").read_text())
    values["trustee"]["credentialBridge"]["egress"]["apiServerEndpoints"] = endpoints
    path = tmp_path / "values.yaml"
    path.write_text(yaml.safe_dump(values))
    result, _ = render("-f", str(path))
    assert result.returncode != 0


def test_total_resource_limit_applies_across_registrations(tmp_path):
    values = yaml.safe_load((ROOT / "tests/fixtures/trustee-bridge-values.yaml").read_text())
    values["trustee"]["credentialBridge"]["registrations"]["b8cb6cbd0eb62f31"]["resources"]["extra"] = {
        "guestRole": "supervisor", "property": "key"}
    path = tmp_path / "values.yaml"
    path.write_text(yaml.safe_dump(values))
    result, _ = render("-f", str(path))
    assert result.returncode != 0 and "at most 3" in result.stderr
