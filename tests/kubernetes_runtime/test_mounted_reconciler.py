import base64
import copy
import gzip
import hashlib
import json
from pathlib import Path

import pytest
import yaml

from saw_kubernetes.adapters import ApiError, InputError
from saw_kubernetes.compiler import OWNER
from saw_kubernetes.confidential import credential_bindings, placement_digest
from saw_kubernetes.reconcile import MountedController, MountedGateway, fail, relay_configmap
from .test_runtime import FakeGateway, flat_profile, mutate, sandbox, source


NAMESPACE = "saw-alice"
UID = "a6351221-379b-4b5a-8fad-5fa5aef361c1"
SUBJECT = "414cb86d-f4ae-45bf-a25a-beb8380e31af"
ISSUER = "https://issuer.example.test/realms/saw"


def resource(name, uid, **fields):
    return {"metadata": {"name": name, "uid": uid, "resourceVersion": "one",
                         "labels": {OWNER: NAMESPACE}}, **fields}


class WorkspaceAPI:
    def __init__(self, files):
        self.base = f"/api/v1/namespaces/{NAMESPACE}"
        self.objects = {
            self.base: resource(NAMESPACE, UID),
            self.base + "/configmaps/saw-owner-subject": resource("saw-owner-subject", "owner", data={
                "subject": SUBJECT, "issuer": ISSUER, "namespaceUID": UID,
            }),
            self.base + "/configmaps/saw-workspace-desired": resource("saw-workspace-desired", "desired", data={
                "workspace.json": json.dumps({"schemaVersion": 1, "profile": "developer", "desiredState": "Running"}),
            }),
            self.base + "/configmaps/saw-bom-profiles": resource("saw-bom-profiles", "bom", data=files),
            self.base + "/configmaps/saw-runtime-status": resource("saw-runtime-status", "status"),
            self.base + "/persistentvolumeclaims/workspace-toolbox": resource("workspace-toolbox", "claim", status={"phase": "Bound"}),
        }
        self.objects[self.base + "/configmaps/saw-owner-subject"]["metadata"]["annotations"] = {
            "saw.redhat.com/owner-resolution": "resolved",
        }
        pvc = self.objects[self.base + "/persistentvolumeclaims/workspace-toolbox"]["metadata"]
        pvc["labels"].update({"openshell.ai/sandbox-attachable": "true", "openshell.ai/sandbox-attachable-workspace": "default"})
        pvc["annotations"] = {"argocd.argoproj.io/sync-options": "Prune=false,Delete=false"}

    def request(self, method, path, body=None):
        if method == "PUT":
            assert path == self.base + "/configmaps/saw-runtime-status"
            assert body["metadata"]["resourceVersion"] == self.objects[path]["metadata"]["resourceVersion"]
            self.objects[path].update(data=body["data"])
        else:
            assert method == "GET"
        return copy.deepcopy(self.objects[path])


@pytest.fixture
def mounted(source, tmp_path):
    api = WorkspaceAPI(flat_profile(source))
    gateway = FakeGateway()
    gateway.workspaces["default"]["metadata"]["id"] = "ddfbacf5-57db-47e4-aa40-125ee00baf53"
    previous_call = gateway.call
    gateway.call = lambda method, request: {"profiles": []} if method == "ListProviderProfiles" else previous_call(method, request)
    gateway.close = lambda: None
    config = {"namespace": NAMESPACE, "gateway": NAMESPACE + "-gateway", "ownerIssuer": ISSUER,
              "approvedProfiles": ["developer"], "compiler": {
                  "mode": "container", "gatewayVersion": "0.1.2-rhaiv.6", "bindings": source[1]["bindings"],
              }}
    mount = tmp_path / "identity"
    mount.mkdir()
    (mount / "..2026_01").mkdir()
    (mount / "..data").symlink_to("..2026_01")
    controller = MountedController(config, api, tmp_path / "state", mount,
                                   gateway_factory=lambda *_: gateway, verify_boundary=lambda _: None)
    return controller, api, gateway


