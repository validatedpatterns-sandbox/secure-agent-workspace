import base64
from copy import deepcopy
import gzip
import hashlib
import json
from runpy import run_path
import subprocess
import tomllib

import pytest
import yaml

from openshell_chart import SANDBOX_API, pinned_archive, render_source
from test_mounted_workspace_contract import workspace_values
from test_saw_users_chart import ROOT, docs_from, helm


pytestmark = pytest.mark.ci_external

INSTALLATION = "a6351221-379b-4b5a-8fad-5fa5aef361c1"
NAMESPACE = "2d4ca1e1-8778-4317-8eb8-981ab93ab954"
SUBJECT = "d4a1464a-b905-4a43-aff8-8440d2d9019c"
PORTAL_REGISTRY = "d334ca46-aa4f-437e-94af-354d402aab22"
ISSUER = "https://openshell-keycloak-ingress-saw-keycloak.apps.pilot.test/realms/openshell"
REGISTRATION = "0123456789abcdef"


def site(intake="git", approved=True):
    user = {"name": "alice", "profiles": ["custom-inference"], "values": {"deployment": {"mode": "kata"}},
            "modelInputs": {"inference.model": "pilot/model"}}
    values = workspace_values(user) if intake == "git" else workspace_values()
    values["global"]["confidential"] = {"enabled": True, "hardware": "azure-peerpods"}
    workspace = values["openshellWorkspace"]
    workspace["oidc"] = {"issuer": ISSUER}
    workspace["kataRuntimeClassDigest"] = "0" * 64
    endpoint = "https://models.example.test/v1"
    workspace["profiles"]["custom-inference"]["customInferenceURL"] = endpoint
    enrollment = {"intake": intake}
    workspace["confidential"] = {"registrations": {"alice": enrollment}}
    if approved:
        identity = json.dumps([INSTALLATION, ISSUER, SUBJECT, REGISTRATION, "supervisor", "inference"], separators=(",", ":"))
        resource = "default/saw-cc-" + hashlib.sha256(identity.encode()).hexdigest()[:56] + "/value"
        bootstrap = {"schemaVersion": 2, "nativeCredentials": {"schemaVersion": 2, "owner": "alice",
                     "registration": REGISTRATION, "bindings": {"CUSTOM_INFERENCE_API_KEY": {
                         "valueFormat": "raw", "key": "api_key", "resource": resource,
                         "endpoints": [{"host": "models.example.test", "port": 443, "path": ""}]}}},
                     "resources": {"inference": resource}, "publicCAFile": "/run/openshell/saw-proxy-ca.pem",
                     "policy": {"markerPrefix": "saw-cred", "allowHosts": ["models.example.test"],
                                "profiles": {"custom-inference": ["models.example.test"]},
                                "bindings": [{"secret": "inference", "key": "api_key", "providers": ["custom-inference"]}]}}
        initdata = b'algorithm="sha256"\n[data]\n"policy.rego"="synthetic chart input"\n'
        enrollment["approval"] = {"installationID": INSTALLATION, "namespaceUID": NAMESPACE, "ownerSubject": SUBJECT,
                                  "ownerIssuer": ISSUER, "registrationID": REGISTRATION, "endpoint": endpoint,
                                  "gatewayImage": "quay.io/example/cc-gateway@sha256:" + "a" * 64,
                                  "reconcilerImage": "quay.io/example/cc-reconciler@sha256:" + "b" * 64,
                                  "runtimeClass": {"name": "kata-remote", "uid": PORTAL_REGISTRY, "sha256": "c" * 64},
                                  "initdataSHA256": hashlib.sha256(initdata).hexdigest(),
                                  "launch": {"image": "quay.io/example/cc-supervisor@sha256:" + "d" * 64,
                                             "init_data": base64.b64encode(gzip.compress(initdata, mtime=0)).decode(),
                                             "bootstrap_json": json.dumps(bootstrap)}}
        if intake == "portal":
            enrollment["approval"]["registryUID"] = PORTAL_REGISTRY
    return values


def arguments(tmp_path, values, chart):
    path = tmp_path / "site.yaml"
    path.write_text(yaml.safe_dump(values))
    return ["template", chart, str(ROOT / "charts" / chart), "-f", str(path)]


