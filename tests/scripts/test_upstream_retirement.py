from copy import deepcopy
from base64 import b64encode
from hashlib import sha256
import json
from pathlib import Path
from runpy import run_path

from pytest import fixture, mark, raises

worker = run_path(str(Path(__file__).resolve().parents[2] / "charts/saw-users/files/upstream-retirement.py"))


def test_git_removal_uses_authoritative_active_selection_and_retention():
    wants = worker["retirement_request"]
    claim = {"intake": "git", "owner": "alice"}
    assert wants(claim, {"alice": False}, None) is None
    assert wants(claim, {}, None) == ("git", "")
    assert wants(claim, None, None) is None


def test_portal_request_is_fenced_to_registry_uid_and_sticky_run():
    wants = worker["retirement_request"]
    claim = {"intake": "portal", "owner": "alice", "registryUID": "old"}
    registry = {"metadata": {
        "uid": "new", "labels": {"saw.redhat.com/deleting": "true", "openshell.pattern/owner": "alice"},
        "annotations": {"saw.redhat.com/deletion": "delete-run"},
    }, "data": {"user.json": json.dumps({"name": "alice", "backend": "upstream"})}}
    assert wants(claim, {}, registry) is None
    registry["metadata"]["uid"] = "old"
    assert wants(claim, {}, registry) == ("delete-run", "old")


def test_ordered_retirement_waits_for_each_gate_and_never_advances_on_stale_uid():
    step = worker["advance"]
    calls = []

    def stage(name, ready=True):
        def operation():
            calls.append(name)
            return ready
        return operation

    stages = {name: stage(name) for name in ("Draining", "RelayCleanup", "Applications", "Namespace")}
    assert step("Draining", stages) == "Applications"
    assert step("RelayCleanup", {**stages, "RelayCleanup": stage("wait", False)}) == "RelayCleanup"
    assert step("RelayCleanup", stages) == "Namespace"
    assert step("Applications", stages) == "RelayCleanup"
    assert step("Namespace", stages) == "Complete"
    assert step("Retained", stages) == "Retained"
    assert calls == ["Draining", "wait", "RelayCleanup", "Applications", "Namespace"]