@pytest.mark.parametrize("input_source", ["namespace", "compiler", "enrollment", "retained-plan"])
def test_mounted_aro_launch_is_blocked_before_gateway_access(mounted, input_source, monkeypatch):
    controller, api, _ = mounted
    if input_source == "namespace":
        api.objects[api.base]["metadata"]["labels"]["saw.redhat.com/workspace-confidential"] = "true"
    elif input_source == "compiler":
        controller.config["compiler"]["confidential"] = {}
    elif input_source == "enrollment":
        controller.config["confidentialEnrollment"] = {}
    else:
        identity, _, _ = controller._observe({})
        controller.state.save({"identity": identity, "plan": {"confidential": {}}})
    monkeypatch.setattr(controller.connection, "open", lambda: pytest.fail("connected to the gateway"))
    retained = controller.state.load()

    assert controller.run_once() == {"phase": "Pending", "reason": "ConfidentialApprovalRejected"}
    assert controller.state.load() == retained


@pytest.mark.parametrize(("intake", "changed"), [
    ("git", None), ("git", "unexpected-registry"), ("git", "empty-registry"),
    ("portal", "missing-registry"), ("portal", "empty-registry"), (None, None), ("other", None),
    *(("portal", change) for change in (None, "namespace", "subject", "registry", "runtime", "initdata", "endpoint",
                                        "policy-only", "wrong-kbs", "untrusted-transport", "inline-credentials", "invalid-ca",
                                        "deleting", "foreign-binding", "missing-endpoint")),
])
def test_mounted_aro_enrollment_is_bound_to_live_identity_and_launch(mounted, intake, changed):
    controller, api, _ = mounted
    namespace = api.objects[api.base]["metadata"]
    registry_uid = "d334ca46-aa4f-437e-94af-354d402aab22"
    namespace["labels"]["saw.redhat.com/workspace-confidential"] = "true"
    if intake is not None:
        namespace["labels"]["saw.redhat.com/workspace-intake"] = intake
    registry_path = "/api/v1/namespaces/saw-portal/configmaps/saw-ws-alice"
    api.objects[registry_path] = resource("saw-ws-alice", registry_uid, data={"user.json": json.dumps({
        "name": "alice", "workspaceSource": "portal", "confidential": True, "profiles": ["custom-inference"],
        "ownerIssuer": ISSUER, "ownerSubject": SUBJECT,
    })})
    runtime_path = "/apis/node.k8s.io/v1/runtimeclasses/kata-remote"
    runtime = resource("kata-remote", "runtime-uid", handler="kata-remote", scheduling={"nodeSelector": {"aro": "true"}})
    api.objects[runtime_path] = runtime
    installation = "2d4ca1e1-8778-4317-8eb8-981ab93ab954"
    registration = "abcdef0123456789"
    identifier = json.dumps([installation, ISSUER, SUBJECT, registration, "supervisor", "inference"], separators=(",", ":"))
    resource_path = "default/saw-cc-" + hashlib.sha256(identifier.encode()).hexdigest()[:56] + "/value"
    initdata = {"policy.rego": "fixture"}
    if changed != "policy-only":
        origin = "https://kbs.example.test" if changed != "untrusted-transport" else "http://kbs.example.test"
        cdh_origin = origin if changed != "wrong-kbs" else "https://other.example.test"
        ca = Path(__file__).with_name("kbs-test-ca.pem").read_text()
        if changed == "invalid-ca":
            ca = "-----BEGIN CERTIFICATE-----\ninvalid\n-----END CERTIFICATE-----\n"
        credentials = '["test-value"]' if changed == "inline-credentials" else "[]"
        initdata["aa.toml"] = (f'[token_configs.coco_as]\nurl = "{origin}"\n'
                              f'[token_configs.kbs]\nurl = "{origin}"\ncert = {json.dumps(ca)}\n')
        initdata["cdh.toml"] = (f'socket = "unix:///run/confidential-containers/cdh.sock"\ncredentials = {credentials}\n'
                               f'[kbc]\nname = "cc_kbc"\nurl = "{cdh_origin}"\nkbs_cert = {json.dumps(ca)}\n')
    raw = ('algorithm="sha256"\nversion="0.1.0"\n[data]\n' + "".join(
        f'{json.dumps(filename)} = {json.dumps(contents)}\n' for filename, contents in initdata.items())).encode()
    bootstrap = {"schemaVersion": 2, "nativeCredentials": {"schemaVersion": 2, "owner": "alice", "registration": registration,
                 "bindings": {"CUSTOM_INFERENCE_API_KEY": {"key": "api_key", "resource": resource_path, "valueFormat": "raw",
                    "endpoints": [{"host": "models.example.test", "port": 443, "path": ""}]}}}}
    slot = "default/openclaw"
    launch = {"image": "quay.io/example/supervisor@sha256:" + "a" * 64,
              "bootstrap_json": json.dumps(bootstrap), "init_data": base64.b64encode(gzip.compress(raw)).decode()}
    approval = {"namespaceUID": UID, "ownerSubject": SUBJECT,
                "launches": {slot: launch}, "trusteeNamespace": "trustee-operator-system"}
    if changed == "empty-registry":
        approval["registry"] = {}
    elif (intake == "portal" and changed != "missing-registry") or changed == "unexpected-registry":
        approval["registry"] = {"namespace": "saw-portal", "uid": registry_uid}
        namespace["annotations"] = {"saw.redhat.com/workspace-registry-uid": registry_uid}
    config = {"mode": "kata", "ownerID": UID, "ownerSubject": SUBJECT, "bindings": {slot: {}},
              "credentialBindings": [{"secret": "inference", "key": "api_key", "type": "custom-inference"}],
              "customInferenceURL": "https://models.example.test/v1", "confidential": {
                  "hardware": "azure-peerpods", "installationID": installation, "ownerIssuer": ISSUER,
                  "runtimeClass": {"name": "kata-remote", "uid": "runtime-uid", "sha256": placement_digest(runtime)},
                  "registrationID": registration, "initdataSHA256": hashlib.sha256(raw).hexdigest(),
                  "bindings": [{"secret": "inference", "key": "api_key", "type": "custom-inference",
                                "uri": "kbs:///" + resource_path}]}}
    controller.config["confidentialEnrollment"] = approval
    assert credential_bindings(config)[("inference", "api_key", "custom-inference")]["uri"] == "kbs:///" + resource_path
    identity = {"namespace": UID, "subject": SUBJECT, "issuer": ISSUER}
    if changed == "namespace":
        identity["namespace"] = installation
    elif changed == "subject":
        identity["subject"] = registry_uid
    elif changed == "registry":
        api.objects[registry_path]["metadata"]["uid"] = UID
    elif changed == "deleting":
        api.objects[registry_path]["metadata"]["deletionTimestamp"] = "2026-12-30T00:00:00Z"
    elif changed == "foreign-binding":
        config["confidential"]["bindings"][0]["uri"] = "kbs:///default/other-owner/value"
    elif changed == "missing-endpoint":
        del config["customInferenceURL"]
    elif changed == "runtime":
        runtime["scheduling"] = {}
    elif changed == "initdata":
        launch["init_data"] = base64.b64encode(gzip.compress(raw + b"\n")).decode()
    elif changed == "endpoint":
        config["customInferenceURL"] = "https://other.example.test/v1"
    observed = {api.base: api.objects[api.base]}
    if changed or intake not in ("git", "portal"):
        identity_conflict = intake not in ("git", "portal") or changed in (
            "namespace", "subject", "registry", "deleting", "unexpected-registry", "missing-registry", "empty-registry")
        reason = "IdentityConflict" if identity_conflict else "ConfidentialApprovalRejected"
        with pytest.raises(InputError, match=reason):
            controller._verify_confidential(config, identity, observed)
    else:
        controller._verify_confidential(config, identity, observed)
        expected_paths = {api.base, runtime_path}
        if intake == "portal":
            expected_paths.add(registry_path)
        assert set(observed) == expected_paths
        controller.config["compiler"] = config
        check = lambda state: controller._running_approval("custom-inference", identity, observed, state)
        initial = check({})
        retained = {"plan": {"confidential": copy.deepcopy(config["confidential"])}, "approvalDigest": initial}
        assert initial and check(retained) == initial
        for stale in ({"plan": retained["plan"]}, dict(retained, plan={}), dict(retained, approvalDigest="old")):
            with pytest.raises(InputError, match="ConfidentialApprovalRejected"):
                check(stale)
        launch["image"] = "quay.io/example/supervisor@sha256:" + "c" * 64
        with pytest.raises(InputError, match="ConfidentialApprovalRejected"):
            check(retained)
        del controller.config["confidentialEnrollment"]
        with pytest.raises(InputError, match="ConfidentialApprovalRejected"):
            check(retained)