def test_pending_git_enrollment_reserves_without_creating_apps(tmp_path):
    objects = docs_from(helm(*arguments(tmp_path, site(approved=False), "saw-users")))
    assert any(doc["kind"] == "Namespace" and doc["metadata"]["name"] == "saw-alice" for doc in objects)
    assert not any(doc["kind"] == "Application" for doc in objects)


def test_ordinary_workspace_survives_foundation_only(tmp_path):
    values = site(approved=False)
    del values["openshellWorkspace"]["confidential"]
    objects = docs_from(helm(*arguments(tmp_path, values, "saw-users")))
    gateway = next(doc for doc in objects if doc["metadata"]["name"] == "saw-alice-gateway")
    driver = gateway["spec"]["source"]["helm"]["valuesObject"]["gatewayConfig"]["openshell.drivers.kubernetes"]
    assert driver["supervisor_runtime_class_name"] == "saw-kata"
    assert "confidential_mode" not in driver


def test_invalid_approval_is_not_treated_as_ordinary_kata(tmp_path):
    values = site()
    del values["openshellWorkspace"]["confidential"]["registrations"]["alice"]["approval"]["namespaceUID"]
    result = subprocess.run(["helm", *arguments(tmp_path, values, "saw-users")], capture_output=True, text=True)
    assert result.returncode != 0
    assert "confidential approval requires namespaceUID" in result.stderr


@pytest.mark.parametrize(("intake", "field", "value", "message"), [
    ("git", "registryUID", "", "must not bind"),
    ("git", "registryUID", PORTAL_REGISTRY, "must not bind"),
    ("portal", "registryUID", None, "registry incarnation"),
    ("git", "endpoint", "https://other.example.test", "HTTPS provider"),
    ("git", "ownerIssuer", "https://other.example.test", "site issuer"),
])
def test_site_approval_rejects_wrong_intake_or_binding(tmp_path, intake, field, value, message):
    values = site(intake)
    approval = values["openshellWorkspace"]["confidential"]["registrations"]["alice"]["approval"]
    if value is None:
        del approval[field]
    else:
        approval[field] = value
    chart = "saw-users" if intake == "git" else "openshell-rhdh"
    result = subprocess.run(["helm", *arguments(tmp_path, values, chart)], capture_output=True, text=True)
    assert result.returncode and message in result.stderr


@pytest.mark.parametrize("mode", ["container", "vm"])
def test_enrollment_never_falls_back_to_another_workspace_backend(tmp_path, mode):
    values = site(approved=False)
    values["users"][0]["values"]["deployment"]["mode"] = mode
    result = subprocess.run(["helm", *arguments(tmp_path, values, "saw-users")], capture_output=True, text=True)
    assert result.returncode != 0
    assert "confidential enrollment requires an explicit Kata workspace" in result.stderr