@fixture
def git_workspace():
    objects = {}
    writes = []

    def apply_patch(obj, patch):
        for key, value in patch.items():
            if isinstance(value, dict):
                apply_patch(obj.setdefault(key, {}), value)
            else:
                obj[key] = value

    def api(method, path, body=None):
        if method == "GET":
            return deepcopy(objects.get(path))
        writes.append((method, path, deepcopy(body)))
        obj = objects[path]
        if method == "DELETE":
            assert body["propagationPolicy"] == "Foreground"
            assert body["preconditions"] == {
                "uid": obj["metadata"]["uid"], "resourceVersion": obj["metadata"]["resourceVersion"],
            }
            del objects[path]
        else:
            assert body["metadata"]["resourceVersion"] == obj["metadata"]["resourceVersion"]
            assert body["metadata"]["uid"] == obj["metadata"]["uid"]
            if path.endswith("/scale"):
                objects[path.removesuffix("/scale")]["spec"]["replicas"] = 0
                objects[path.removesuffix("/scale")]["status"]["replicas"] = 0
            apply_patch(obj, body)
            obj["metadata"]["resourceVersion"] += "-changed"

    workspace = worker["Workspace"](api, {
        "argoNamespace": "argocd", "portalNamespace": "saw-portal",
        "keycloakNamespace": "keycloak", "issuer": "https://issuer.example.test/realms/openshell",
        "owners": {"alice": {"intake": "git", "relaySlots": []}},
    }, "alice")
    identity = {"openshell.pattern/owner": "alice", "saw.redhat.com/workspace-backend": "upstream",
                "saw.redhat.com/workspace-intake": "git"}
    annotations = {"saw.redhat.com/workspace-claim": "saw-claim-alice"}

    def object_(uid, **fields):
        return {"metadata": {"uid": uid, "resourceVersion": "1", "labels": identity, "annotations": annotations}, **fields}

    objects[workspace.argo_cm + "/saw-claim-alice"] = object_("claim", immutable=True,
        data={"owner": "alice", "intake": "git", "backend": "upstream"})
    objects[workspace.argo_cm + "/saw-claim-alice"]["metadata"]["annotations"] = {
        "saw.redhat.com/prune-on-remove": "true",
    }
    objects[workspace.status_path] = object_("status")
    objects[workspace.ns_path] = object_("workspace")
    for name in workspace.apps:
        app = object_(name, spec={"destination": {"namespace": "saw-alice"},
                                 "syncPolicy": {"automated": {"prune": True}}})
        app["metadata"]["finalizers"] = ["resources-finalizer.argocd.argoproj.io"]
        objects[workspace.argo_apps + "/" + name] = app
    for path in workspace.workloads([]):
        name = path.rsplit("/", 1)[1]
        obj = object_(name, spec={"replicas": 1, "template": {"spec": {"serviceAccountName": name}}},
                      status={"replicas": 1})
        objects[path] = obj
        objects[path + "/scale"] = deepcopy(obj)
    desired = object_("desired", data={"workspace.json": json.dumps({"schemaVersion": 1, "desiredState": "Running", "profile": "demo"})})
    desired["metadata"]["labels"] = {**identity, "saw.redhat.com/runtime-owner": "saw-alice"}
    objects[workspace.ns_path + "/configmaps/saw-workspace-desired"] = desired
    binding = object_("binding", data={"subject": "alice-sub", "issuer": "https://issuer.example.test/realms/openshell",
                                         "namespaceUID": "workspace"})
    binding["metadata"]["annotations"] = {"saw.redhat.com/owner-resolution": "resolved"}
    objects[workspace.ns_path + "/configmaps/saw-owner-subject"] = binding
    status = object_("runtime-status", data={"status.json": json.dumps({"phase": "Stopped"})})
    status["metadata"]["labels"] = {"saw.redhat.com/runtime-owner": "saw-alice"}
    objects[workspace.ns_path + "/configmaps/saw-runtime-status"] = status
    objects["/apis/agents.x-k8s.io/v1beta1/namespaces/saw-alice/sandboxes"] = {"items": []}
    objects["/apis/agents.x-k8s.io/v1beta1"] = {"resources": [{"name": "sandboxes"}]}
    objects[workspace.ns_path + "/pods?labelSelector=openshell.ai%2Fboundary-role+in+%28workload%2Csupervisor%29"] = {"items": []}
    return workspace, objects, writes