def test_real_compiler_and_core_apply_without_enrollment(mounted):
    controller, api, gateway = mounted
    assert controller.run_once()["phase"] == "Pending"
    assert controller.run_once()["phase"] == "Pending"
    gateway.sandboxes[("default", "toolbox")]["status"]["phase"] = "SANDBOX_PHASE_READY"
    ready = controller.run_once()
    assert ready["phase"] == "GenericReady"
    assert ready["desiredAcknowledgement"] == {"namespaceUID": UID, "ownerIssuer": ISSUER,
                                               "ownerSubject": SUBJECT, "desiredUID": "desired",
                                               "desiredResourceVersion": "one"}
    assert gateway.members["default"] == [{"principal_subject": SUBJECT, "role": "WORKSPACE_ROLE_ADMIN"}]
    created = gateway.sandboxes[("default", "toolbox")]
    assert created["metadata"]["labels"][OWNER] == UID
    bom = api.objects[api.base + "/configmaps/saw-bom-profiles"]
    bom["metadata"]["resourceVersion"] = "two"
    bom["data"]["profiles__developer__default__sandbox.yaml"] += "\n# Valid BOM change without enrollment"
    assert controller.run_once()["phase"] == "GenericReady"
    assert sum(method == "CreateSandbox" for method, _ in gateway.calls) == 1
    status = api.objects[api.base + "/configmaps/saw-runtime-status"]["data"]
    assert "observedGeneration" not in status["status.json"]