def test_approved_git_topology_and_credential_boundary(tmp_path):
    objects = docs_from(helm(*arguments(tmp_path, site(), "saw-users")))
    apps = {obj["metadata"]["name"]: obj["spec"] for obj in objects if obj["kind"] == "Application"}
    gateway_source = apps["saw-alice-gateway"]["source"]
    gateway = gateway_source["helm"]["valuesObject"]
    driver = gateway["gatewayConfig"]["openshell.drivers.kubernetes"]
    assert driver["workspace_mode"] == "shared"
    assert driver["confidential_mode"] is True
    assert driver["supervisor_runtime_class_name"] == "kata-remote"
    assert gateway["server"]["defaultRuntimeClassName"] == "saw-kata"
    assert list(driver["confidential_supervisors"]) == ["saw-alice/default--openclaw"]
    sources = {item["path"]: item for item in apps["saw-alice"]["sources"]}
    companion = docs_from(render_source(sources["charts/saw-container-workspace"], "saw-alice", tmp_path / "companion.json",
                                        api_versions=["policy.networking.k8s.io/v1alpha1/AdminNetworkPolicy"]))
    assert not any(doc["kind"] == "ExternalSecret" and doc["metadata"]["name"] == "inference" for doc in companion)
    role = next(doc for doc in companion if doc["kind"] == "Role" and doc["metadata"]["name"] == "saw-alice-gateway-reconciler")
    assert not any("secrets" in rule["resources"] for rule in role["rules"])
    config = next(doc for doc in companion if doc["metadata"]["name"] == "saw-alice-gateway-reconciler-config")
    reconciler = json.loads(config["data"]["controller.json"])
    assert reconciler["compiler"]["confidential"]["installationID"] == INSTALLATION
    assert reconciler["confidentialEnrollment"]["namespaceUID"] == NAMESPACE
    policy = docs_from(render_source(sources["charts/saw-runtime-policies"], "saw-alice", tmp_path / "policy.json",
                                     api_versions=["policy.networking.k8s.io/v1alpha1/AdminNetworkPolicy",
                                                   "admissionregistration.k8s.io/v1/ValidatingAdmissionPolicy"]))
    identity_rule = next(rule for doc in policy if doc["kind"] == "ValidatingAdmissionPolicy"
                         for rule in doc["spec"]["validations"] if NAMESPACE in rule["expression"])
    assert f"dyn(namespaceObject.metadata).?uid.orValue('') == {json.dumps(NAMESPACE)}" in identity_rule["expression"]
    assert any(rule["expression"] == "variables.role != 'supervisor' || "
               "(has(object.spec.enableServiceLinks) && !object.spec.enableServiceLinks)"
               for doc in policy if doc["kind"] == "ValidatingAdmissionPolicy" for rule in doc["spec"]["validations"])
    assert any("object.spec.securityContext.supplementalGroupsPolicy == 'Strict'" in rule["expression"]
               and "object.spec.securityContext.supplementalGroups.size() == 0" in rule["expression"]
               for doc in policy if doc["kind"] == "ValidatingAdmissionPolicy" for rule in doc["spec"]["validations"])
    expressions = {rule["message"]: rule["expression"] for doc in policy if doc["kind"] == "ValidatingAdmissionPolicy"
                   for rule in doc["spec"]["validations"]}
    scc = expressions["ARO confidential supervisors must explicitly require and be admitted under restricted-v2."]
    assert scc.startswith("variables.role != 'supervisor' ||")
    assert "object.metadata.annotations['openshift.io/required-scc'] == 'restricted-v2'" in scc
    assert "object.metadata.annotations['openshift.io/scc'] == 'restricted-v2'" in scc
    volumes = expressions["ARO confidential supervisors require the pinned infrastructure volumes and two default emptyDirs."]
    assert "object.spec.volumes.size() == 5" in volumes
    assert "['run', 'logs'].all" in volumes and "!has(v.emptyDir.sizeLimit)" in volumes
    assert "v.projected.sources[0].serviceAccountToken.expirationSeconds == 3600" in volumes
    mounts = expressions["ARO confidential supervisor mount destinations and access modes must match the measured layout."]
    assert "object.spec.containers[0].volumeMounts.size() == 5" in mounts and "!has(m.subPathExpr)" in mounts
    assert all(path in mounts for path in ("/.openshell/supervisor", "/var/run/secrets/openshell'",
                                          "/var/run/secrets/openshell-tls", "/run/openshell", "/var/log"))
    if archive := pinned_archive():
        upstream = docs_from(render_source(gateway_source, "saw-alice", tmp_path / "upstream.json", chart=archive,
                                           api_versions=[SANDBOX_API]))
        configmap = next(item for item in upstream if "gateway.toml" in item.get("data", {}))
        config = tomllib.loads(configmap["data"]["gateway.toml"])["openshell"]["drivers"]["kubernetes"]
        assert config["confidential_supervisors"] == driver["confidential_supervisors"]
        assert config["supervisor_runtime_class_name"] == "kata-remote"
        statefulset = next(item for item in upstream if item["kind"] == "StatefulSet")
        pod = statefulset["spec"]["template"]["spec"]
        assert not pod.get("runtimeClassName")
        for item in (configmap, statefulset):
            item["metadata"].setdefault("namespace", "saw-alice")
        resolve = run_path(str(ROOT / "tools/confidential/gateway-driver-input.py"))["resolve"]
        effective = resolve(configmap, statefulset)
        assert effective["driver"]["confidential_supervisors"] == driver["confidential_supervisors"]
        assert effective["driver"]["sandbox_attach_request_timeout_seconds"] == int(
            next(env["value"] for container in pod["containers"] for env in container.get("env", [])
                 if env["name"] == "OPENSHELL_ATTACH_REQUEST_TIMEOUT_SECONDS"))


