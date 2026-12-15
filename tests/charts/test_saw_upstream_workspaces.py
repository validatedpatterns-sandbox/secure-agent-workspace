import json
import os
from copy import deepcopy
from pathlib import Path
import runpy
from types import SimpleNamespace

import pytest
import yaml

from test_openshell_rhdh_chart import one, render
from test_saw_users_chart import ROOT, by_kind, docs_from, helm, render_file


def site():
    return {
        "oidc": {"issuer": "https://sso.apps.pilot.test/realms/openshell",
                 "caConfigMapName": "saw-ingress-ca"},
        "governanceNamespace": "openshell-agents",
        "gatewayRoute": True,
        "profiles": {"data-science": {
            "slots": {
                "default/notebook": {
                    "base": "notebook", "ui": True,
                    "image": "ghcr.io/validatedpatterns-sandbox/saw-openclaw@sha256:"
                             "06eb0e7985ecbd655befa8ce35c8b8e7746c9e609c4e28068403cadd7c956686",
                },
                "cuda-dev/cuda-sandbox": {
                    "base": "cuda", "ui": True,
                    "image": "ghcr.io/validatedpatterns-sandbox/nemoclaw-sandbox@sha256:"
                             "28457eec59e71eca310cd72fc4b57c71506c3fce4c30f2636a237dca85725dbd",
                },
            },
        }},
        "relay": {"keycloakNamespace": "saw-keycloak",
                  "keycloakProvisionerSecret": "saw-relay-provisioner",
                  "egress": [{"to": [{"ipBlock": {"cidr": "10.0.0.10/32"}}],
                              "ports": [{"protocol": "TCP", "port": 443}]}]},
        "reconcilerImage": "ghcr.io/validatedpatterns-sandbox/saw-kubernetes-runtime@sha256:" + "a" * 64,
        "companionNetwork": {"api": {"priority": 49, "to": [{"networks": ["10.0.0.10/32"]}]},
                             "gateway": {"egress": [{"to": [{"ipBlock": {"cidr": "10.0.0.10/32"}}],
                                                     "ports": [{"protocol": "TCP", "port": 443}]}]}},
        "network": {"priority": 80, "egress": [{"name": "synthetic-provider",
                    "to": [{"networks": ["192.0.2.10/32"]}],
                    "ports": [{"portNumber": {"protocol": "TCP", "port": 443}}]}]},
    }


def workspace(name, mode="container"):
    return {"name": name, "profiles": ["data-science"], "values": {"deployment": {"mode": mode}}}


def upstream_config(intake="git", mode="container"):
    cfg = site()
    if mode == "kata":
        cfg["kataRuntimeClassDigest"] = "a" * 64
    return {"global": {"clusterDomain": "pilot.test"},
            "upstreamWorkspaces": {"enabled": True, "site": cfg, "owners": {"pilot": {
                "intake": intake, "mode": mode, "profile": "data-science"}}}}


@pytest.mark.parametrize("issuer_ca,relay_ca", [
    ("issuer-root\nissuer-intermediate\n", None),
    ("issuer-root\nissuer-intermediate\n", ""),
    ("issuer-root\nissuer-intermediate\n", "relay-root\nrelay-intermediate\n"),
    (None, None),
])
def test_provisioning_and_retirement_share_relay_ca(tmp_path, issuer_ca, relay_ca):
    config = upstream_config()
    site_values = config["upstreamWorkspaces"]["site"]
    if issuer_ca is not None:
        site_values["oidc"]["caBundle"] = issuer_ca
    if relay_ca is not None:
        site_values["relay"]["caBundle"] = relay_ca
    expected = relay_ca or issuer_ca

    docs = docs_from(render_file(tmp_path, [workspace("pilot")], config))
    sources = one(docs, "Application", "saw-pilot")["spec"]["sources"]
    relay_sources = [source for source in sources if source["path"] == "charts/saw-workspace-relay"]
    assert len(relay_sources) == 2
    for source in relay_sources:
        assert source["helm"]["valuesObject"].get("caBundle") == expected
    retirement_config = one(docs, "ConfigMap", "saw-upstream-retirement")["data"]
    settings = json.loads(retirement_config["settings.json"])
    assert settings["keycloakCA"] == ("/config/keycloak-ca.crt" if expected else "")
    assert retirement_config.get("keycloak-ca.crt") == expected