def test_reconciler_recovers_when_provider_secret_appears(mounted, source, tmp_path):
    initial, api, gateway = mounted
    mutate(source, "providers.yaml", lambda doc: doc["spec"]["providers"].append(
        {"name": "openai", "type": "openai", "credentialSecret": "inference"}))
    sandbox(source, lambda spec: spec.update(providers=["openai"]))
    api.objects[api.base + "/configmaps/saw-bom-profiles"]["data"] = flat_profile(source)
    config = copy.deepcopy(initial.config)
    config["compiler"]["credentialBindings"] = [{"type": "openai", "secret": "inference", "key": "api_key"}]
    secret_path = api.base + "/secrets/inference"
    original_request = api.request
    original_call = gateway.call

    def request(method, path, body=None):
        if method == "GET" and path == secret_path and path not in api.objects:
            raise ApiError(404)
        return original_request(method, path, body)

    def call(method, payload):
        if method == "GetProviderProfile":
            return {"profile": {"id": "openai", "credentials": [{"env_vars": ["OPENAI_API_KEY"]}]}}
        response = original_call(method, payload)
        if method == "CreateProvider":
            provider = response["provider"]
            assert provider["credentials"] == {"OPENAI_API_KEY": "test-token"}
            provider["metadata"]["resource_version"] = "one"
            provider["credentials"] = {"OPENAI_API_KEY": "REDACTED"}
        return response

    api.request, gateway.call = request, call
    controller = MountedController(config, api, tmp_path / "state", initial.connection.directory,
                                   gateway_factory=lambda *_: gateway, verify_boundary=lambda _: None)
    desired_path = api.base + "/configmaps/saw-workspace-desired"
    desired = copy.deepcopy(api.objects[desired_path])

    assert controller.run_once()["phase"] == "Pending"
    assert controller.run_once() == {"phase": "Pending", "reason": "DependencyPending"}
    assert not gateway.providers and not gateway.sandboxes
    revision = controller.state.load()["revision"]

    api.objects[secret_path] = resource("inference", "provider-secret",
                                        data={"api_key": base64.b64encode(b"test-token").decode()})
    assert controller.run_once()["phase"] == "Pending"  # provider creation
    assert controller.run_once()["phase"] == "Pending"  # sandbox creation
    gateway.sandboxes[("default", "toolbox")]["status"]["phase"] = "SANDBOX_PHASE_READY"
    assert controller.run_once()["phase"] == "GenericReady"
    assert controller.state.load()["revision"] == revision
    assert api.objects[desired_path] == desired
    assert [method for method, _ in gateway.calls if method.startswith("Create")] == ["CreateProvider", "CreateSandbox"]


