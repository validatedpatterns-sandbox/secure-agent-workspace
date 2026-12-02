"""Registration staging, failure handling, and reloads without key reads."""
from copy import deepcopy
import importlib.util
import json
from pathlib import Path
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
            "metadata": {"uid": "trustee-uid"}, "spec": {"profileType": "Restricted"},
            "status": {"kbsConfigRef": {"name": config["kbsConfigName"], "namespace": ns}}}
        self.objects[self.kbs] = {"metadata": {"resourceVersion": "1", "ownerReferences": owner},
                                 "spec": {"kbsSecretResources": ["attestation-status", "unrelated"],
                                          "kbsConfigMapName": config["kbsConfigName"], "other": "preserve"}}
        self.objects[self.cm] = {"metadata": {"resourceVersion": "1", "ownerReferences": owner,
                                               "annotations": {"unrelated": "preserve"}},
                                 "data": {"kbs-config.toml": "DO NOT CHANGE"}}
        self.objects[self.policy] = {"spec": {"podSelector": {"matchLabels": {"app": "kbs"}},
                                               "policyTypes": ["Ingress"], "ingress": []}}
        for doc in documents:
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
            if self.conflict:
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


def test_initial_staging_preserves_unrelated_resources_and_only_reads_metadata(world):
    config, api = world
    assert bridge.reconcile(config, api) == {"registered": 3, "ready": 3, "reloadRequested": True}
    assert set(api.objects[api.kbs]["spec"]["kbsSecretResources"]) == {
        "attestation-status", "unrelated", *(x["name"] for x in config["resources"])}
    assert api.objects[api.kbs]["spec"]["other"] == "preserve"
    assert api.objects[api.cm]["data"] == {"kbs-config.toml": "DO NOT CHANGE"}
    assert api.objects[api.cm]["metadata"]["annotations"]["unrelated"] == "preserve"
    assert all(meta for m, p, _, meta, _ in api.calls if "/secrets/" in p)
    assert {p for _, p, _ in api.writes()} == {api.kbs, api.cm}


def test_repeat_reconciliation_and_eso_refresh_without_data_changes_are_quiet(world):
    config, api = world
    bridge.reconcile(config, api)
    api.calls.clear()
    for resource in config["resources"]:
        api.objects[api.es_path(resource["name"])]["status"]["refreshTime"] = "2026-12-02T00:00:00Z"
    assert bridge.reconcile(config, api)["reloadRequested"] is False
    assert api.writes() == []


def test_rotation_only_updates_metadata_on_the_watched_configmap(world):
    config, api = world
    bridge.reconcile(config, api)
    previous = api.objects[api.cm]["metadata"]["annotations"][bridge.REVISION]
    resource = config["resources"][0]
    api.objects[api.core + "/secrets/" + resource["name"]]["metadata"]["resourceVersion"] = "2"
    api.calls.clear()
    assert bridge.reconcile(config, api)["reloadRequested"] is True
    assert [(m, p) for m, p, _ in api.writes()] == [("PATCH", api.cm)]
    assert api.objects[api.cm]["metadata"]["annotations"][bridge.REVISION] != previous
    assert all(op["path"].startswith("/metadata/") for op in api.writes()[0][2])


@pytest.mark.parametrize("failure", ["not-ready", "missing-secret", "wrong-owner", "foreign-path", "unsafe-template", "stale-source", "deleting"])
def test_failed_source_is_detached_without_deleting_the_retained_secret(world, failure):
    config, api = world
    bridge.reconcile(config, api)
    name = config["resources"][0]["name"]
    secret_path = api.core + "/secrets/" + name
    es = api.objects[api.es_path(name)]
    if failure == "not-ready":
        es["status"]["conditions"][0]["status"] = "False"
    elif failure == "missing-secret":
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
    with pytest.raises(bridge.BridgeError, match="1 resource.*pending"):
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