@mark.parametrize("resolution", ["resolved", "disabled", "unknown"])
def test_worker_waits_for_drain_then_deletes_exact_objects_foreground(git_workspace, resolution):
    workspace, objects, writes = git_workspace

    workspace.run({"alice": True})
    assert objects[workspace.status_path]["data"]["phase"] == "Active"
    workspace.run({})
    assert objects[workspace.status_path]["data"]["phase"] == "Draining"

    # A reused name is refused even after the deletion request has been recorded.
    objects[workspace.ns_path]["metadata"]["uid"] = "replacement"
    before = len(writes)
    with raises(worker["Conflict"], match="captured upstream workspace"):
        workspace.run({})
    assert len(writes) == before
    objects[workspace.ns_path]["metadata"]["uid"] = "workspace"
    for _ in range(10):
        workspace.run({})
    gate = "saw.redhat.com/workspace-retiring"
    assert objects[workspace.ns_path]["metadata"]["labels"][gate] == "true"
    gate_write = next(i for i, (_, path, _) in enumerate(writes) if path == workspace.ns_path)
    stopped_write = next(i for i, (_, path, _) in enumerate(writes) if path.endswith("/saw-workspace-desired"))
    assert gate_write < stopped_write
    desired = objects[workspace.ns_path + "/configmaps/saw-workspace-desired"]
    assert json.loads(desired["data"]["workspace.json"])["desiredState"] == "Stopped"
    assert not any(path.endswith("/scale") for _, path, _ in writes)
    status = objects[workspace.ns_path + "/configmaps/saw-runtime-status"]
    acknowledgement = {
        "namespaceUID": "workspace", "ownerSubject": "alice-sub",
        "ownerIssuer": "https://issuer.example.test/realms/openshell", "desiredUID": "desired",
        "desiredResourceVersion": desired["metadata"]["resourceVersion"],
    }
    binding = objects[workspace.ns_path + "/configmaps/saw-owner-subject"]
    binding["metadata"]["annotations"]["saw.redhat.com/owner-resolution"] = resolution
    status["data"]["status.json"] = json.dumps({"phase": "Stopped", "stopAcknowledgement": {
        **acknowledgement, "ownerSubject": "wrong-subject",
    }})
    workspace.run({})
    assert not any(path.endswith("/scale") for _, path, _ in writes)
    status["data"]["status.json"] = json.dumps({"phase": "Stopped", "stopAcknowledgement": acknowledgement})
    binding["metadata"]["annotations"]["saw.redhat.com/owner-resolution"] = "subject-mismatch"
    workspace.run({})
    assert not any(path.endswith("/scale") for _, path, _ in writes)
    binding["metadata"]["annotations"]["saw.redhat.com/owner-resolution"] = resolution
    binding["data"]["subject"] = None
    workspace.run({})
    assert not any(path.endswith("/scale") for _, path, _ in writes)
    binding["data"]["subject"] = acknowledgement["ownerSubject"]
    pods = next(objects[path] for path in objects if "/pods?" in path)
    pods["items"] = [{"metadata": {"name": "still-running"}}]
    workspace.run({})
    assert not any(path.endswith("/scale") for _, path, _ in writes)
    pods["items"] = []
    sandboxes = objects["/apis/agents.x-k8s.io/v1beta1/namespaces/saw-alice/sandboxes"]
    sandbox = {"spec": {"operatingMode": "Running", "podTemplate": {
        "spec": {"serviceAccountName": "saw-alice-gateway-sandbox"},
        "metadata": {"labels": {"openshell.ai/boundary-role": "workload"}},
    }}}
    sandboxes["items"] = [sandbox]
    workspace.run({})
    assert not any(path.endswith("/scale") for _, path, _ in writes)
    sandbox["spec"]["operatingMode"] = "Suspended"
    for _ in range(30):
        workspace.run({})
    outcome = objects[workspace.status_path]["data"]
    assert outcome["phase"] == "Complete"
    assert outcome["vaultDisposition"] == "Retained"
    drains = [path for method, path, _ in writes if method == "PATCH" and path.endswith("/scale")]
    assert drains[0].endswith("deployments/saw-alice-gateway-reconciler/scale")
    assert drains[-1].endswith("statefulsets/saw-alice-gateway/scale")
    removals = [path for method, path, _ in writes if method == "DELETE"]
    assert len(removals) == 4 and removals[-1] == workspace.ns_path
    assert all(path.startswith(workspace.argo_apps) for path in removals[:-1])


def test_worker_aborts_with_only_claim_and_namespace(git_workspace):
    workspace, objects, writes = git_workspace
    for path in list(objects):
        if path.startswith(workspace.argo_apps) or path.startswith("/apis/apps/"):
            del objects[path]
    for _ in range(12):
        workspace.run({})
    assert objects[workspace.status_path]["data"]["phase"] == "Complete"
    assert [path for method, path, _ in writes if method == "DELETE"] == [workspace.ns_path]


def test_worker_preserves_first_seen_workload_uid(git_workspace):
    workspace, objects, writes = git_workspace
    gateway = workspace.workloads([])[-1]
    del objects[workspace.workloads([])[0]]
    workspace.run({"alice": True})
    objects[gateway]["metadata"]["uid"] = "replacement"
    with raises(worker["Conflict"], match="workload"):
        workspace.run({})
    assert not any(path.endswith("/scale") for _, path, _ in writes)


def test_partial_abort_terminates_the_apps_active_sync_before_draining(git_workspace):
    workspace, objects, writes = git_workspace
    path = workspace.argo_apps + "/" + workspace.namespace
    app = objects[path]
    app["operation"] = {"sync": {"revision": "1"}}
    app["status"] = {"operationState": {"phase": "Running"}}
    for _ in range(12):
        workspace.run({})
    assert app["status"]["operationState"]["phase"] == "Terminating"
    assert not any(written.endswith("/scale") for _, written, _ in writes)