@pytest.mark.parametrize("override", [None, "", "ghcr.io/example/runtime@sha256:" + "b" * 64])
def test_upstream_runtime_image_defaults_and_can_be_overridden(tmp_path, override):
    inputs = upstream_config()
    config = inputs["upstreamWorkspaces"]
    chart_values = yaml.safe_load((ROOT / "charts/saw-users/values.yaml").read_text())
    default = chart_values["upstreamWorkspaces"]["defaultReconcilerImage"]
    del config["site"]["reconcilerImage"]
    if override is not None:
        config["site"]["reconcilerImage"] = override

    docs = docs_from(render_file(tmp_path, [workspace("pilot")], inputs))
    companion = next(app for app in by_kind(docs, "Application") if app["metadata"]["name"] == "saw-pilot")
    values = {source["path"]: source["helm"]["valuesObject"] for source in companion["spec"]["sources"]}
    expected = override or default
    retirement = next(job for job in by_kind(docs, "CronJob")
                      if job["metadata"]["name"] == "saw-upstream-retirement")

    assert values["charts/saw-container-workspace"]["reconciler"]["image"] == expected
    assert values["charts/saw-container-workspace"]["bootstrapImage"] == expected
    assert values["charts/saw-runtime-policies"]["preparationImage"] == expected
    assert values["charts/saw-workspace-relay"]["sdkImage"] == expected
    assert retirement["spec"]["jobTemplate"]["spec"]["template"]["spec"]["containers"][0]["image"] == expected


@pytest.mark.parametrize("mode", ["container", "kata"])
def test_new_workspace_renders_one_namespace_and_exactly_three_owned_apps(tmp_path, mode):
    docs = docs_from(render_file(tmp_path, [workspace("pilot", mode)], upstream_config(mode=mode)))
    assert [d["metadata"]["name"] for d in by_kind(docs, "Namespace")] == ["saw-pilot"]
    applications = {d["metadata"]["name"]: d for d in by_kind(docs, "Application")}
    assert set(applications) == {"saw-pilot", "saw-pilot-gateway", "saw-pilot-bom"}
    for application in applications.values():
        assert application["spec"]["destination"]["namespace"] == "saw-pilot"
        assert application["metadata"]["labels"]["saw.redhat.com/workspace-intake"] == "git"
    source = applications["saw-pilot-gateway"]["spec"]["source"]
    assert source["repoURL"] == "oci://quay.io/ai-openshell/charts/openshell"
    assert source["targetRevision"] == "sha256:b54e51396fbbbb1ef00b9272590a261c62455ea880ce6f6c0f4c15dbcb3afd94"
    assert source["path"] == "."
    values = source["helm"]["valuesObject"]
    assert values["server"]["oidc"]["issuer"] == "https://sso.apps.pilot.test/realms/openshell"
    assert values["openshiftRoute"]["host"] == "saw-pilot-gateway.apps.pilot.test"
    assert values["server"]["tls"]["clientCaSecretName"] == "saw-pilot-gateway-public-ca"
    assert not values["pkiInitJob"]["enabled"]
    assert values["server"].get("defaultRuntimeClassName", "") == ("saw-kata" if mode == "kata" else "")
    assert by_kind(docs, "ApplicationSet") == []
    namespace = by_kind(docs, "Namespace")[0]
    assert "saw.redhat.com/registration" not in namespace["metadata"]["labels"]
    claim = next(d for d in by_kind(docs, "ConfigMap") if d["metadata"]["name"] == "saw-claim-pilot")
    assert claim["data"] == {"owner": "pilot", "mode": mode, "backend": "upstream", "intake": "git"}
    assert "Prune=false" in claim["metadata"]["annotations"]["argocd.argoproj.io/sync-options"]
    assert int(claim["metadata"]["annotations"]["argocd.argoproj.io/sync-wave"]) < int(
        namespace["metadata"]["annotations"]["argocd.argoproj.io/sync-wave"])
    desired = next(d for d in by_kind(docs, "ConfigMap") if d["metadata"]["name"] == "saw-workspace-desired")
    assert json.loads(desired["data"]["workspace.json"]) == {
        "schemaVersion": 1, "desiredState": "Running", "profile": "data-science",
    }
    binding = next(d for d in by_kind(docs, "RoleBinding") if d["metadata"]["name"] == "workspace-retirement")
    assert binding["metadata"]["namespace"] == "saw-pilot"
    assert binding["roleRef"] == {"apiGroup": "rbac.authorization.k8s.io", "kind": "ClusterRole",
                                  "name": "saw-upstream-workspace-retirement"}
    assert binding["subjects"] == [{"kind": "ServiceAccount", "name": "saw-upstream-retirement",
                                    "namespace": claim["metadata"]["namespace"]}]
    assert int(binding["metadata"]["annotations"]["argocd.argoproj.io/sync-wave"]) < min(
        int(app["metadata"]["annotations"]["argocd.argoproj.io/sync-wave"]) for app in applications.values())
    gate = next(d for d in by_kind(docs, "ValidatingAdmissionPolicy")
                if d["metadata"]["name"] == "saw-upstream-retirement-gate")
    rules = gate["spec"]["matchConstraints"]["resourceRules"]
    assert rules == [
        {"apiGroups": ["agents.x-k8s.io"], "apiVersions": ["v1alpha1", "v1beta1"], "resources": ["sandboxes", "sandboxes/scale"],
         "operations": ["CREATE", "UPDATE"]},
        {"apiGroups": [""], "apiVersions": ["v1"], "resources": ["pods"], "operations": ["CREATE"]},
    ]
    assert gate["spec"]["matchConstraints"]["namespaceSelector"]["matchLabels"] == {
        "saw.redhat.com/workspace-backend": "upstream", "saw.redhat.com/workspace-retiring": "true",
    }
    assert gate["spec"]["matchConstraints"]["matchPolicy"] == "Exact"
    expression = gate["spec"]["validations"][0]["expression"]
    assert "object.spec.operatingMode == 'Suspended'" in expression
    assert "request.subResource == 'scale'" in expression
    assert "(has(object.spec.replicas) ? object.spec.replicas : 0) <=" in expression
    assert "request.resource.version == 'v1alpha1'" in expression


