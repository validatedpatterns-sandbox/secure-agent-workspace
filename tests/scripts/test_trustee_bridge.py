"""Registration staging, failure handling, and reloads without key reads."""
from copy import deepcopy
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("trustee_bridge", ROOT / "charts/saw-trustee/files/bridge.py")
bridge = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bridge)


@pytest.fixture(scope="module")
def rendered():
    result = subprocess.run(["helm", "template", "trustee", str(ROOT / "charts/saw-trustee"),
                             "--namespace", "trustee-operator-system", "-f",
                             str(ROOT / "tests/fixtures/trustee-bridge-values.yaml")],
                            text=True, capture_output=True, check=True)
    return [x for x in yaml.safe_load_all(result.stdout) if x]


class FakeAPI:
    def __init__(self, config, documents):
        self.objects, self.calls, self.conflict = {}, [], False
        ns = config["namespace"]
        self.core = f"/api/v1/namespaces/{ns}"
        self.coco = f"/apis/confidentialcontainers.org/v1alpha1/namespaces/{ns}"
        self.kbs = self.coco + "/kbsconfigs/" + config["kbsConfigName"]
        self.cm = self.core + "/configmaps/" + config["kbsConfigName"]
        self.policy = f"/apis/networking.k8s.io/v1/namespaces/{ns}/networkpolicies/" + config["bootstrapPolicyName"]
        owner = [{"kind": "TrusteeConfig", "uid": "trustee-uid", "controller": True}]
        self.objects[self.coco + "/trusteeconfigs/" + config["trusteeName"]] = {
            "metadata": {"name": config["trusteeName"], "namespace": ns, "uid": "trustee-uid"},
            "spec": {"profileType": "Restricted", "httpsSpec": {
                "tlsSecretName": config.get("internalTLS", {}).get("secretName", "saw-trustee-https")}},
            "status": {"kbsConfigRef": {"name": config["kbsConfigName"], "namespace": ns}}}
        self.objects[self.kbs] = {"metadata": {"name": config["kbsConfigName"], "namespace": ns,
                                                "resourceVersion": "1", "ownerReferences": owner},
                                 "spec": {"kbsSecretResources": ["attestation-status", "unrelated"],
                                          "kbsConfigMapName": config["kbsConfigName"], "other": "preserve"}}
        self.objects[self.cm] = {"metadata": {"name": config["kbsConfigName"], "namespace": ns,
                                               "resourceVersion": "1", "ownerReferences": owner,
                                               "annotations": {"unrelated": "preserve"}},
                                 "data": {"kbs-config.toml": "DO NOT CHANGE"}}
        self.objects[self.policy] = {"spec": {"podSelector": {"matchLabels": {"app": "kbs"}},
                                               "policyTypes": ["Ingress"], "ingress": []}}
        for doc in documents:
            if doc["kind"] == "SecretStore":
                self.objects[self.store_path(doc["metadata"]["name"])] = deepcopy(doc)
            if doc["kind"] != "ExternalSecret":
                continue
            name = doc["metadata"]["name"]
            doc = deepcopy(doc)
            doc["metadata"]["uid"] = "eso-" + name
            doc["status"] = {"conditions": [{"type": "Ready", "status": "True"}]}
            self.objects[self.es_path(name)] = doc
            self.objects[self.core + "/secrets/" + name] = {
                "metadata": {"uid": "secret-" + name, "resourceVersion": "1",
                             "annotations": deepcopy(doc["spec"]["target"]["template"]["metadata"]["annotations"]),
                             "ownerReferences": [{"kind": "ExternalSecret", "uid": "eso-" + name,
                                                   "controller": True}]}}

    def store_path(self, name):
        return f"/apis/external-secrets.io/v1/namespaces/trustee-operator-system/secretstores/{name}"

    def es_path(self, name):
        return f"/apis/external-secrets.io/v1/namespaces/trustee-operator-system/externalsecrets/{name}"

    def request(self, method, path, body=None, metadata=False, vault=False):
        self.calls.append((method, path, deepcopy(body), metadata, vault))
        if vault:
            return {}
        if path not in self.objects:
            raise bridge.APIError(404)
        if method == "PATCH":
            obj = self.objects[path]
            assert body[0] == {"op": "test", "path": "/metadata/resourceVersion",
                               "value": obj["metadata"]["resourceVersion"]}
            if self.conflict is True or self.conflict == path:
                raise bridge.APIError(409)
            for operation in body[1:]:
                assert operation["op"] == "add"
                section, key = operation["path"].lstrip("/").split("/")
                obj[section][key] = deepcopy(operation["value"])
            obj["metadata"]["resourceVersion"] = str(int(obj["metadata"]["resourceVersion"]) + 1)
        return deepcopy(self.objects[path])

    def writes(self):
        return [(m, p, b) for m, p, b, _, _ in self.calls if m != "GET"]