def test_first_removal_preserves_prune_false_without_runtime_writes(git_workspace):
    workspace, objects, writes = git_workspace
    claim = objects[workspace.argo_cm + "/saw-claim-alice"]
    claim["metadata"]["annotations"]["saw.redhat.com/prune-on-remove"] = "false"
    for _ in range(3):
        workspace.run({})
    assert objects[workspace.status_path]["data"]["phase"] == "Retained"
    assert [path for _, path, _ in writes] == [workspace.status_path]


@mark.parametrize(("previous", "current"), [(True, "false"), (False, "true"), (True, None)])
def test_removal_blocks_when_cached_prune_and_claim_cannot_be_verified(git_workspace, previous, current):
    workspace, objects, writes = git_workspace
    claim_annotations = objects[workspace.argo_cm + "/saw-claim-alice"]["metadata"]["annotations"]
    claim_annotations[worker["PRUNE"]] = str(previous).lower()
    workspace.run({"alice": previous})
    assert objects[workspace.status_path]["data"]["prune"] == str(previous).lower()

    if current is None:
        del claim_annotations[worker["PRUNE"]]
    else:
        claim_annotations[worker["PRUNE"]] = current
    writes.clear()
    for _ in range(3):
        with raises(worker["Conflict"], match="prune-on-remove"):
            workspace.run({})
    assert objects[workspace.status_path]["data"]["phase"] == "Active"
    assert writes == []


def test_claim_is_rechecked_before_each_destructive_step(git_workspace):
    workspace, objects, writes = git_workspace
    workspace.run({"alice": True})
    workspace.run({})
    data = objects[workspace.status_path]["data"]
    assert data["phase"] == "Draining"
    data["phase"] = "Applications"
    objects[workspace.argo_cm + "/saw-claim-alice"]["metadata"]["annotations"][worker["PRUNE"]] = "false"

    writes.clear()
    with raises(worker["Conflict"], match="prune-on-remove"):
        workspace.run({})
    assert writes == []


def test_destructive_step_is_fenced_against_a_concurrent_claim_change(git_workspace):
    workspace, objects, writes = git_workspace
    workspace.run({"alice": True})
    workspace.run({})
    objects[workspace.status_path]["data"]["phase"] = "Applications"
    claim = objects[workspace.argo_cm + "/saw-claim-alice"]["metadata"]
    api = workspace.api

    def change_claim(method, path, body=None):
        if method == "GET" and path.startswith(workspace.argo_apps + "/"):
            claim["annotations"][worker["PRUNE"]] = "false"
            claim["resourceVersion"] = "updated"
        return api(method, path, body)

    workspace.api = change_claim
    writes.clear()
    with raises(worker["Conflict"], match="claim changed"):
        workspace.run({})
    assert writes == []


def test_drain_verifies_pods_on_later_inventory_pages(git_workspace):
    workspace, objects, _ = git_workspace
    pods = next(path for path in objects if "/pods?" in path)
    objects[pods]["metadata"] = {"continue": "next-page"}
    objects[pods + "&continue=next-page"] = {"items": [{"metadata": {"name": "remaining"}}]}
    assert workspace.runtime_inventory() is False


def test_drain_verifies_alpha_sandboxes_when_served(git_workspace):
    workspace, objects, _ = git_workspace
    beta = "/apis/agents.x-k8s.io/v1beta1"
    alpha = "/apis/agents.x-k8s.io/v1alpha1"
    objects[alpha] = {"resources": [{"name": "sandboxes"}, {"name": "sandboxes/scale"}]}
    sandbox = {"spec": {"replicas": 1, "podTemplate": {
        "spec": {"serviceAccountName": "saw-alice-gateway-sandbox"},
        "metadata": {"labels": {"openshell.ai/boundary-role": "workload"}},
    }}}
    objects[alpha + "/namespaces/saw-alice/sandboxes"] = {"items": [sandbox]}
    objects[beta + "/namespaces/saw-alice/sandboxes"] = {"items": [{"spec": {
        "operatingMode": "Suspended", "podTemplate": sandbox["spec"]["podTemplate"],
    }}]}
    assert workspace.runtime_inventory() is True
    del objects[beta]
    assert workspace.runtime_inventory() is False
    sandbox["spec"]["replicas"] = 0
    assert workspace.runtime_inventory() is True
    del objects[alpha]
    with raises(worker["Conflict"], match="no served Sandbox API"):
        workspace.runtime_inventory()


