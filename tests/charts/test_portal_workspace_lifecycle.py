from copy import deepcopy
import json
from runpy import run_path
from types import SimpleNamespace
from uuid import uuid4

import pytest
import yaml

from test_saw_users_chart import ROOT, by_kind, docs_from, helm


@pytest.mark.parametrize("mode", ["container", "kata"])
@pytest.mark.parametrize("apf", [False, True])
def test_portal_creates_operates_and_removes_the_same_three_apps(tmp_path, monkeypatch, mode, apf):
    root = ROOT / "charts/openshell-rhdh"
    pilot = "alice"
    ca = "-----BEGIN CERTIFICATE-----\nY2VydA==\n-----END CERTIFICATE-----\n"
    site = tmp_path / "site.yaml"
    site.write_text(yaml.safe_dump({
        "portal": {"apfWorkspaces": {pilot: {"mode": mode, "profile": "data-science", "caBundle": ca}}},
        "openshellWorkspace": {"apf": {"gatewayImageDigest": "sha256:" + "1" * 64,
                                      "policyBundleSHA256": "2" * 64}},
    } if apf else {}))
    docs = docs_from(helm("template", "saw-portal", str(root), "-f", str(ROOT / "overrides/saw-container.yaml"),
                          "-f", str(site)))
    manifest = next(obj for obj in by_kind(docs, "ConfigMap")
                    if obj["metadata"]["name"].startswith("saw-openshell-workspace-templates-"))
    template_name = manifest["metadata"]["name"]
    assert manifest["immutable"] is True
    templates = manifest["data"]
    for name, body in templates.items():
        (tmp_path / name).write_text(body)
    methods = run_path(root / "files/portal.py")
    direct = methods["direct_workspace"]
    subject = "c7bcaed0-dcd3-4180-8d66-bdf798e32cdb"
    vault_ops = []
    fail_vault_once = mode == "container"
    files = root / "files/profile-catalog.json"
    catalog = json.loads(files.read_text())["profiles"]

    class Store:
        def __init__(self):
            self.objects = {}
            self.version = 0
            self.writes = []

        def call(self, method, path, body=None, **kwargs):
            if method == "GET":
                return deepcopy(self.objects.get(path))
            self.writes.append((method, path))
            if method == "DELETE":
                old = self.objects[path]
                assert old["metadata"]["uid"] == body["preconditions"]["uid"]
                del self.objects[path]
                return None
            assert method in ("POST", "PUT")
            self.version += 1
            data = deepcopy(body)
            metadata = data["metadata"]
            if method == "POST":
                path += "/" + metadata["name"]
                assert path not in self.objects
                metadata["uid"] = str(uuid4())
            else:
                previous = self.objects[path]["metadata"]
                assert previous["resourceVersion"] == metadata["resourceVersion"]
                metadata["uid"] = previous["uid"]
            metadata["resourceVersion"] = str(self.version)
            self.objects[path] = data
            return deepcopy(data)

    store = Store()
    store.objects[f"/api/v1/namespaces/rhdh/configmaps/{template_name}"] = {"data": templates}
    module = direct.__globals__
    monkeypatch.setattr(module["_openshell"], "TEMPLATES", tmp_path)
    monkeypatch.setitem(module, "current_owner_subject", lambda *_args, **_kw: subject)
    monkeypatch.setitem(module, "parse_request", lambda data, catalog: (data["profile"], {"inference": {"key": "test"}}))
    monkeypatch.setitem(module, "public_model_inputs", lambda profile, inputs: {})
    def write_secret(path, values, registry_uid):
        nonlocal fail_vault_once
        if fail_vault_once:
            fail_vault_once = False
            raise module["PortalError"]("Vault unavailable")
        vault_ops.append(("write", path, registry_uid))

    monkeypatch.setitem(module, "vault_client", lambda: SimpleNamespace(
        write_named=write_secret,
        destroy_named=lambda path, uid, current: vault_ops.append(("destroy", path, uid)) if current() else None,
    ))
    monkeypatch.setitem(module, "kube", lambda: store)
    monkeypatch.setenv("ARGO_NAMESPACE", "vp-gitops")
    monkeypatch.setenv("SAW_DEPLOYMENT_MODES", json.dumps(["vm", mode]))
    monkeypatch.setenv("NAMESPACE", "saw-portal")
    monkeypatch.setenv("CATALOG_PATH", str(files))
    monkeypatch.setenv("WORKSPACE_TEMPLATES_NAMESPACE", "rhdh")
    monkeypatch.setenv("WORKSPACE_TEMPLATES_NAME", template_name)
    monkeypatch.setenv("KEYCLOAK_URL", "https://openshell-keycloak-ingress-saw-keycloak.apps.example.com")
    monkeypatch.setenv("KEYCLOAK_REALM", "openshell")
    monkeypatch.setenv("PIPELINE_RUN", "saw-create-alice")
    registry = "/api/v1/namespaces/saw-portal/configmaps/saw-ws-alice"
    desired = "/api/v1/namespaces/saw-alice/configmaps/saw-workspace-desired"
    data = {"profile": "data-science", "deploymentMode": mode, "repoURL": "https://untrusted.example",
            "governance": {"engine": "interceptor" if apf else "apf", "apf": {"caBundle": "untrusted"}}}
    with monkeypatch.context() as invalid_endpoint:
        invalid_endpoint.setitem(module, "approved_endpoint", lambda profile, secrets: "https://untrusted.example")
        with pytest.raises(module["PortalError"], match="inference endpoint"):
            direct(store, "saw-portal", pilot, "create", data, None, catalog, pilot)
    assert not vault_ops and store.call("GET", registry) is None
    if fail_vault_once:
        with pytest.raises(module["PortalError"], match="Vault unavailable"):
            direct(store, "saw-portal", pilot, "create", data, None, catalog, pilot)
        reserved = store.call("GET", registry)
        assert reserved["metadata"]["annotations"][module["CREDENTIAL_WRITER"]] == "saw-create-alice"
        methods["reconcile_direct_workspace"](store, "saw-portal", reserved)
        assert all(obj.get("kind") != "Application" for obj in store.objects.values())
        data["workspaceVersion"] = reserved["metadata"]["resourceVersion"]
        direct(store, "saw-portal", pilot, "create", data, reserved, catalog, pilot)
        assert store.call("GET", registry)["metadata"]["uid"] == reserved["metadata"]["uid"]
    else:
        direct(store, "saw-portal", pilot, "create", data, None, catalog, pilot)
    entry = store.call("GET", registry)
    uid = entry["metadata"]["uid"]
    assert methods["read_entry"](entry).get("governanceEngine") == ("apf" if apf else None)
    assert all("/namespaces/saw-portal/configmaps" in path for _, path in store.writes)
    assert all(obj.get("kind") != "Application" for obj in store.objects.values())
    reconcile = methods["reconcile_direct_workspace"]
    bad_marker = deepcopy(entry)
    bad_marker["metadata"]["labels"]["openshell.pattern/owner"] = "bob"
    with pytest.raises(module["PortalError"], match="invalid owner"):
        reconcile(store, "saw-portal", bad_marker)
    reconcile(store, "saw-portal", entry)
    applications = [obj for obj in store.objects.values() if obj.get("kind") == "Application"]
    assert {obj["metadata"]["name"] for obj in applications} == {"saw-alice", "saw-alice-gateway", "saw-alice-bom"}
    sources = next(obj for obj in applications if obj["metadata"]["name"] == "saw-alice")["spec"]["sources"]
    companion = sources[0]
    values = companion["helm"]["valuesObject"]
    if apf:
        assert values["trustConfigMaps"]["saw-apf-listener-ca"] == {"ca.crt": ca}
        inputs, runtime = (next(source for source in sources if source["helm"]["releaseName"] == release)
                           for release in ("saw-apf-inputs", "saw-apf"))
        assert json.loads(inputs["helm"]["values"])["apf"]["externalSecrets"]["vaultPrefix"] == "secret/data/hub/saw-alice"
        assert json.loads(runtime["helm"]["values"])["policyGateway"]["image"]["digest"] == "sha256:" + "1" * 64
        writer = next(obj for obj in by_kind(docs, "ValidatingAdmissionPolicy")
                      if obj["metadata"]["name"] == "saw-openshell-workspace-writer")
        expected = next(var["expression"] for var in writer["spec"]["variables"] if var["name"] == "apfHelmValues")
        assert json.loads(expected) == {"alice": {"saw-apf": runtime["helm"]["values"],
                                                  "saw-apf-inputs": inputs["helm"]["values"]}}
        ordinary = json.loads(templates[f"{mode}-data-science.json"])["resources"]
        assert all(source["helm"]["releaseName"] != "saw-apf" for obj in ordinary
                   if obj["kind"] == "Application" for source in obj["spec"].get("sources", []))
    assert values["ownerResolver"]["expectedSubject"] == subject
    assert values["workspace"]["vaultPrefix"] == "secret/data/hub/saw-alice"
    assert values["workspace"]["mode"] == mode
    for binding in values["reconciler"]["compiler"]["bindings"].values():
        assert binding["resources"]["limits"] == {"cpu": "2", "memory": "4Gi"}
    gateway = next(obj for obj in applications if obj["metadata"]["name"] == "saw-alice-gateway")
    assert gateway["spec"]["source"]["helm"]["valuesObject"]["resources"]["limits"] == {
        "cpu": "1", "memory": "1Gi",
    }
    assert companion["repoURL"] == "https://example.com/secure-agent-workspace.git"
    assert vault_ops == [("write", "hub/saw-alice/inference", uid)]
    assert all(obj["metadata"]["annotations"]["saw.redhat.com/workspace-registry-uid"] == uid for obj in applications)

    for obj in applications:
        obj["status"] = {"health": {"status": "Healthy"}, "sync": {"status": "Synced"}}
    namespace_path = "/api/v1/namespaces/saw-alice"
    runtime_path = "/api/v1/namespaces/saw-alice/configmaps/saw-runtime-status"
    issuer = "https://openshell-keycloak-ingress-saw-keycloak.apps.example.com/realms/openshell"

    def acknowledge(phase, key):
        snapshot = store.objects[desired]["metadata"]
        acknowledgement = {"namespaceUID": store.objects[namespace_path]["metadata"]["uid"],
                           "ownerIssuer": issuer, "ownerSubject": subject, "desiredUID": snapshot["uid"],
                           "desiredResourceVersion": snapshot["resourceVersion"]}
        store.objects[runtime_path] = {"data": {"status.json": json.dumps({"phase": phase, key: acknowledgement})}}

    acknowledge("GenericReady", "desiredAcknowledgement")
    observe = methods["workspace_status"]
    status = observe(store, pilot, catalog, "saw-portal", "vp-gitops", "example.com", ping=lambda _: True)
    assert status["ready"] is True
    with pytest.raises(module["PortalError"], match="current workspace version"):
        direct(store, "saw-portal", pilot, "create", {"runtimeAction": "stop"}, entry, catalog, pilot)
    with monkeypatch.context() as directory:
        directory.setitem(module, "current_owner_subject", lambda *_args, **_kw: str(uuid4()))
        for action, request in (("create", {"runtimeAction": "stop"}), ("delete", {})):
            with pytest.raises(module["PortalError"], match="owner binding has changed"):
                direct(store, "saw-portal", pilot, action,
                       {**request, "workspaceVersion": entry["metadata"]["resourceVersion"]}, entry, catalog, pilot)
    direct(store, "saw-portal", pilot, "create",
           {"runtimeAction": "stop", "workspaceVersion": entry["metadata"]["resourceVersion"]}, entry, catalog, pilot)
    reconcile(store, "saw-portal", store.call("GET", registry))
    assert json.loads(store.call("GET", desired)["data"]["workspace.json"])["desiredState"] == "Stopped"
    status = observe(store, pilot, catalog, "saw-portal", "vp-gitops", "example.com", ping=lambda _: True)
    assert status["ready"] is False and status["title"] != "Stopped"
    acknowledge("Stopped", "stopAcknowledgement")
    status = observe(store, pilot, catalog, "saw-portal", "vp-gitops", "example.com", ping=lambda _: True)
    assert status["title"] == "Stopped" and status["ready"] is False
    assert store.call("GET", registry)["metadata"]["uid"] == uid
    with pytest.raises(module["PortalError"], match="current workspace version"):
        direct(store, "saw-portal", pilot, "delete", {}, store.call("GET", registry), catalog, pilot)

    monkeypatch.setenv("PIPELINE_RUN", "saw-delete-alice")
    entry = store.call("GET", registry)
    direct(store, "saw-portal", pilot, "delete",
           {"workspaceVersion": entry["metadata"]["resourceVersion"]}, entry, catalog, pilot)
    reconcile(store, "saw-portal", store.call("GET", registry))
    assert all(obj.get("kind") != "Application" for obj in store.objects.values())
    assert "/api/v1/namespaces/saw-alice" in store.objects
    monkeypatch.setenv("PIPELINE_RUN", "saw-retry-delete-alice")
    entry = store.call("GET", registry)
    direct(store, "saw-portal", pilot, "delete",
           {"workspaceVersion": entry["metadata"]["resourceVersion"]}, entry, catalog, pilot)
    reconcile(store, "saw-portal", store.call("GET", registry))
    assert "/api/v1/namespaces/saw-alice" not in store.objects
    methods["finish_delete"](pilot)
    assert store.call("GET", registry) is None
    assert vault_ops == [("write", "hub/saw-alice/inference", uid), ("destroy", "hub/saw-alice/inference", uid)]

    writer = next(obj for obj in by_kind(docs, "Deployment") if obj["metadata"]["name"] == "saw-openshell-workspace-writer")
    assert writer["metadata"]["namespace"] == "rhdh"
    writer_roles = [obj for obj in docs if obj and obj["kind"] in ("RoleBinding", "ClusterRoleBinding")
                    and obj["roleRef"]["name"] == "saw-openshell-workspace-writer"]
    assert {subject["namespace"] for role in writer_roles for subject in role["subjects"]} == {"rhdh"}
    assert all(subject["name"] == "saw-openshell-workspace-writer"
               for role in writer_roles for subject in role["subjects"])