def test_subject_replacement_blocks_mutations(mounted):
    controller, api, gateway = mounted
    controller.run_once()
    old_calls = len(gateway.calls)
    api.objects[api.base + "/configmaps/saw-owner-subject"]["data"]["subject"] = "2d0a3882-7cff-4f36-86fc-826a400d3fb8"
    assert controller.run_once()["reason"] == "IdentityConflict"
    assert len(gateway.calls) == old_calls


def test_desired_revision_change_fences_gateway_mutation(mounted):
    controller, api, gateway = mounted
    call = gateway.call
    def change(method, request):
        if method == "GetGatewayInfo":
            api.objects[api.base + "/configmaps/saw-workspace-desired"]["metadata"]["resourceVersion"] = "new"
        return call(method, request)
    gateway.call = change

    assert controller.run_once()["reason"] == "InputsChanged"
    assert gateway.members == {}
    assert not gateway.sandboxes


@pytest.fixture
def boundary_clock(mounted):
    controller, api, _ = mounted
    clock = {"now": 10.0, "checks": 0, "valid": True, "duration": 0}

    def verify(observations):
        clock["checks"] += 1
        clock["now"] += clock["duration"]
        path = api.base + "/networkpolicies/approved-test-boundary"
        observations[path] = controller._read(path)
        if not clock["valid"]:
            fail("BoundaryPending")

    api.objects[api.base + "/networkpolicies/approved-test-boundary"] = resource("approved-test-boundary", "boundary")
    controller.verify_boundary = verify
    controller.monotonic = lambda: clock["now"]
    return clock


def test_unchanged_idle_passes_skip_boundary_with_bounded_refresh(mounted, boundary_clock):
    controller, api, gateway = mounted
    controller.run_once()
    controller.run_once()
    gateway.sandboxes["default", "toolbox"]["status"]["phase"] = "SANDBOX_PHASE_READY"
    before = boundary_clock["checks"]
    assert controller.run_once()["phase"] == "GenericReady"
    assert boundary_clock["checks"] == before

    desired = api.objects[api.base + "/configmaps/saw-workspace-desired"]
    desired["metadata"]["resourceVersion"] = "changed"
    assert controller.run_once()["phase"] == "GenericReady"
    assert boundary_clock["checks"] == before + 1

    boundary_clock.update(now=150, valid=False)
    assert controller.run_once()["reason"] == "BoundaryPending"
    assert boundary_clock["checks"] == before + 2


def test_invalid_boundary_prevents_mutation_even_with_valid_idle_cache(mounted, boundary_clock):
    controller, _, gateway = mounted
    controller.run_once()
    controller.run_once()
    sandbox = gateway.sandboxes["default", "toolbox"]
    sandbox["status"]["phase"] = "SANDBOX_PHASE_READY"
    assert controller.run_once()["phase"] == "GenericReady"

    sandbox["status"]["phase"] = "SANDBOX_PHASE_STOPPED"
    boundary_clock["valid"] = False
    assert controller.run_once()["reason"] == "BoundaryPending"
    assert all(method != "StartSandbox" for method, _ in gateway.calls)


def test_slow_consistent_boundary_allows_progress(mounted, boundary_clock):
    controller, _, gateway = mounted
    boundary_clock["duration"] = 20
    assert controller.run_once()["phase"] == "Pending"
    assert gateway.members["default"] == [{"principal_subject": SUBJECT, "role": "WORKSPACE_ROLE_ADMIN"}]
    assert controller.run_once()["phase"] == "Pending"
    assert ("default", "toolbox") in gateway.sandboxes


