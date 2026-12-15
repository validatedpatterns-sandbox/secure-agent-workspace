import hashlib
import json
import re
import runpy
from ast import literal_eval
from copy import deepcopy
from types import SimpleNamespace

import pytest
import yaml

from test_openshell_rhdh_chart import one, render
from test_saw_upstream_workspaces import ROOT, by_kind, docs_from, render_file, upstream_config


@pytest.mark.parametrize("mode", ["container", "kata"])
def test_named_forms_work_without_a_legacy_site(tmp_path, mode):
    config = upstream_config(intake="portal", mode=mode)
    config["portal"] = {"admins": ["admin"]}
    config["rhdh"] = {"rbac": {"enabled": False}}
    config["keycloak"] = {"host": "sso.apps.pilot.test"}
    values = tmp_path / "values.yaml"
    values.write_text(yaml.safe_dump(config))
    docs = render("-f", str(values))

    task = one(docs, "Task", "saw-workspace")["spec"]
    run = next(step for step in task["steps"] if step["name"] == "run")
    env = {item["name"]: item.get("value") for item in run["env"]}
    assert mode in json.loads(env["SAW_DEPLOYMENT_MODES"])
    assert env["KEYCLOAK_SECRET_FILE"] == "/etc/saw-owner-directory/client_secret"
    assert {"name": "owner-directory", "mountPath": "/etc/saw-owner-directory", "readOnly": True} in run["volumeMounts"]
    assert one(docs, "ExternalSecret", "saw-generator-keycloak")
    pipeline = one(docs, "Pipeline", "saw-workspace-delete")["spec"]
    assert [stage["timeout"] for stage in pipeline["tasks"]] == ["5m0s", "42m0s", "5m0s"]
    removal = pipeline["tasks"][1]
    assert next(param["value"] for param in removal["params"] if param["name"] == "timeout") == "2400"

    files = ("portal.py", "named_workspace.py", "workspace.py", "preflight.py", "profile-catalog.json")
    scripts = one(docs, "ConfigMap", "saw-portal-scripts")["data"]
    contents = [(ROOT / "charts/openshell-rhdh/files" / name).read_bytes() for name in files]
    assert scripts["named_workspace.py"].rstrip() == contents[1].decode().rstrip()
    hashes = "".join(hashlib.sha256(content).hexdigest() for content in contents)
    checksum = hashlib.sha256(hashes.encode()).hexdigest()[:16]
    for name in ("saw-workspaces-generator", "saw-named-workspaces"):
        deployment = one(docs, "Deployment", name)
        assert deployment["spec"]["template"]["metadata"]["annotations"]["checksum/scripts"] == checksum
    rendered = one(docs, "ConfigMap", "saw-rhdh-templates")["data"]
    for name in ("create-workspace", "create-workspace-for-user", "delete-workspace",
                 "delete-workspace-for-user", "set-workspace-state"):
        form = yaml.safe_load(rendered[f"{name}.yaml"])["spec"]
        current, *later = form["steps"]
        request = next(step for step in later if step["id"] == "request")
        data = request["input"]["body"]["stringData"]
        if name == "set-workspace-state":
            assert current["id"] == "current" and current["input"]["path"] == "/proxy/saw-status/workspace"
            assert all(step["id"] != "workspace-version" for step in later)
            assert data["workspaceVersion"] == "${{ steps['current'].output.body.workspaceVersion }}"
            assert data["registration"] == "${{ steps.current.output.body.registration }}"
            assert data["expectedGeneration"] == "g-${{ steps.current.output.body.generation }}"
            assert form["parameters"][0]["properties"]["operation"]["enum"] == ["stop", "start"]
        else:
            assert current["id"] == "workspace-version"
            selector = "&workspace=" if name.startswith("delete") else "&user=" if name.endswith("for-user") else ""
            assert current["input"]["path"].startswith("/proxy/saw-status/workspace?reference=1" + selector)
            assert ("&retirement=1" in current["input"]["path"]) is (name == "delete-workspace-for-user")
            assert data["workspaceVersion"] == "${{ steps['workspace-version'].output.body.workspaceVersion }}"
        if name.startswith("create"):
            assert mode in form["parameters"][-1]["properties"]["deploymentMode"]["enum"]
        if name.startswith("delete"):
            run_spec = next(step for step in later if step["id"] == "run")["input"]["body"]["spec"]
            assert run_spec["timeouts"]["pipeline"] == "1h30m"
            poll = next(step for step in later if step["id"] == "task-argo-cd-removes")
            assert poll["input"]["path"].endswith("?task=argo-cd-removes&wait=20")
            assert len(poll["each"]) == 42 * 3