@pytest.fixture
def world(rendered):
    config = json.loads(next(x for x in rendered if x["kind"] == "ConfigMap")["data"]["config.json"])
    return config, FakeAPI(config, rendered)


@pytest.fixture(scope="module")
def public_certificates(tmp_path_factory):
    directory = tmp_path_factory.mktemp("trustee-public-certs")
    result = []
    for index in range(2):
        certificate = directory / f"service-{index}.crt"
        key = directory / f"service-{index}.key"
        subprocess.run([
            "openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1",
            "-nodes", "-keyout", str(key), "-out", str(certificate), "-days", "2",
            "-subj", f"/CN=saw-trustee-internal-{index}.trustee-operator-system.svc",
            "-addext", "basicConstraints=critical,CA:FALSE",
            "-addext", f"subjectAltName=DNS:saw-trustee-internal-{index}.trustee-operator-system.svc",
        ], check=True, capture_output=True, text=True)
        result.append(certificate)
    return result


def enable_tls_rotation(config):
    config["internalTLS"]["enabled"] = True


def test_tls_rotation_reloads_once_for_a_new_public_certificate(world, public_certificates, tmp_path):
    config, api = world
    enable_tls_rotation(config)
    certificate = tmp_path / "tls.crt"
    shutil.copyfile(public_certificates[0], certificate)
    first = bridge.rotate_certificate(config, api, certificate)
    assert first == {"status": "updated", "rolloutRequested": True}
    first_hash = api.objects[api.cm]["metadata"]["annotations"][bridge.TLS_REVISION]
    assert len(first_hash) == 64
    assert [path for _, path, _ in api.writes()] == [api.cm]
    assert not any("/secrets/" in path for _, path, _, _, _ in api.calls)
    assert all(op["path"].startswith("/metadata/") for _, _, body in api.writes() for op in body)

    api.calls.clear()
    assert bridge.rotate_certificate(config, api, certificate) == {
        "status": "unchanged", "rolloutRequested": False}
    assert api.writes() == []

    shutil.copyfile(public_certificates[1], certificate)
    assert bridge.rotate_certificate(config, api, certificate) == {
        "status": "updated", "rolloutRequested": True}
    assert api.objects[api.cm]["metadata"]["annotations"][bridge.TLS_REVISION] != first_hash
    assert [path for _, path, _ in api.writes()] == [api.cm]


def test_tls_rotation_does_not_read_or_call_the_api_when_disabled(world, tmp_path):
    config, api = world
    assert bridge.rotate_certificate(config, api, tmp_path / "missing.crt") == {
        "status": "disabled", "rolloutRequested": False}
    assert api.calls == []


@pytest.mark.parametrize("failure", ["profile", "selected-secret", "kbs-reference", "kbs-owner", "cm-owner"])
def test_tls_rotation_rejects_wrong_or_unowned_trustee_state(world, public_certificates, failure):
    config, api = world
    enable_tls_rotation(config)
    certificate = public_certificates[0]
    trustee_path = api.coco + "/trusteeconfigs/" + config["trusteeName"]
    if failure == "profile":
        api.objects[trustee_path]["spec"]["profileType"] = "Permissive"
    elif failure == "selected-secret":
        api.objects[trustee_path]["spec"]["httpsSpec"]["tlsSecretName"] = "other-tls"
    elif failure == "kbs-reference":
        api.objects[trustee_path]["status"]["kbsConfigRef"]["name"] = "other-kbs"
    elif failure == "kbs-owner":
        api.objects[api.kbs]["metadata"]["ownerReferences"] = []
    else:
        api.objects[api.cm]["metadata"]["ownerReferences"] = []
    with pytest.raises(bridge.BridgeError):
        bridge.rotate_certificate(config, api, certificate)
    assert api.writes() == []