@pytest.mark.parametrize("interrupt,checks,created", [
    ("none", 1, {"toolbox", "toolbox-two"}), ("owner", 1, {"toolbox"}), ("expired", 2, {"toolbox"}),
])
def test_multiple_writes_share_a_fresh_boundary_but_keep_race_fences(mounted, boundary_clock, interrupt, checks, created):
    controller, api, gateway = mounted
    bindings = controller.config["compiler"]["bindings"]
    bindings["default/toolbox-two"] = copy.deepcopy(bindings["default/toolbox"])
    bindings["default/toolbox-two"]["workspace"]["claimName"] = "workspace-toolbox-two"
    original = api.objects[api.base + "/persistentvolumeclaims/workspace-toolbox"]
    api.objects[api.base + "/persistentvolumeclaims/workspace-toolbox-two"] = {
        **original, "metadata": {**original["metadata"], "name": "workspace-toolbox-two", "uid": "claim-two"},
    }
    bom = api.objects[api.base + "/configmaps/saw-bom-profiles"]["data"]
    key = "profiles__developer__default__sandbox.yaml"
    manifest = yaml.safe_load(bom[key])
    entries = manifest["spec"]["sandboxes"]
    entries.append({**entries[0], "name": "toolbox-two"})
    bom[key] = yaml.safe_dump(manifest)
    controller.run_once()

    real_call = gateway.call

    def concurrent_change(method, request):
        response = real_call(method, request)
        if method == "CreateSandbox" and request["name"] == "toolbox":
            if interrupt == "owner":
                api.objects[api.base + "/configmaps/saw-owner-subject"]["metadata"]["resourceVersion"] = "changed"
            elif interrupt == "expired":
                boundary_clock.update(now=100, valid=False)
        return response

    gateway.call = concurrent_change
    before = boundary_clock["checks"]
    assert controller.run_once()["phase"] == "Pending"
    assert boundary_clock["checks"] == before + checks
    assert {name for _, name in gateway.sandboxes} == created


@pytest.mark.parametrize("resolution", ["resolved", "disabled", "unknown"])
def test_stop_uses_retained_plan_during_bom_or_boundary_outage(mounted, resolution):
    controller, api, gateway = mounted
    controller.run_once()
    controller.run_once()
    sandbox = gateway.sandboxes[("default", "toolbox")]
    sandbox["status"]["phase"] = "SANDBOX_PHASE_READY"
    binding = api.objects[api.base + "/configmaps/saw-owner-subject"]
    binding["metadata"]["annotations"]["saw.redhat.com/owner-resolution"] = resolution
    desired = api.objects[api.base + "/configmaps/saw-workspace-desired"]
    desired["data"]["workspace.json"] = json.dumps({"schemaVersion": 1, "profile": "developer", "desiredState": "Stopped"})
    desired["metadata"]["resourceVersion"] = "next"
    del api.objects[api.base + "/configmaps/saw-bom-profiles"]
    del api.objects[api.base + "/persistentvolumeclaims/workspace-toolbox"]
    api.objects[api.base]["metadata"]["labels"]["saw.redhat.com/workspace-confidential"] = "true"
    controller.verify_boundary = lambda _: pytest.fail("stop must not depend on Running checks")

    assert controller.run_once()["phase"] == "Pending"
    assert sandbox["status"]["phase"] == "SANDBOX_PHASE_STOPPING"
    sandbox["status"]["phase"] = "SANDBOX_PHASE_STOPPED"
    assert controller.run_once() == {"phase": "Stopped", "desiredRevision": controller.state.load()["plan"]["revision"],
                                     "stopAcknowledgement": {"namespaceUID": UID, "ownerIssuer": ISSUER,
                                                              "ownerSubject": SUBJECT, "desiredUID": "desired",
                                                              "desiredResourceVersion": "next"}}