@pytest.mark.parametrize("mode", ["container", "kata"])
def test_named_portal_publishes_models_and_rejects_stale_or_incompatible_mutations(tmp_path, monkeypatch, mode):
    config = upstream_config(intake="portal", mode=mode)
    docs = docs_from(render_file(tmp_path, [], config))
    config["keycloak"] = {"host": "sso.apps.pilot.test"}
    values = tmp_path / "portal-values.yaml"
    values.write_text(yaml.safe_dump(config))
    policy = one(render("-f", str(values)), "ValidatingAdmissionPolicy", "saw-named-workspace-provisioner")
    desired_rule = next(rule["expression"] for rule in policy["spec"]["validations"]
                        if "workspace.json" in rule["expression"])
    contract = next(doc for doc in by_kind(docs, "ConfigMap") if doc["metadata"]["name"] == "saw-contract-pilot")
    argo = contract["metadata"]["namespace"]
    portal_ns = "saw-portal"
    issuer = config["upstreamWorkspaces"]["site"]["oidc"]["issuer"]
    approval = {"intake": "portal", "mode": mode, "profile": "data-science", "issuer": issuer}
    monkeypatch.setenv("ARGO_NAMESPACE", argo)
    monkeypatch.setenv("PIPELINE_RUN", "saw-create-pilot")
    monkeypatch.setenv("SAW_DEPLOYMENT_MODES", json.dumps(["vm", mode]))
    portal = runpy.run_path(ROOT / "charts/openshell-rhdh/files/portal.py")
    subject = "12345678-abcd-abcd-abcd-0123456789ab"
    marker_path = f"/api/v1/namespaces/{portal_ns}/configmaps/saw-ws-pilot"
    desired_path = "/api/v1/namespaces/saw-pilot/configmaps/saw-workspace-desired"
    runtime_path = "/api/v1/namespaces/saw-pilot/configmaps/saw-runtime-status"
    claim_path = f"/api/v1/namespaces/{argo}/configmaps/saw-claim-pilot"
    resources = json.loads(contract["data"]["resources.json"])
    assert all(resource["metadata"]["name"] != "saw-claim-pilot" for resource in resources)
    if mode == "kata":
        # An existing contract can still carry the static claim during an upgrade.
        resources.insert(0, {"kind": "ConfigMap", "metadata": {"name": "saw-claim-pilot", "namespace": argo}})
        contract["data"]["resources.json"] = json.dumps(resources)
    objects = {f"/api/v1/namespaces/{argo}/configmaps/saw-contract-pilot": contract}
    writes, vault, claim_reads = [], [], []

    def call(method, path, body=None, **_):
        if method == "GET":
            if path == claim_path:
                claim_reads.append(path)
            return deepcopy(objects.get(path))
        meta = body["metadata"]
        version = str(len(writes) + 1)
        if method == "POST":
            path += "/" + meta["name"]
            assert path not in objects
            meta["uid"] = f"uid-{version}"
        else:
            assert method == "PUT"
            assert meta["resourceVersion"] == objects[path]["metadata"]["resourceVersion"]
            meta["uid"] = objects[path]["metadata"]["uid"]
        meta["resourceVersion"] = version
        objects[path] = deepcopy(body)
        writes.append(path)
        return deepcopy(body)

    k8s = SimpleNamespace(call=call)
    reconcile = portal["reconcile_named"]
    globals_ = portal["handle_named"].__globals__
    monkeypatch.setitem(globals_, "current_named_subject", lambda *_: subject)
    monkeypatch.setitem(globals_, "vault_client", lambda: SimpleNamespace(write_named=lambda *args: vault.append(args)))
    def wait(check, *_):
        observed = deepcopy(objects.get(desired_path))
        if claim_path not in objects:
            before = len(claim_reads)
            assert check() is None
            assert len(claim_reads) == before + 1
        reconcile(k8s, portal_ns, "pilot", approval)
        assert objects.get(desired_path) == observed
        before = len(claim_reads)
        claim = check()
        assert len(claim_reads) == before + 1
        return claim
    monkeypatch.setitem(globals_, "wait_for", wait)

    def submit(action="create", current=marker_path, site=approval, **data):
        marker = deepcopy(objects.get(current))
        return portal["handle_named"](k8s, portal_ns, "pilot", action, data, marker, site,
                                       portal["load_catalog"](ROOT / "charts/openshell-rhdh/files/profile-catalog.json"))

    def version():
        return objects[marker_path]["metadata"]["resourceVersion"]

    payload = {"profile": "data-science", "deploymentMode": mode, "inference.api_key": "key",
               "web-search.api_key": "search", "inference.model": "nvidia/reviewed",
               "inference.cuda_model": "nvidia/reviewed-cuda"}
    with pytest.raises(portal["PortalError"], match="paused intake"):
        submit(site={**approval, "acceptNew": False}, **payload)
    assert not writes and not vault
    submit(**payload)
    claim = objects[claim_path]
    assert "appNames" not in portal["read_entry"](objects[marker_path])
    assert claim["data"]["registryUID"] == objects[marker_path]["metadata"]["uid"]
    assert claim["metadata"]["labels"] == portal["named_labels"]("pilot")
    assert {uid for _, _, uid in vault} == {claim["metadata"]["uid"]}
    reconcile(k8s, portal_ns, "pilot", approval)
    desired = objects[desired_path]["data"]["workspace.json"]
    with_later_cuda = json.loads(desired)
    models = with_later_cuda["modelInputs"]
    assert models == {
        "inference.cuda_model": "nvidia/reviewed-cuda", "inference.model": "nvidia/reviewed",
    }
    # Use the rendered CEL matches() pattern, including the chart's owner/profile binding.
    arguments = desired_rule.split("object.data['workspace.json'].matches(", 1)[1].removesuffix(")))")
    prefix, profiles, suffix = re.split(r"\s+\+\s+", arguments)
    profile = json.loads(profiles.removesuffix("[variables.owner]"))["pilot"]
    pattern = literal_eval(prefix) + profile + literal_eval(suffix)
    # A synthetic key that sorts first exercises the repeated CEL regex group.
    models["a.model"] = models.pop("inference.model")
    for payload_json in (desired, json.dumps(with_later_cuda, sort_keys=True, separators=(",", ":"))):
        assert re.fullmatch(pattern, payload_json)
        assert not re.fullmatch(pattern, payload_json.replace("inference.cuda_model", "inference.cuda/model"))
    namespace = objects["/api/v1/namespaces/saw-pilot"]
    assert namespace["metadata"]["annotations"]["saw.redhat.com/workspace-claim"] == "saw-claim-pilot"
    app_paths = [path for path in objects if "/applications/" in path]
    assert {path.rsplit("/", 1)[1] for path in app_paths} == set(portal["named_apps"]("pilot"))
    assert writes.index("/apis/networking.k8s.io/v1/namespaces/saw-pilot/networkpolicies/saw-intake-deny") < min(
        writes.index(path) for path in app_paths)
    stable = len(writes)
    reconcile(k8s, portal_ns, "pilot", approval)
    assert len(writes) == stable

    def status():
        marker = objects[marker_path]
        return portal["named_status"](k8s, "pilot", marker, portal["read_entry"](marker), argo, lambda _: True)

    def acknowledge(phase):
        meta = objects[desired_path]["metadata"]
        key = "stopAcknowledgement" if phase == "Stopped" else "desiredAcknowledgement"
        objects[runtime_path] = {"data": {"status.json": json.dumps({"phase": phase, key: {
            "namespaceUID": namespace["metadata"]["uid"], "ownerIssuer": issuer, "ownerSubject": subject,
            "desiredUID": meta["uid"], "desiredResourceVersion": meta["resourceVersion"]}})}}

    for path in app_paths:
        objects[path]["status"] = {"health": {"status": "Healthy"}, "sync": {"status": "Synced"}}
    acknowledge("GenericReady")
    assert status()["ready"] and status()["links"]
    objects[app_paths[0]]["status"]["health"]["status"] = "Progressing"
    assert not status()["failed"] and not status()["ready"] and not status()["links"]
    objects[app_paths[0]]["status"]["operationState"] = {"phase": "Failed"}
    assert status()["failed"] and not status()["ready"] and not status()["links"]
    del objects[app_paths[0]]["status"]["operationState"]
    objects[app_paths[0]]["status"]["health"]["status"] = "Healthy"

    initial = version()
    submit(workspaceVersion=initial, runtimeAction="stop")
    with pytest.raises(portal["PortalError"], match="current workspace version"):
        submit(workspaceVersion=initial, runtimeAction="start")
    with pytest.raises(portal["PortalError"], match="current workspace version"):
        submit("delete", workspaceVersion=initial)
    assert status()["phase"] != "ready"
    reconcile(k8s, portal_ns, "pilot", approval)
    acknowledge("Stopped")
    assert status()["message"] == "Stopped"

    marker_entry = portal["read_entry"](objects[marker_path])
    marker_entry["appNames"] = portal["named_apps"]("pilot")
    objects[marker_path]["data"]["user.json"] = json.dumps(marker_entry)
    submit(workspaceVersion=version(), **{**payload, "inference.model": "nvidia/reviewed-next"})
    assert portal["read_entry"](objects[marker_path])["appNames"] == marker_entry["appNames"]
    reconcile(k8s, portal_ns, "pilot", approval)
    new_state = json.loads(objects[desired_path]["data"]["workspace.json"])
    assert new_state["restartGeneration"] == 1
    assert new_state["modelInputs"]["inference.model"] == "nvidia/reviewed-next"
    assert new_state["desiredState"] == "Stopped"
    assert status()["message"] != "Stopped"

    submit(workspaceVersion=version(), runtimeAction="start")
    assert not status()["ready"]
    reconcile(k8s, portal_ns, "pilot", approval)
    assert json.loads(objects[desired_path]["data"]["workspace.json"])["restartGeneration"] == 1
    assert not status()["ready"]
    acknowledge("GenericReady")
    assert status()["ready"]

    before = deepcopy(objects), list(vault)
    with pytest.raises(portal["PortalError"], match="start or stop"):
        submit(workspaceVersion=version(), runtimeAction="restart")
    with pytest.raises(portal["PortalError"], match="migration of its retained attachments"):
        submit(workspaceVersion=version(), site={**approval, "profile": "ci-nvidia"},
               **{**payload, "profile": "ci-nvidia"})
    assert before == (objects, vault)