@pytest.mark.parametrize("content", [b"", b"not a certificate", b"-----BEGIN PRIVATE KEY-----\nmasked\n"])
def test_tls_rotation_rejects_missing_or_invalid_public_certificate(world, tmp_path, content):
    config, api = world
    enable_tls_rotation(config)
    certificate = tmp_path / "tls.crt"
    certificate.write_bytes(content)
    with pytest.raises(bridge.BridgeError, match="serving certificate is (unavailable|invalid)"):
        bridge.rotate_certificate(config, api, certificate)
    assert api.calls == []


def test_tls_rotation_rejects_a_missing_certificate_file(world, tmp_path):
    config, api = world
    enable_tls_rotation(config)
    with pytest.raises(bridge.BridgeError, match="serving certificate is unavailable"):
        bridge.rotate_certificate(config, api, tmp_path / "missing.crt")
    assert api.calls == []


def test_tls_rotation_patch_conflict_retries_without_leaking_certificate(world, public_certificates):
    config, api = world
    enable_tls_rotation(config)
    api.conflict = api.cm
    with pytest.raises(bridge.APIError) as error:
        bridge.rotate_certificate(config, api, public_certificates[0])
    assert error.value.status == 409
    assert bridge.TLS_REVISION not in api.objects[api.cm]["metadata"]["annotations"]
    assert not any("/secrets/" in path for _, path, _, _, _ in api.calls)


def test_initial_staging_preserves_unrelated_resources_and_only_reads_metadata(world):
    config, api = world
    assert bridge.reconcile(config, api) == {"registered": 3, "ready": 3, "waiting": 0, "status": "ready", "reloadRequested": True}
    assert set(api.objects[api.kbs]["spec"]["kbsSecretResources"]) == {
        "attestation-status", "unrelated", *(x["name"] for x in config["resources"])}
    assert api.objects[api.kbs]["spec"]["other"] == "preserve"
    assert api.objects[api.cm]["data"] == {"kbs-config.toml": "DO NOT CHANGE"}
    assert api.objects[api.cm]["metadata"]["annotations"]["unrelated"] == "preserve"
    assert all(meta for m, p, _, meta, _ in api.calls if "/secrets/" in p)
    assert {p for _, p, _ in api.writes()} == {api.kbs}


def test_repeat_reconciliation_and_eso_refresh_without_data_changes_are_quiet(world):
    config, api = world
    bridge.reconcile(config, api)
    api.calls.clear()
    for resource in config["resources"]:
        api.objects[api.es_path(resource["name"])]["status"]["refreshTime"] = "2026-12-02T00:00:00Z"
    assert bridge.reconcile(config, api)["reloadRequested"] is False
    assert api.writes() == []


def test_rotation_requests_one_reload_and_checkpoints_only_public_metadata(world):
    config, api = world
    bridge.reconcile(config, api)
    previous = api.objects[api.kbs]["metadata"]["annotations"][bridge.REVISION]
    resource = config["resources"][0]
    api.objects[api.core + "/secrets/" + resource["name"]]["metadata"]["resourceVersion"] = "2"
    api.calls.clear()
    assert bridge.reconcile(config, api)["reloadRequested"] is True
    assert [(m, p) for m, p, _ in api.writes()] == [("PATCH", api.cm), ("PATCH", api.kbs)]
    assert api.objects[api.cm]["metadata"]["annotations"][bridge.REVISION] != previous
    assert all(op["path"].startswith("/metadata/") for op in api.writes()[0][2])


@pytest.mark.parametrize("failure", ["missing-secret", "wrong-owner", "foreign-path", "unsafe-template", "stale-source", "deleting"])
def test_failed_source_is_detached_without_deleting_the_retained_secret(world, failure):
    config, api = world
    bridge.reconcile(config, api)
    name = config["resources"][0]["name"]
    secret_path = api.core + "/secrets/" + name
    es = api.objects[api.es_path(name)]
    if failure == "missing-secret":
        del api.objects[secret_path]
    elif failure == "wrong-owner":
        api.objects[secret_path]["metadata"]["ownerReferences"] = []
    elif failure == "foreign-path":
        es["spec"]["data"][0]["remoteRef"]["key"] = config["resources"][-1]["vaultPath"]
    elif failure == "unsafe-template":
        es["spec"]["target"]["template"]["data"] = {"value": "{{ .credential }}"}
    elif failure == "stale-source":
        api.objects[secret_path]["metadata"]["annotations"][bridge.SOURCE] = "previous-source"
    else:
        es["metadata"]["deletionTimestamp"] = "2026-12-02T00:00:00Z"
    with pytest.raises(bridge.BridgeError, match="1 unsafe resource"):
        bridge.reconcile(config, api)
    assert name not in api.objects[api.kbs]["spec"]["kbsSecretResources"]
    assert "unrelated" in api.objects[api.kbs]["spec"]["kbsSecretResources"]
    assert not any(m == "DELETE" for m, _, _ in api.writes())