@pytest.mark.parametrize("approved", [False, True])
def test_owner_specific_portal_blueprint(tmp_path, monkeypatch, approved):
    objects = docs_from(helm(*arguments(tmp_path, site("portal", approved), "openshell-rhdh")))
    templates = next(doc["data"] for doc in objects if doc["metadata"]["name"].startswith("saw-openshell-workspace-templates-"))
    assert "kata-custom-inference.json" in templates
    blueprint = json.loads(templates["confidential-alice.json"])
    assert blueprint["owner"] == "alice"
    assert blueprint["namespaceUID"] == (NAMESPACE if approved else "")
    assert blueprint["registryUID"] == (PORTAL_REGISTRY if approved else "")
    assert sum(doc["kind"] == "Application" for doc in blueprint["resources"]) == (3 if approved else 0)
    template = next(yaml.safe_load(doc["data"]["enroll-confidential-workspace.yaml"]) for doc in objects
                    if "enroll-confidential-workspace.yaml" in doc.get("data", {}))
    request = next(step["input"]["body"]["stringData"] for step in template["spec"]["steps"] if step["id"] == "request")
    assert set(request) == {"action", "token", "workspaceVersion", "confidential", "profile", "deploymentMode", "inference.model"}
    pipeline = next(doc["spec"] for doc in objects if doc["kind"] == "Pipeline"
                    and doc["metadata"]["name"] == "saw-workspace-reserve-confidential")
    assert [task["name"] for task in pipeline["tasks"]] == ["register"]
    assert pipeline["tasks"][0]["params"][0]["value"] == request["action"] == "reserve-confidential"
    modules = run_path(ROOT / "charts/openshell-rhdh/files/portal.py")
    publish = modules["publish_direct_workspace"]
    portal = publish.__globals__
    marker_path = "/api/v1/namespaces/saw-portal/configmaps/saw-ws-alice"
    namespace_path = "/api/v1/namespaces/saw-alice"
    marker = {"metadata": {"uid": PORTAL_REGISTRY, "resourceVersion": "10"}}
    entry = {"profiles": ["custom-inference"], "desiredState": "Running", "confidential": True,
             "ownerSubject": SUBJECT, "modelInputs": {"inference.model": "pilot/model"}}
    marker["data"] = {"user.json": json.dumps(entry)}
    reserve = modules["reserve_confidential_workspace"]
    monkeypatch.setitem(portal, "vault_client", lambda: pytest.fail("read or wrote Vault"))
    monkeypatch.setenv("ARGO_NAMESPACE", "vp-gitops")

    class API:
        def __init__(self):
            self.objects = {marker_path: deepcopy(marker)}
            self.writes = []

        def call(self, method, path, body=None, **_):
            if method == "GET":
                return deepcopy(self.objects.get(path))
            self.writes.append((method, path, body))

    api = API()
    if approved:
        pending = deepcopy(blueprint)
        pending.update(namespaceUID="", registryUID="", ownerSubject="")
        with pytest.raises(portal["_openshell"].WorkspaceError, match="Pending enrollment"):
            portal["_openshell"].resources(pending, "alice", PORTAL_REGISTRY, SUBJECT, {})
        pending["resources"] = [doc for doc in pending["resources"] if doc["kind"] in ("Namespace", "NetworkPolicy")]
        namespace = next(doc for doc in portal["_openshell"].resources(pending, "alice", PORTAL_REGISTRY, SUBJECT, {})
                         if doc["kind"] == "Namespace")
        namespace["metadata"].update(uid=NAMESPACE, resourceVersion="11")
        api.objects[namespace_path] = namespace
        for stale_marker in ({"metadata": {"uid": NAMESPACE}}, marker):
            if stale_marker is marker:
                namespace["metadata"]["uid"] = PORTAL_REGISTRY
            with pytest.raises(portal["PortalError"], match="incarnation"):
                publish(api, "alice", marker_path, stale_marker, entry, blueprint)
        namespace["metadata"]["uid"] = NAMESPACE
        assert not api.writes
    else:
        data = {**request, "inference.model": "pilot/model"}
        with pytest.raises(portal["PortalError"], match="public model"):
            reserve(api, "saw-portal", "alice", {**data, "inference.api_key": "forbidden"}, None, blueprint, ISSUER, SUBJECT, "alice")
        assert not api.writes
        reserve(api, "saw-portal", "alice", data, None, blueprint, ISSUER, SUBJECT, "alice")
        (verb, _, registry), = api.writes
        registry_entry = json.loads(registry["data"]["user.json"])
        assert verb == "POST" and registry["kind"] == "ConfigMap"
        assert registry_entry["confidential"] is True and registry_entry["ownerSubject"] == SUBJECT
        assert "vaultPrefix" not in registry_entry and "vaultNames" not in registry_entry
        api.writes.clear()
    publish(api, "alice", marker_path, marker, entry, blueprint)
    kinds = [body["kind"] for _, _, body in api.writes]
    assert kinds.count("Application") == (3 if approved else 0)
    assert "Secret" not in kinds and "ExternalSecret" not in kinds
    if approved:
        desired_path = namespace_path + "/configmaps/saw-workspace-desired"
        api.objects[desired_path] = next(body for _, _, body in api.writes if body["kind"] == "ConfigMap")
        api.writes.clear()
        stop = portal["_openshell"].stop_confidential
        with pytest.raises(portal["_openshell"].WorkspaceError, match="incarnation"):
            stop(api, "alice", NAMESPACE, lambda: True)
        stop(api, "alice", PORTAL_REGISTRY, lambda: False)
        assert not api.writes
        stop(api, "alice", PORTAL_REGISTRY, lambda: True)
        (method, path, stopped), = api.writes
        assert (method, path) == ("PUT", desired_path)
        assert json.loads(stopped["data"]["workspace.json"])["desiredState"] == "Stopped"