@pytest.mark.parametrize("resolution", ["disabled", "unknown"])
def test_inactive_owner_cannot_start_or_stop_after_identity_replacement(mounted, resolution):
    controller, api, gateway = mounted
    controller.run_once()
    calls_before = len(gateway.calls)
    binding = api.objects[api.base + "/configmaps/saw-owner-subject"]
    binding["metadata"]["annotations"]["saw.redhat.com/owner-resolution"] = resolution
    assert controller.run_once() == {"phase": "Pending", "reason": "OwnerPending"}
    assert len(gateway.calls) == calls_before

    binding["data"]["subject"] = "another-account"
    desired = api.objects[api.base + "/configmaps/saw-workspace-desired"]
    desired["data"]["workspace.json"] = json.dumps({"schemaVersion": 1, "profile": "developer", "desiredState": "Stopped"})
    assert controller.run_once() == {"phase": "Pending", "reason": "IdentityConflict"}
    assert len(gateway.calls) == calls_before


@pytest.mark.parametrize("resolution", ["disabled", "unknown", "subject-mismatch", "lookup-error"])
def test_unavailable_owner_cannot_stop_without_a_verified_binding(mounted, resolution):
    controller, api, gateway = mounted
    binding = api.objects[api.base + "/configmaps/saw-owner-subject"]
    binding["metadata"]["annotations"]["saw.redhat.com/owner-resolution"] = resolution
    if resolution in {"disabled", "unknown"}:
        del binding["data"]
    desired = api.objects[api.base + "/configmaps/saw-workspace-desired"]
    desired["data"]["workspace.json"] = json.dumps({"schemaVersion": 1, "profile": "developer", "desiredState": "Stopped"})
    assert controller.run_once() == {"phase": "Pending", "reason": "OwnerPending"}
    assert not gateway.calls


def test_restart_stops_then_starts_the_same_sandbox_once(mounted):
    controller, api, gateway = mounted
    controller.run_once()
    controller.run_once()
    sandbox = gateway.sandboxes[("default", "toolbox")]
    sandbox["status"]["phase"] = "SANDBOX_PHASE_READY"
    assert controller.run_once()["phase"] == "GenericReady"
    desired = api.objects[api.base + "/configmaps/saw-workspace-desired"]
    request = json.loads(desired["data"]["workspace.json"])
    desired["data"]["workspace.json"] = json.dumps({**request, "restartGeneration": 1})
    desired["metadata"]["resourceVersion"] = "restart"

    assert controller.run_once()["phase"] == "Pending"
    assert sandbox["status"]["phase"] == "SANDBOX_PHASE_STOPPING"
    sandbox["status"]["phase"] = "SANDBOX_PHASE_STOPPED"
    assert controller.run_once()["phase"] == "Pending"
    assert controller.run_once()["phase"] == "Pending"
    sandbox["status"]["phase"] = "SANDBOX_PHASE_READY"
    assert controller.run_once()["restartGeneration"] == 1
    assert controller.run_once()["phase"] == "GenericReady"
    assert [method for method, _ in gateway.calls if method in {"CreateSandbox", "StopSandbox", "StartSandbox"}] == [
        "CreateSandbox", "StopSandbox", "StartSandbox",
    ]


@pytest.mark.parametrize("resolution", ["resolved", "disabled", "unknown"])
def test_unstarted_runtime_acknowledges_only_current_stop_intent(mounted, resolution):
    controller, api, gateway = mounted
    binding = api.objects[api.base + "/configmaps/saw-owner-subject"]
    binding["metadata"]["annotations"]["saw.redhat.com/owner-resolution"] = resolution
    desired = api.objects[api.base + "/configmaps/saw-workspace-desired"]
    desired["data"]["workspace.json"] = json.dumps({"schemaVersion": 1, "profile": "developer", "desiredState": "Stopped"})
    assert controller.run_once() == {"phase": "Stopped", "stopAcknowledgement": {
        "namespaceUID": UID, "ownerIssuer": ISSUER, "ownerSubject": SUBJECT,
        "desiredUID": "desired", "desiredResourceVersion": "one",
    }}
    assert not gateway.calls