def test_removed_registration_is_detached_and_an_empty_inventory_is_safe(world):
    config, api = world
    bridge.reconcile(config, api)
    config["resources"] = []
    assert bridge.reconcile(config, api)["ready"] == 0
    assert api.objects[api.kbs]["spec"]["kbsSecretResources"] == ["attestation-status", "unrelated"]
    assert api.objects[api.kbs]["metadata"]["annotations"][bridge.MANAGED] == "[]"


@pytest.mark.parametrize("failure", ["profile", "ingress", "selector", "kbs-owner", "cm-owner", "inventory"])
def test_unsafe_bootstrap_state_stops_before_any_mutation(world, failure):
    config, api = world
    if failure == "profile":
        api.objects[api.coco + "/trusteeconfigs/" + config["trusteeName"]]["spec"]["profileType"] = "Permissive"
    elif failure == "ingress":
        api.objects[api.policy]["spec"]["ingress"] = [{}]
    elif failure == "selector":
        api.objects[api.policy]["spec"]["podSelector"] = {}
    elif failure == "kbs-owner":
        api.objects[api.kbs]["metadata"]["ownerReferences"] = []
    elif failure == "cm-owner":
        api.objects[api.cm]["metadata"]["ownerReferences"] = []
    else:
        api.objects[api.kbs]["metadata"]["annotations"] = {bridge.MANAGED: '["unrelated"]'}
    with pytest.raises(bridge.BridgeError):
        bridge.reconcile(config, api)
    assert api.writes() == []


def test_concurrent_edits_are_rejected_for_the_next_scheduled_retry(world):
    config, api = world
    api.conflict = True
    with pytest.raises(bridge.APIError) as error:
        bridge.reconcile(config, api)
    assert error.value.status == 409
    assert bridge.MANAGED not in api.objects[api.kbs]["metadata"].get("annotations", {})


def test_vault_bootstrap_grants_only_the_exact_path_to_each_identity(world):
    config, api = world
    assert bridge.bootstrap(config, api) == {"configuredVaultIdentities": 3}
    for resource, (policy, role) in zip(config["resources"], zip(api.calls[::2], api.calls[1::2])):
        assert policy[1] == "/v1/sys/policies/acl/" + resource["name"]
        assert policy[2] == {"policy": (
            f'path "secret/data/{resource["vaultPath"]}" {{ capabilities = ["read"] }}\n'
            'path "auth/token/lookup-self" { capabilities = ["read"] }\n'
            'path "auth/token/renew-self" { capabilities = ["update"] }\n')}
        assert "*" not in policy[2]["policy"]
        assert role[2]["bound_service_account_names"] == [resource["name"]]
        assert role[2]["bound_service_account_namespaces"] == [config["namespace"]]
        assert role[2]["token_policies"] == [resource["name"]]
        assert role[2]["token_no_default_policy"] is True
        assert role[2]["audience"] == "vault"


@pytest.mark.parametrize("key,value", [("vaultPath", "foreign/registration"),
                                       ("kbsResource", "default/foreign/value"),
                                       ("guestRole", "gateway"), ("vaultProperty", "*"),
                                       ("registrationID", "../../foreign")])
def test_bootstrap_rejects_invalid_mappings_before_sending_a_token(world, key, value):
    config, api = world
    config["resources"][0][key] = value
    with pytest.raises(bridge.BridgeError):
        bridge.bootstrap(config, api)
    assert api.calls == []


def test_cli_missing_inputs_do_not_print_a_traceback_or_token(tmp_path, capsys):
    config = tmp_path / "config.json"
    config.write_text('{"token":"do-not-print-this"}')
    assert bridge.main(["bootstrap", "--config", str(config)]) == 1
    output = capsys.readouterr()
    assert "Traceback" not in output.err
    assert "do-not-print-this" not in output.err
    assert bridge.main(["rotate-certificate", "--config", str(config)]) == 1
    output = capsys.readouterr()
    assert "Traceback" not in output.err
    assert "do-not-print-this" not in output.err