@pytest.mark.parametrize("created_kinds,app_reconcile_delay", [
    (set(), 0),
    ({"Namespace"}, 0),
    ({"Namespace", "RoleBinding", "Application"}, 0),
    pytest.param({"Namespace", "RoleBinding", "Application"}, 18 * 60, id="delayed-argo-reconciliation"),
])
def test_portal_partial_delete_matches_retirement_worker_contract(tmp_path, monkeypatch, created_kinds, app_reconcile_delay):
    config = upstream_config(intake="portal")
    docs = docs_from(render_file(tmp_path, [], config))
    assert one(docs, "CronJob", "saw-upstream-retirement")["spec"]["schedule"] == "*/1 * * * *"
    config["keycloak"] = {"host": "sso.apps.pilot.test"}
    values_file = tmp_path / "portal-values.yaml"
    values_file.write_text(yaml.safe_dump(config))
    pipeline = one(render("-f", str(values_file)), "Pipeline", "saw-workspace-delete")
    wait_task = next(task for task in pipeline["spec"]["tasks"] if task["name"] == "argo-cd-removes")
    wait_budget = int(next(param["value"] for param in wait_task["params"] if param["name"] == "timeout"))
    cfgs = {doc["metadata"]["name"]: doc for doc in by_kind(docs, "ConfigMap")}
    settings = json.loads(cfgs["saw-upstream-retirement"]["data"]["settings.json"])
    issuer, portal_ns = settings["issuer"], settings["portalNamespace"]
    monkeypatch.setenv("ARGO_NAMESPACE", settings["argoNamespace"])
    monkeypatch.setenv("NAMESPACE", portal_ns)
    monkeypatch.setenv("PIPELINE_RUN", "delete-pilot")
    portal_files = ROOT / "charts/openshell-rhdh/files"
    monkeypatch.setenv("CATALOG_PATH", str(portal_files / "profile-catalog.json"))
    monkeypatch.setenv("RESULT_PATH", str(tmp_path / "result"))
    portal = runpy.run_path(ROOT / "charts/openshell-rhdh/files/portal.py")
    worker = runpy.run_path(ROOT / "charts/saw-users/files/upstream-retirement.py")
    writes, objects = [], {}
    elapsed = 0
    app_deletions = {}

    def api(method, path, body=None, **_):
        if method == "GET":
            if path.endswith("/sandboxes") or "/pods?" in path:
                return {"items": []}
            if path == "/apis/agents.x-k8s.io/v1beta1":
                return {"resources": [{"name": "sandboxes"}]}
            return deepcopy(objects.get(path))
        if method == "POST":
            path += "/" + body["metadata"]["name"]
            body["metadata"].update(uid=f"resource-{len(objects)}", resourceVersion="1")
            objects[path] = deepcopy(body)
        if method == "PUT":
            objects[path] = deepcopy(body)
        if method == "PATCH":
            current = objects[path]
            assert {key: body["metadata"][key] for key in ("uid", "resourceVersion")} == {
                key: current["metadata"][key] for key in ("uid", "resourceVersion")}
            current["metadata"].setdefault("labels", {}).update(body["metadata"].get("labels", {}))
            for key in ("data", "spec"):
                if key in body:
                    current.setdefault(key, {}).update(body[key])
            current["metadata"]["resourceVersion"] += "-updated"
        if method == "DELETE":
            assert body["propagationPolicy"] == "Foreground"
            assert body["preconditions"]["uid"] == objects[path]["metadata"]["uid"]
            if app_reconcile_delay and path.startswith(pending.argo_apps + "/"):
                objects[path]["metadata"]["deletionTimestamp"] = "2026-01-01T00:00:00Z"
                app_deletions[path] = elapsed + app_reconcile_delay
            else:
                del objects[path]
        writes.append((method, path))
        return deepcopy(objects.get(path))

    k8s = SimpleNamespace(call=api)
    pending = worker["Workspace"](api, settings, "pilot")
    entry = portal["registry_entry"]("pilot", "data-science", mode="container")
    entry.update(backend="upstream", desiredState="Running", ownerIssuer=issuer, ownerSubject="subject-pilot")
    marker_path = f"/api/v1/namespaces/{portal_ns}/configmaps/saw-ws-pilot"
    marker = {"metadata": {"name": "saw-ws-pilot", "uid": "registry-uid", "resourceVersion": "1",
                           "labels": {"openshell.pattern/owner": "pilot", portal["WORKSPACE_LABEL"]: "true"}},
              "data": {"user.json": json.dumps(entry)}}
    objects[marker_path] = deepcopy(marker)
    claim = portal["named_claim"](k8s, "pilot", marker, create=True)
    status = cfgs["saw-retirement-pilot"]
    status["metadata"].update(uid="status-uid", resourceVersion="1")
    objects[pending.status_path] = status
    resources = json.loads(cfgs["saw-contract-pilot"]["data"]["resources.json"])
    collections = {"Namespace": "/api/v1/namespaces",
                   "RoleBinding": "/apis/rbac.authorization.k8s.io/v1/namespaces/saw-pilot/rolebindings",
                   "Application": pending.argo_apps}
    for resource in resources:
        kind = resource["kind"]
        if kind not in created_kinds or (kind == "Application" and resource["metadata"]["name"] != "saw-pilot-bom"):
            continue
        portal["_named_workspace"].named_put(k8s, collections[kind], resource, "pilot", claim["metadata"]["uid"], lambda: True)
    monkeypatch.setitem(portal["handle_named"].__globals__, "current_named_subject", lambda *_: entry["ownerSubject"])
    portal["handle_named"](k8s, portal_ns, "pilot", "delete", {"workspaceVersion": "1"}, marker, None, {})
    monkeypatch.setitem(portal["wait_stage"].__globals__, "kube", lambda: k8s)

    def sleep(seconds):
        nonlocal elapsed
        previous_minute = elapsed // 60
        elapsed += seconds
        if elapsed // 60 > previous_minute:
            for path, deadline in list(app_deletions.items()):
                if elapsed >= deadline:
                    del objects[path]
                    del app_deletions[path]
            pending.run(None)

    portal["wait_stage"]("gone", "pilot", wait_budget, sleep=sleep, clock=lambda: elapsed)
    assert (tmp_path / "result").read_text() == "pilot"
    if app_reconcile_delay:
        assert 1200 < elapsed < wait_budget
    deleted = [path for method, path in writes if method == "DELETE"]
    expected = [pending.argo_apps + "/saw-pilot-bom"] if "Application" in created_kinds else []
    if "Namespace" in created_kinds:
        expected.append(pending.ns_path)
    assert deleted == expected