def test_portal_apf_blueprint_is_separate_from_confidential_enrollment(tmp_path):
    values = site("portal", approved=False)
    apf = {"mode": "kata", "profile": "data-science",
           "caBundle": "-----BEGIN CERTIFICATE-----\nY2VydA==\n-----END CERTIFICATE-----\n"}
    values["portal"] = {"apfWorkspaces": {"bob": apf}}
    values["openshellWorkspace"]["apf"] = {"gatewayImageDigest": "sha256:" + "1" * 64,
                                           "policyBundleSHA256": "2" * 64}
    objects = docs_from(helm(*arguments(tmp_path, values, "openshell-rhdh")))
    templates = next(doc["data"] for doc in objects if doc["metadata"]["name"].startswith("saw-openshell-workspace-templates-"))
    assert "kata-data-science.json" in templates
    assert json.loads(templates["kata.data-science.bob.apf.json"])["owner"] == "bob"
    assert json.loads(templates["confidential-alice.json"])["confidential"] is True

    values["portal"]["apfWorkspaces"] = {"alice": apf}
    result = helm(*arguments(tmp_path, values, "openshell-rhdh"))
    assert result.returncode != 0
    assert "default governance" in result.stderr


def test_portal_ordinary_and_apf_blueprints_survive_foundation_only(tmp_path):
    values = site("portal", approved=False)
    del values["openshellWorkspace"]["confidential"]
    apf = {"mode": "kata", "profile": "data-science",
           "caBundle": "-----BEGIN CERTIFICATE-----\nY2VydA==\n-----END CERTIFICATE-----\n"}
    values["portal"] = {"apfWorkspaces": {"bob": apf}}
    values["openshellWorkspace"]["apf"] = {"gatewayImageDigest": "sha256:" + "1" * 64,
                                           "policyBundleSHA256": "2" * 64}
    objects = docs_from(helm(*arguments(tmp_path, values, "openshell-rhdh")))
    templates = next(doc["data"] for doc in objects if doc["metadata"]["name"].startswith("saw-openshell-workspace-templates-"))
    assert "kata-data-science.json" in templates
    assert json.loads(templates["kata.data-science.bob.apf.json"])["owner"] == "bob"
    assert not any(name.startswith("confidential-") for name in templates)
    assert not any(doc["metadata"]["name"] == "saw-workspace-reserve-confidential" for doc in objects)