@pytest.mark.parametrize("field,value", [
    ("server", "https://other-vault.example.test"), ("path", "other-mount"),
    ("version", "v1"), ("caProvider", {"type": "ConfigMap", "name": "other", "key": "ca"}),
    ("auth.mountPath", "other-auth"), ("auth.role", "other-role"),
    ("auth.audiences", ["wrong-audience"]),
    ("auth.serviceAccountRef", {"name": "other-account", "audiences": ["vault"]}),
    ("auth.serviceAccountRef", {"name": "other-account", "audiences": ["other"]}),
])
def test_changed_secretstore_is_detached_even_with_ready_secret(world, field, value):
    config, api = world
    bridge.reconcile(config, api)
    name = config["resources"][0]["name"]
    vault = api.objects[api.store_path(name)]["spec"]["provider"]["vault"]
    if field == "auth.audiences":
        vault["auth"]["kubernetes"]["serviceAccountRef"]["audiences"] = value
    elif field.startswith("auth."):
        vault["auth"]["kubernetes"][field.split(".")[1]] = value
    else:
        vault[field] = value
    with pytest.raises(bridge.BridgeError, match="1 unsafe"):
        bridge.reconcile(config, api)
    assert name not in api.objects[api.kbs]["spec"]["kbsSecretResources"]


def test_transient_refresh_failure_retains_exact_verified_version_without_reload(world):
    config, api = world
    bridge.reconcile(config, api)
    before = deepcopy(api.objects)
    name = config["resources"][0]["name"]
    es = api.objects[api.es_path(name)]
    es["status"]["conditions"][0]["status"] = "False"
    api.calls.clear()
    with pytest.raises(bridge.BridgeError, match="0 unsafe.*1 refresh failure"):
        bridge.reconcile(config, api)
    assert api.objects[api.kbs] == before[api.kbs]
    assert api.objects[api.cm] == before[api.cm]
    assert api.writes() == []
    es["status"]["conditions"][0]["status"] = "True"
    assert bridge.reconcile(config, api)["reloadRequested"] is False
    assert api.writes() == []


def test_unverified_secret_version_is_not_retained_during_refresh_failure(world):
    config, api = world
    bridge.reconcile(config, api)
    name = config["resources"][0]["name"]
    api.objects[api.es_path(name)]["status"]["conditions"][0]["status"] = "False"
    api.objects[api.core + "/secrets/" + name]["metadata"]["resourceVersion"] = "2"
    with pytest.raises(bridge.BridgeError, match="1 unsafe"):
        bridge.reconcile(config, api)
    assert name not in api.objects[api.kbs]["spec"]["kbsSecretResources"]


@pytest.mark.parametrize("secret_exists", [False, True])
def test_never_synced_resource_waits_successfully_without_attachment(world, secret_exists):
    config, api = world
    for resource in config["resources"]:
        name = resource["name"]
        api.objects[api.es_path(name)]["status"]["conditions"][0]["status"] = "False"
        if not secret_exists:
            del api.objects[api.core + "/secrets/" + name]
    result = bridge.reconcile(config, api)
    assert result["status"] == "waiting" and result["waiting"] == 3
    assert result["ready"] == 0
    assert api.objects[api.kbs]["spec"]["kbsSecretResources"] == ["attestation-status", "unrelated"]


def test_membership_change_does_not_touch_configmap_or_repeat_reload(world):
    config, api = world
    # A CM patch would conflict, but membership changes use only native reloads.
    api.conflict = api.cm
    assert bridge.reconcile(config, api)["reloadRequested"] is True
    assert [p for _, p, _ in api.writes()] == [api.kbs]
    api.calls.clear()
    assert bridge.reconcile(config, api)["reloadRequested"] is False
    assert api.writes() == []