def test_cert_manager_operator_uses_the_platform_catalog():
    spec = yaml.safe_load((ROOT / "values-prod.yaml").read_text())["clusterGroup"]
    subscription = spec["subscriptions"]["cert-manager"]
    assert subscription["name"] == "openshift-cert-manager-operator"
    assert subscription["channel"] == "stable-v1"
    assert subscription["source"] == "redhat-operators"
    namespace = spec["namespaces"][subscription["namespace"]]
    assert namespace == {"operatorGroup": True, "targetNamespaces": []}


def test_git_collision_barrier_precedes_projection_updates(tmp_path):
    config = upstream_config()
    config["projection"] = {"enabled": True}
    docs = docs_from(render_file(tmp_path, [workspace("pilot")], config))
    hook = next(d for d in by_kind(docs, "Job") if d["metadata"]["name"] == "saw-upstream-intake-preflight")
    assert hook["metadata"]["annotations"]["argocd.argoproj.io/hook"] == "PreSync"


@pytest.mark.parametrize("source", ["new", "repeated", "projector", "portal", "vm", "collision", "retired"])
def test_git_presync_holds_existing_owners_without_migrating(source):
    verify = runpy.run_path(ROOT / "charts/saw-users/files/upstream-preflight.py")["verify"]
    apps = "/apis/argoproj.io/v1alpha1/namespaces/vp-gitops/applications"
    labelled = apps + "?labelSelector=openshell.pattern%2Fowner%3Dpilot"
    paths = {labelled: {"items": []}}
    labels = {"openshell.pattern/owner": "pilot",
              "saw.redhat.com/workspace-backend": "upstream",
              "saw.redhat.com/workspace-intake": "git"}
    if source == "projector":
        paths[labelled]["items"] = [{"metadata": {"name": "saw-projector-hash-pilot"}}]
    if source == "portal":
        paths["/api/v1/namespaces/saw-portal/configmaps/saw-ws-pilot"] = {"data": {"user.json": "{}"}}
    if source == "vm":
        paths["/api/v1/namespaces/saw-pilot"] = {"metadata": {"labels": {"openshell.pattern/owner": "pilot"}}}
    if source == "collision":
        paths[apps + "/saw-pilot-gateway"] = {"metadata": {"labels": {"openshell.pattern/owner": "pilot-gateway"}}}
    if source in {"repeated", "retired"}:
        paths["/api/v1/namespaces/saw-pilot"] = {"metadata": {"labels": labels}}
        paths[apps + "/saw-pilot-gateway"] = {"metadata": {"name": "saw-pilot-gateway", "labels": labels}}
        paths["/api/v1/namespaces/vp-gitops/configmaps/saw-claim-pilot"] = {
            "immutable": True, "data": {"owner": "pilot", "mode": "container", "backend": "upstream", "intake": "git"},
        }
    if source == "retired":
        paths["/api/v1/namespaces/vp-gitops/configmaps/saw-retirement-pilot"] = {"data": {"phase": "Draining"}}
    assert verify(paths.get, "pilot", "container", "vp-gitops", "saw-portal") is (source in ("new", "repeated"))