def test_relay_subject_is_verified_and_fenced_per_slot(mounted):
    controller, api, gateway = mounted
    controller.config["relaySlots"] = ["default/toolbox"]
    relay = "1d3089a8-0465-4e65-bd64-0bf4b47b2192"
    name = relay_configmap(NAMESPACE, "default/toolbox")
    path = api.base + "/configmaps/" + name
    api.objects[path] = resource(name, "relay", data={"subject": relay})
    assert controller.run_once()["reason"] == "RelayRejected"
    api.objects[path]["immutable"] = True
    api.objects[path]["metadata"]["labels"][OWNER] = "saw-other"
    assert controller.run_once()["reason"] == "RelayRejected"
    api.objects[path]["metadata"]["labels"][OWNER] = NAMESPACE
    api.objects[path]["data"]["subject"] = SUBJECT
    assert controller.run_once()["reason"] == "RelayRejected"
    assert gateway.members == {}
    api.objects[path]["data"]["subject"] = relay
    controller.run_once()
    controller.run_once()
    gateway.sandboxes[("default", "toolbox")]["status"]["phase"] = "SANDBOX_PHASE_READY"
    assert controller.run_once()["phase"] == controller.run_once()["phase"] == "GenericReady"
    assert gateway.members["default"] == [{"principal_subject": SUBJECT, "role": "WORKSPACE_ROLE_ADMIN"},
                                          {"principal_subject": relay, "role": "WORKSPACE_ROLE_USER"}]

    gateway.members["default"].append({"principal_subject": "unrelated", "role": "WORKSPACE_ROLE_USER"})
    assert controller.run_once()["reason"] == "IdentityConflict"
    gateway.members["default"].pop()
    api.objects[api.base + "/configmaps/" + name]["metadata"]["uid"] = "replacement"
    assert controller.run_once()["reason"] == "IdentityConflict"


def test_mount_reads_each_projected_generation_coherently(tmp_path):
    paths = []

    class Gateway:
        def __init__(self, endpoint, *params):
            paths.append([Path(p).parent.name for p in params])

        def close(self):
            paths.append("closed")

    for directory in ("..generation1", "..generation2"):
        (tmp_path / directory).mkdir()
    symlink = tmp_path / "..data"
    symlink.symlink_to("..generation1")
    mounted = MountedGateway("https://gateway.test:8080", tmp_path, Gateway)
    with mounted.open():
        symlink.unlink()
        symlink.symlink_to("..generation2")
    with mounted.open():
        pass
    assert paths == [["..generation1"] * 3, "closed", ["..generation2"] * 3, "closed"]


def test_operator_certificate_renewal_preserves_running_workspace(mounted, tmp_path):
    controller, api, gateway = mounted
    original_mount = controller.connection.directory
    renewed_mount = tmp_path / "renewed-identity"
    renewed_generation = renewed_mount / "..2026_02"
    renewed_generation.mkdir(parents=True)
    (renewed_mount / "..data").symlink_to(renewed_generation.name)

    for generation, leaf in (((original_mount / "..data").resolve(), "old"), (renewed_generation, "new")):
        (generation / "ca.crt").write_text("stock-ca")
        (generation / "tls.crt").write_text(f"{leaf}-certificate")
        (generation / "tls.key").write_text(f"{leaf}-key")

    credentials = []

    def connect(_endpoint, ca, certificate, key):
        credentials.append((ca.read_text(), certificate.read_text(), key.read_text()))
        return gateway

    controller.connection.factory = connect
    controller.run_once()
    controller.run_once()
    sandbox = gateway.sandboxes[("default", "toolbox")]
    sandbox["status"]["phase"] = "SANDBOX_PHASE_READY"
    ready = controller.run_once()
    assert ready["phase"] == "GenericReady"
    assert credentials[-1] == ("stock-ca", "old-certificate", "old-key")
    workspace_state = controller.state.load()
    sandbox_ledger = (controller.core_state / "state.json").read_bytes()
    calls = len(gateway.calls)

    # The replacement Pod gets a fresh identity mount and the existing state PVC.
    restarted = MountedController(controller.config, api, tmp_path / "state", renewed_mount,
                                  gateway_factory=connect, verify_boundary=lambda _: None)
    assert restarted.run_once() == ready
    assert credentials[-1] == ("stock-ca", "new-certificate", "new-key")
    assert restarted.state.load() == workspace_state
    assert (restarted.core_state / "state.json").read_bytes() == sandbox_ledger
    assert gateway.sandboxes[("default", "toolbox")] is sandbox
    assert all(method.startswith(("Get", "List")) for method, _ in gateway.calls[calls:])
