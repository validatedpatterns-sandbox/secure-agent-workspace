import base64
import gzip
import hashlib
import json
from runpy import run_path
import subprocess

import pytest
import yaml

from test_mounted_workspace_contract import workspace_values
from test_saw_users_chart import ROOT, docs_from, helm


pytestmark = pytest.mark.ci_external

INSTALLATION = "a6351221-379b-4b5a-8fad-5fa5aef361c1"
NAMESPACE = "2d4ca1e1-8778-4317-8eb8-981ab93ab954"
SUBJECT = "d4a1464a-b905-4a43-aff8-8440d2d9019c"
PORTAL_REGISTRY = "d334ca46-aa4f-437e-94af-354d402aab22"
ISSUER = "https://openshell-keycloak-ingress-saw-keycloak.apps.pilot.test/realms/openshell"
REGISTRATION = "0123456789abcdef"
DISABLED = "ARO confidential supervisor enrollment is disabled pending live qualification"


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


@pytest.mark.parametrize(("chart", "intake"), [("saw-users", "git"), ("openshell-rhdh", "portal")])
@pytest.mark.parametrize("approval", ["pending", "complete", "incomplete"])
def test_foundation_rejects_confidential_enrollment_before_rendering(tmp_path, chart, intake, approval):
    values = site(intake, approved=approval != "pending")
    if approval == "incomplete":
        del values["openshellWorkspace"]["confidential"]["registrations"]["alice"]["approval"]["namespaceUID"]
    result = helm(*arguments(tmp_path, values, chart))
    assert result.returncode != 0
    assert DISABLED in result.stderr
    assert not result.stdout


def test_ordinary_workspace_survives_foundation_only(tmp_path):
    values = site(approved=False)
    del values["openshellWorkspace"]["confidential"]
    objects = docs_from(helm(*arguments(tmp_path, values, "saw-users")))
    gateway = next(doc for doc in objects if doc["metadata"]["name"] == "saw-alice-gateway")
    driver = gateway["spec"]["source"]["helm"]["valuesObject"]["gatewayConfig"]["openshell.drivers.kubernetes"]
    assert driver["supervisor_runtime_class_name"] == "saw-kata"
    assert "confidential_mode" not in driver


@pytest.mark.parametrize("mode", ["container", "vm"])
def test_enrollment_never_falls_back_to_another_workspace_backend(tmp_path, mode):
    values = site(approved=False)
    values["users"][0]["values"]["deployment"]["mode"] = mode
    result = subprocess.run(["helm", *arguments(tmp_path, values, "saw-users")], capture_output=True, text=True)
    assert result.returncode != 0
    assert "confidential enrollment requires an explicit Kata workspace" in result.stderr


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


def test_portal_refuses_stale_confidential_intake_and_registry():
    portal = run_path(ROOT / "charts/openshell-rhdh/files/portal.py")
    request = {"action": "reserve-confidential", "confidential": "true"}
    entry = {"confidential": True, "workspaceSource": "portal"}
    marker = {"data": {"user.json": json.dumps(entry)}}

    class NoAPI:
        def call(self, *args, **kwargs):
            pytest.fail("confidential intake must not access the API")

    api = NoAPI()
    with pytest.raises(portal["PortalError"], match=DISABLED):
        portal["direct_workspace"](api, "saw-portal", "alice", "create", request, None, {}, "alice")
    with pytest.raises(portal["PortalError"], match=DISABLED):
        portal["direct_workspace"](api, "saw-portal", "alice", "create", {"runtimeAction": "start"}, marker, {}, "alice")
    with pytest.raises(portal["PortalError"], match=DISABLED):
        portal["publish_direct_workspace"](api, "alice", "/registry", marker, entry, {})