@pytest.mark.parametrize("conflict_target", ["cm", "kbs"])
def test_rotation_conflicts_converge_without_duplicate_configmap_reload(world, conflict_target):
    config, api = world
    bridge.reconcile(config, api)
    name = config["resources"][0]["name"]
    api.objects[api.core + "/secrets/" + name]["metadata"]["resourceVersion"] = "2"
    api.conflict = getattr(api, conflict_target)
    with pytest.raises(bridge.APIError):
        bridge.reconcile(config, api)
    cm_after_failure = deepcopy(api.objects[api.cm])
    api.conflict = False
    api.calls.clear()
    bridge.reconcile(config, api)
    if conflict_target == "kbs":
        assert api.objects[api.cm] == cm_after_failure
        assert [p for _, p, _ in api.writes()] == [api.kbs]
    api.calls.clear()
    assert bridge.reconcile(config, api)["reloadRequested"] is False
    assert api.writes() == []


@pytest.mark.parametrize("subject", ['special & < > \u2028 \b "', 'unicode-ערך'])
def test_helm_python_identity_parity(tmp_path, subject):
    values = yaml.safe_load((ROOT / "tests/fixtures/trustee-bridge-values.yaml").read_text())
    owner = values["trustee"]["credentialBridge"]["registrations"]["a8cb6cbd0eb62f31"]["owner"]
    owner.update(subject=subject, issuer='https://id.example.test/a?x=<>&q="\u2028')
    path = tmp_path / "values.yaml"
    path.write_text(yaml.safe_dump(values))
    result = subprocess.run(["helm", "template", "test", str(ROOT / "charts/saw-trustee"),
                             "-f", str(path)], text=True, capture_output=True, check=True)
    docs = list(yaml.safe_load_all(result.stdout))
    config = json.loads(next(x for x in docs if x and x["kind"] == "ConfigMap")["data"]["config.json"])
    bridge.validate_config(config)


@pytest.mark.parametrize("host", ["172.30.0.1", "fd00::1"])
def test_main_uses_injected_api_address_and_projected_credentials(world, tmp_path, monkeypatch, capsys, host):
    config, api = world
    path = tmp_path / "config.json"
    path.write_text(json.dumps(config))
    monkeypatch.setenv("KUBERNETES_SERVICE_HOST", host)
    monkeypatch.setenv("KUBERNETES_SERVICE_PORT_HTTPS", "443")
    calls = []
    def factory(server, token, ca):
        calls.append((server, token, ca))
        return api
    monkeypatch.setattr(bridge, "API", factory)
    assert bridge.main(["reconcile", "--config", str(path)]) == 0
    expected_host = "[fd00::1]" if ":" in host else host
    assert calls == [(f"https://{expected_host}:443", bridge.SA_DIR / "token", bridge.SA_DIR / "ca.crt")]
    assert json.loads(capsys.readouterr().out)["ready"] == 3


def test_disabled_main_needs_no_cluster_credentials(tmp_path, monkeypatch, capsys):
    path = tmp_path / "disabled.json"
    path.write_text('{"enabled":false}')
    monkeypatch.delenv("KUBERNETES_SERVICE_HOST", raising=False)
    assert bridge.main(["reconcile", "--config", str(path)]) == 0
    assert json.loads(capsys.readouterr().out) == {"status": "disabled"}


def test_runtime_resource_limit_rejects_oversized_external_config(world):
    config, api = world
    config["resources"] *= 2
    with pytest.raises(bridge.BridgeError, match="at most 3"):
        bridge.reconcile(config, api)
    assert api.calls == []


@pytest.mark.parametrize("failure", ["missing", "deleting", "extra-auth"])
def test_missing_deleting_or_additional_secretstore_auth_is_rejected(world, failure):
    config, api = world
    bridge.reconcile(config, api)
    name = config["resources"][0]["name"]
    store = api.objects[api.store_path(name)]
    if failure == "missing":
        del api.objects[api.store_path(name)]
    elif failure == "deleting":
        store["metadata"]["deletionTimestamp"] = "2026-12-03T00:00:00Z"
    else:
        store["spec"]["provider"]["vault"]["auth"]["tokenSecretRef"] = {"name": "other", "key": "token"}
    with pytest.raises(bridge.BridgeError, match="1 unsafe"):
        bridge.reconcile(config, api)
    assert name not in api.objects[api.kbs]["spec"]["kbsSecretResources"]


def test_qualified_inventory_uses_bounded_named_requests(world):
    config, api = world
    bridge.reconcile(config, api)
    assert len(api.calls) <= 16
    assert all("?" not in path for _, path, _, _, _ in api.calls)