def test_generated_app_children_fit_app_project_destinations(tmp_path):
    docs = docs_from(render_file(tmp_path, [workspace("pilot")], upstream_config()))
    project = by_kind(docs, "AppProject")[0]
    destinations = {dest["namespace"] for dest in project["spec"]["destinations"]}
    applications = {d["metadata"]["name"]: d["spec"] for d in by_kind(docs, "Application")}
    sources = [*applications["saw-pilot"]["sources"], applications["saw-pilot-bom"]["source"]]
    archive = os.environ.get("SAW_UPSTREAM_OPENSHELL_CHART")
    if archive:
        sources.append(applications["saw-pilot-gateway"]["source"])
    namespaces = set()
    for source in sources:
        values = tmp_path / (source["helm"]["releaseName"] + "-values.json")
        values.write_text(json.dumps(source["helm"]["valuesObject"]))
        path = ROOT / source["path"] if not source["repoURL"].startswith("oci:") else Path(archive)
        children = docs_from(helm(
            "template", source["helm"]["releaseName"], str(path), "-n", "saw-pilot", "-f", str(values),
            "--api-versions", "policy.networking.k8s.io/v1alpha1/AdminNetworkPolicy",
            "--api-versions", "admissionregistration.k8s.io/v1/ValidatingAdmissionPolicy",
            "--api-versions", "agents.x-k8s.io/v1beta1/Sandbox",
        ))
        namespaces.update(d["metadata"]["namespace"] for d in children if d["metadata"].get("namespace"))
    assert namespaces <= destinations
    assert {"saw-pilot", "openshell-agents", "saw-keycloak"} <= destinations


def test_rejects_conflicting_image_values_for_duplicate_sandbox_names(tmp_path):
    inputs = upstream_config()
    slots = inputs["upstreamWorkspaces"]["site"]["profiles"]["data-science"]["slots"]
    slots["cuda-dev/notebook"] = slots.pop("cuda-dev/cuda-sandbox")
    result = render_file(tmp_path, [workspace("pilot")], inputs)
    assert result.returncode != 0
    assert "cannot assign different images" in result.stderr