def test_failed_desired_read_holds_git_and_still_runs_portal_owners(monkeypatch, tmp_path, capsys):
    globals_ = worker["main"].__globals__
    settings = tmp_path / "settings.json"
    settings.write_text(json.dumps({"argoNamespace": "argocd", "owners": {
        "git-user": {"intake": "git"}, "broken": {"intake": "portal"}, "healthy": {"intake": "portal"},
    }}))
    (tmp_path / "token").write_text("test-token")
    monkeypatch.setitem(globals_, "API", tmp_path)
    monkeypatch.setitem(globals_, "Path", lambda _: settings)
    results = []

    class Workspace:
        def __init__(self, api, config, owner):
            self.owner = owner

        def run(self, desired):
            if self.owner == "broken":
                raise worker["Conflict"]("temporary")
            results.append((self.owner, desired))

        def note_blocked(self, reason):
            raise TypeError("malformed per-owner object")

    monkeypatch.setitem(globals_, "Workspace", Workspace)
    for response in (OSError("private endpoint detail"), {"data": {"owners.json": "private invalid data"}},
                     {"data": {"owners.json": "null"}}, {"data": {"owners.json": "{}"}}):
        def request(*args):
            if isinstance(response, Exception):
                raise response
            return response
        monkeypatch.setitem(globals_, "request", request)
        worker["main"]()
    assert results == [("healthy", None), ("healthy", None), ("healthy", None),
                       ("git-user", {}), ("healthy", {})]
    log = capsys.readouterr().out
    assert log.count("Git retirement will retry on the next run") == 3
    assert "private" not in log


def test_relay_deletion_uses_a_verified_receipt_and_retries(monkeypatch):
    retire_relay = worker["retire_relay"]
    issuer = "https://issuer.example.test/realms/openshell"
    namespace_uid, slot = "workspace-uid", "default/notebook"
    suffix = sha256(f"saw-alice/{slot}".encode()).hexdigest()[:16]
    client_id = f"saw-relay-{suffix}"
    receipt = {"metadata": {"labels": {"saw.redhat.com/runtime-owner": "saw-alice"}}, "data": {
        key: b64encode(value.encode()).decode() for key, value in {
            "attempt": client_id, "issuer": issuer, "namespace-uid": namespace_uid,
            "registration-token": "synthetic-token",
        }.items()
    }}
    requests = []

    def secret(method, path):
        assert method == "GET" and path == f"/api/v1/namespaces/keycloak/secrets/ui-{suffix}-registration-state"
        return receipt

    def keycloak(base, method, path, token, *, cafile):
        assert (base, path, token) == (issuer, f"/clients-registrations/default/{client_id}", "synthetic-token")
        requests.append(method)
        if method == "GET":
            return {"clientId": client_id, "attributes": {"saw.scope": f"{namespace_uid}/{slot}"}}
        if requests.count("DELETE") == 1:
            raise OSError("temporarily unavailable")

    monkeypatch.setitem(retire_relay.__globals__, "request", keycloak)
    with raises(worker["Conflict"], match="foreign"):
        retire_relay(secret, "keycloak", issuer, "alice", "another-workspace", slot, None)
    assert requests == []
    with raises(OSError):
        retire_relay(secret, "keycloak", issuer, "alice", namespace_uid, slot, None)
    assert retire_relay(secret, "keycloak", issuer, "alice", namespace_uid, slot, None) == "Removed"
    assert requests == ["GET", "DELETE", "GET", "DELETE"]