def test_portal_retirement_keeps_an_owner_fence_after_inventory_removal(tmp_path):
    config = upstream_config(intake="portal")
    before = docs_from(render_file(tmp_path, [], config))
    policy = one(before, "ValidatingAdmissionPolicy", "saw-portal-retirement-pilot")
    binding = one(before, "ValidatingAdmissionPolicyBinding", "saw-portal-retirement-pilot")
    record = one(before, "ConfigMap", "saw-retirement-pilot")
    for obj in (policy, binding, record):
        options = obj["metadata"]["annotations"]["argocd.argoproj.io/sync-options"].split(",")
        assert {"Prune=false", "Delete=false"} <= set(options)
    assert policy["spec"]["failurePolicy"] == "Fail"
    assert policy["spec"]["paramKind"] == {"apiVersion": "v1", "kind": "ConfigMap"}
    assert binding["spec"]["validationActions"] == ["Deny"]
    assert binding["spec"]["paramRef"] == {
        "name": record["metadata"]["name"], "namespace": record["metadata"]["namespace"],
        "parameterNotFoundAction": "Deny",
    }
    rules = policy["spec"]["matchConstraints"]["resourceRules"]
    assert [rule["resources"] for rule in rules] == [["namespaces"], ["applications"]]
    assert all(rule["operations"] == ["CREATE", "UPDATE"] for rule in rules)
    name_scope = next(c["expression"] for c in policy["spec"]["matchConditions"] if c["name"] == "workspace-name")
    assert all(f'"{name}"' in name_scope for name in ("saw-pilot", "saw-pilot-gateway", "saw-pilot-bom"))
    assert "metadata.labels" not in name_scope

    config["upstreamWorkspaces"]["owners"] = {}
    after = docs_from(render_file(tmp_path, [], config))
    assert not {obj["metadata"]["name"] for obj in after} & {binding["metadata"]["name"], record["metadata"]["name"]}
