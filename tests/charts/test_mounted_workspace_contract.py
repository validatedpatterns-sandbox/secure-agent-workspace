"""Compile the actual GitOps inputs without cluster access."""
import copy
import json
import sys
from types import SimpleNamespace

import pytest
import yaml

from openshell_chart import SANDBOX_API, pinned_archive, render_source
from test_saw_users_chart import ROOT, docs_from, helm

sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "kubernetes-runtime"))
from saw_kubernetes.reconcile import MountedController
from saw_kubernetes.compiler import digest
from saw_kubernetes.core import shared

pytestmark = pytest.mark.ci_external


def workspace(name, mode="container"):
    return {"name": name, "profiles": ["data-science"], "values": {"deployment": {"mode": mode}}}


def workspace_values(*users):
    site = yaml.safe_load((ROOT / "overrides/saw-container.yaml").read_text())["openshellWorkspace"]
    site["relay"]["egress"] = [
        {"to": [{"ipBlock": {"cidr": "192.0.2.11/32"}}], "ports": [{"protocol": "TCP", "port": 443}]},
    ]
    return {"global": {"clusterDomain": "pilot.test"}, "openshellWorkspace": site, "users": list(users)}


@pytest.mark.parametrize("mode", ("container", "kata"))
def test_gitops_companion_config_compiles_shipped_bom(tmp_path, mode):
    namespace = "saw-pilot"
    base = f"/api/v1/namespaces/{namespace}"
    uid = "a6351221-379b-4b5a-8fad-5fa5aef361c1"
    subject = "d4a1464a-b905-4a43-aff8-8440d2d9019c"
    user = {**workspace("pilot", mode), "modelInputs": {"inference.model": "nvidia/initial"}}
    inputs = workspace_values(user)
    site = inputs["openshellWorkspace"]
    site["oidc"]["caBundle"] = "test issuer CA\n"
    site["proxy"] = {"url": "https://proxy.pilot.test:3128", "caBundle": "test proxy CA\n", "caKey": "proxy-ca.crt"}
    site["storage"] = {"gatewayClass": "gateway-data", "workspaceClass": "workspaces",
                       "sharedClass": "tool-gates", "reconcilerClass": "controller-state"}
    placement = {"handler": "kata", "overhead": None, "scheduling": None}
    if mode == "kata":
        site["kataRuntimeClassDigest"] = digest(placement)
    site["network"]["egress"][0].update(name="synthetic", to=[{"networks": ["192.0.2.10/32"]}])
    overrides = tmp_path / "site.yaml"
    overrides.write_text(yaml.safe_dump(inputs))
    parent = docs_from(helm("template", "saw-users", str(ROOT / "charts/saw-users"),
                            "-f", str(ROOT / "overrides/saw-container.yaml"), "-f", str(overrides)))
    apps = {d["metadata"]["name"]: d["spec"] for d in parent if d["kind"] == "Application"}
    companion = next(s for s in apps[namespace]["sources"] if s["path"] == "charts/saw-container-workspace")
    runtime_policies = next(s for s in apps[namespace]["sources"] if s["path"] == "charts/saw-runtime-policies")
    bom = apps[namespace + "-bom"]["source"]
    gateway_values = apps[namespace + "-gateway"]["source"]["helm"]["valuesObject"]
    collector = {"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "openshell-agents"}},
                 "podSelector": {"matchLabels": {"app.kubernetes.io/name": "saw-ocsf-collector",
                                                 "app.kubernetes.io/component": "opentelemetry-collector"}}}
    endpoint = "http://saw-ocsf-collector.openshell-agents.svc:4317"
    assert gateway_values["gatewayConfig"]["openshell.gateway.otlp.ocsf"] == {"enabled": True, "endpoint": endpoint}
    policy_values = runtime_policies["helm"]["valuesObject"]
    assert policy_values["ocsfEndpoint"] == endpoint
    assert policy_values["agentTraceEndpoint"] == ""
    gateway_egress = {"to": [collector], "ports": [{"protocol": "TCP", "port": 4317}]}
    assert gateway_egress in companion["helm"]["valuesObject"]["network"]["gateway"]["egress"]
    assert gateway_values["server"]["dataStorageClass"] == "gateway-data"
    assert gateway_values["server"]["oidc"]["caConfigMapName"] == "saw-pilot-gateway-oidc-ca"
    assert gateway_values["upstreamProxy"]["caBundle"] == {
        "configMapName": "saw-pilot-gateway-proxy-ca", "key": "proxy-ca.crt"}
    if archive := pinned_archive():
        gateway_docs = docs_from(render_source(apps[namespace + "-gateway"]["source"], namespace,
                                               tmp_path / "gateway-values.json", chart=archive,
                                               api_versions=(SANDBOX_API,)))
        statefulset = next(doc for doc in gateway_docs if doc["kind"] == "StatefulSet")
        assert statefulset["spec"]["volumeClaimTemplates"][0]["spec"]["storageClassName"] == "gateway-data"
        trust = {vol["configMap"]["name"]: vol["configMap"]
                 for vol in statefulset["spec"]["template"]["spec"]["volumes"] if "configMap" in vol}
        assert "saw-pilot-gateway-oidc-ca" in trust
        assert trust["saw-pilot-gateway-proxy-ca"]["items"][0]["key"] == "proxy-ca.crt"
    relays = [s for s in apps[namespace]["sources"] if s["path"] == "charts/saw-workspace-relay"]
    assert len(relays) == 2 and all(relay["helm"]["valuesObject"]["caBundle"] == "test issuer CA\n" for relay in relays)

    def render(source):
        values = tmp_path / (source["path"].split("/")[-1] + ".json")
        values.write_text(json.dumps(source["helm"]["valuesObject"]))
        args = ["template", source["helm"]["releaseName"], str(ROOT / source["path"]),
                "-n", namespace, "-f", str(values), "--api-versions",
                "policy.networking.k8s.io/v1alpha1/AdminNetworkPolicy", "--api-versions",
                "admissionregistration.k8s.io/v1/ValidatingAdmissionPolicy"]
        return docs_from(helm(*args))

    resources = {base: next(d for d in parent if d["kind"] == "Namespace")}
    children = render(companion)
    by_kind_name = {(doc["kind"], doc["metadata"]["name"]): doc for doc in children}
    gateway_policy = by_kind_name["NetworkPolicy", namespace + "-gateway-gateway-connectivity"]
    assert gateway_egress in gateway_policy["spec"]["egress"]
    policy_docs = render(runtime_policies)
    supervisor_egress = next(doc["spec"]["egress"] for doc in policy_docs if doc["kind"] == "AdminNetworkPolicy")
    assert {"name": "ocsf-collector", "action": "Pass", "to": [{"pods": collector}],
            "ports": [{"portNumber": {"protocol": "TCP", "port": 4317}}]} in supervisor_egress
    rule_names = [rule["name"] for rule in supervisor_egress]
    assert rule_names.index("ocsf-collector") < rule_names.index("deny-private-networks")
    reconciler = by_kind_name["Deployment", namespace + "-gateway-reconciler"]
    pod = reconciler["spec"]["template"]["spec"]
    admission = by_kind_name["ValidatingAdmissionPolicy", namespace + "-gateway-sandbox-pods"]["spec"]
    claims = next(field for field in admission["variables"] if field["name"] == "reconcilerModelClaims")
    assert json.loads(claims["expression"]) == ["saw-gate-cuda", "saw-gate-notebook"]
    gate_volumes = {volume["name"]: volume["persistentVolumeClaim"]["claimName"] for volume in pod["volumes"]
                    if volume["name"].startswith("saw-gate-")}
    gate_mounts = {mount["name"]: mount["mountPath"] for mount in pod["containers"][0]["volumeMounts"]
                   if mount["mountPath"].startswith("/gates/")}
    assert gate_volumes == {name: name for name in json.loads(claims["expression"])}
    assert gate_mounts == {name: f"/gates/{name}" for name in gate_volumes}
    model_rule = next(item["expression"] for item in admission["validations"]
                      if "approved model gates" in item["message"])
    assert "v.persistentVolumeClaim.claimName == v.name" in model_rule
    assert "m.mountPath == '/gates/' + m.name" in model_rule
    ledger = by_kind_name["PersistentVolumeClaim", namespace + "-gateway-reconciler-state"]
    assert ledger["spec"]["storageClassName"] == "controller-state"
    assert by_kind_name["ConfigMap", "saw-pilot-gateway-oidc-ca"]["data"] == {"ca.crt": "test issuer CA\n"}
    assert by_kind_name["ConfigMap", "saw-pilot-gateway-proxy-ca"]["data"] == {"proxy-ca.crt": "test proxy CA\n"}
    assert by_kind_name["PersistentVolumeClaim", "workspace-notebook"]["spec"]["storageClassName"] == "workspaces"
    gate_claim = by_kind_name["PersistentVolumeClaim", "saw-gate-notebook"]
    assert gate_claim["spec"]["storageClassName"] == "tool-gates"
    limit_range = by_kind_name["LimitRange", "saw-workspace-limits"]
    assert limit_range["metadata"]["namespace"] == namespace
    wave = "argocd.argoproj.io/sync-wave"
    assert int(limit_range["metadata"]["annotations"][wave]) < min(
        int(doc["metadata"].get("annotations", {}).get(wave, 0)) for doc in children if doc["kind"] == "Job")
    assert limit_range["spec"]["limits"] == [{
        "type": "Container", "defaultRequest": {"cpu": "100m", "memory": "128Mi"},
        "default": {"cpu": "1", "memory": "1Gi"},
    }]
    gate = next(doc for doc in children if doc["kind"] == "Job" and any(
        volume.get("persistentVolumeClaim", {}).get("claimName") == "saw-gate-notebook"
        for volume in doc["spec"]["template"]["spec"]["volumes"]))

    def wave(doc):
        return int(doc["metadata"].get("annotations", {}).get("argocd.argoproj.io/sync-wave", "0"))

    assert all(wave(doc) == 2 for doc in (reconciler, ledger, gate, gate_claim))
    assert gate["metadata"]["annotations"]["argocd.argoproj.io/hook"] == "Sync"
    assert gate["metadata"]["annotations"]["argocd.argoproj.io/hook-delete-policy"] == "BeforeHookCreation,HookFailed"
    assert "--harness" in gate["spec"]["template"]["spec"]["containers"][0]["command"]
    # WaitForFirstConsumer slot PVCs must not delay their first consumers.
    slot_claims = [doc for (kind, name), doc in by_kind_name.items()
                   if kind == "PersistentVolumeClaim" and name != ledger["metadata"]["name"]]
    gate_jobs = [doc for (kind, _), doc in by_kind_name.items() if kind == "Job"
                 and doc["spec"]["template"]["spec"].get("serviceAccountName") == "saw-gate-preparation"]
    assert slot_claims and gate_jobs
    for relay in (source for source in apps[namespace]["sources"] if source["path"] == "charts/saw-workspace-relay"):
        identity_jobs = [doc for doc in render(relay) if doc["kind"] == "Job"]
        assert identity_jobs and all(wave(job) < min(map(wave, slot_claims)) for job in identity_jobs)
    assert all(wave(reconciler) <= wave(claim) for claim in slot_claims)
    assert all(wave(job) == max(map(wave, slot_claims)) for job in gate_jobs)
    groups = {"NetworkPolicy": f"/apis/networking.k8s.io/v1/namespaces/{namespace}/networkpolicies/",
              "AdminNetworkPolicy": "/apis/policy.networking.k8s.io/v1alpha1/adminnetworkpolicies/",
              "ValidatingAdmissionPolicy": "/apis/admissionregistration.k8s.io/v1/validatingadmissionpolicies/",
              "ValidatingAdmissionPolicyBinding": "/apis/admissionregistration.k8s.io/v1/validatingadmissionpolicybindings/"}
    for doc in parent + children + render(bom) + policy_docs:
        kind = doc["kind"]
        endpoint = {"ConfigMap": "configmaps", "PersistentVolumeClaim": "persistentvolumeclaims"}.get(kind)
        if endpoint and doc["metadata"].get("namespace", namespace) == namespace:
            name = doc["metadata"]["name"]
            doc["metadata"].update(uid="source-" + name, resourceVersion="one")
            resources[f"{base}/{endpoint}/{name}"] = doc
            if kind == "PersistentVolumeClaim":
                doc["status"] = {"phase": "Pending"}
        elif kind in groups:
            name = doc["metadata"]["name"]
            doc["metadata"].update(uid="source-" + name, resourceVersion="one")
            resources[groups[kind] + name] = doc
    resources[base]["metadata"].update(uid=uid, resourceVersion="one")
    if mode == "kata":
        resources["/apis/node.k8s.io/v1/runtimeclasses/saw-kata"] = {
            "metadata": {"name": "saw-kata", "uid": "a9231947-9686-4bd2-8914-16a9bcc37f51", "resourceVersion": "one"},
            **placement,
        }
    config = json.loads(resources[base + "/configmaps/saw-pilot-gateway-reconciler-config"]["data"]["controller.json"])
    for binding in config["compiler"]["bindings"].values():
        assert binding["resources"] == {"requests": {"cpu": "500m", "memory": "1Gi"},
                                        "limits": {"cpu": "2", "memory": "4Gi"}}
    resources[base + "/configmaps/saw-owner-subject"] = {
        "metadata": {"name": "saw-owner-subject", "uid": "owner", "resourceVersion": "one",
                     "annotations": {"saw.redhat.com/owner-resolution": "resolved"}},
        "data": {"subject": subject, "issuer": config["ownerIssuer"], "namespaceUID": uid},
    }
    api = SimpleNamespace(request=lambda method, path: copy.deepcopy(resources[path]))
    gateway = SimpleNamespace(call=lambda method, payload: {"profiles": []})
    controller = MountedController(config, api, tmp_path / "state", tmp_path / "identity",
                                   gate_directory=tmp_path / "gates")
    identity, desired, observations = controller._observe({})
    assert desired["modelInputs"] == {"inference.model": "nvidia/initial"}
    controller._verify_boundary(observations)
    plan = controller._compile(gateway, desired["profile"], identity, observations, {})
    assert plan["ownerSubject"] == subject and plan["ownerID"] == uid
    assert plan["runtimeClass"]["name"] == ("saw-kata" if mode == "kata" else "")
    notebook = next(w for w in plan["workspaces"] if w["name"] == "default")["sandboxes"][0]
    binding = config["compiler"]["bindings"]["default/openclaw"]
    assert binding["toolGate"]["harness"]["name"] == "ds-default"
    driver = notebook["spec"]["template"]["driver_config"]["kubernetes"]
    mounts = driver["containers"]["agent"]["volume_mounts"]
    assert any(mount["mount_path"] == "/sandbox/harness" and mount["read_only"] for mount in mounts)
    assert binding["browser"]["origin"] in notebook["spec"]["command"][2]
    assert notebook["spec"]["template"]["image"] in config["allowedImages"]["default/openclaw"]
    claims = {claim["name"]: claim["uid"] for claim in plan["claims"]}
    assert claims == {name: "source-" + name for name in (
        "workspace-notebook", "saw-gate-notebook", "saw-audit-notebook",
        "workspace-cuda", "saw-gate-cuda", "saw-audit-cuda",
    )}

    profiles = resources[base + "/configmaps/saw-bom-profiles"]
    key = "profiles__data-science__default__providers.yaml"
    changed = yaml.safe_load(profiles["data"][key])
    provider = next(p for p in changed["spec"]["providers"] if p["name"] == "brave")
    provider["enabled"] = False
    profiles["data"][key] = yaml.safe_dump(changed)
    profiles["metadata"]["resourceVersion"] = "two"
    replacement = controller._compile(gateway, desired["profile"], identity, {}, {})
    assert replacement["revision"] != plan["revision"]
    assert [w["sandboxes"] for w in replacement["workspaces"]] == [w["sandboxes"] for w in plan["workspaces"]]

    selected = {}
    changed_models = controller._compile(gateway, desired["profile"], identity, {}, {},
                                         model_inputs={"inference.model": "nvidia/another-model"},
                                         model_selections=selected)
    assert changed_models["revision"] == replacement["revision"]
    assert selected["default/openclaw"]["model"] == "nvidia/another-model"
    for slot in selected:
        ws, name = slot.split("/")
        claim = config["compiler"]["bindings"][slot]["toolGate"]["trusted"]["claimName"]
        bundle = tmp_path / "gates" / claim / "bundle"
        bundle.mkdir(parents=True)
        (bundle / "identity.json").write_text(json.dumps(shared.tool_gate_identity("pilot", subject, ws, name)))
        (bundle / "relay-proof").write_text("a" * 64)
    controller._publish_models(selected, identity, 1)
    persisted = tmp_path / "gates" / "saw-gate-notebook" / "bundle" / "model.json"
    assert json.loads(persisted.read_text()) == {"model": "nvidia/another-model", "generation": 2, "settings": {}}


@pytest.mark.parametrize("case", ["disabled", "custom", "site-managed", "existing-rule"])
def test_upstream_telemetry_respects_site_overrides(tmp_path, case):
    inputs = workspace_values(workspace("pilot"))
    site = inputs["openshellWorkspace"]
    endpoint = "https://collector.site-telemetry.svc:9443" if case != "disabled" else ""
    labels = {"app.kubernetes.io/name": "site-collector", "app.kubernetes.io/component": "telemetry"}
    telemetry = {"ocsfEndpoint": endpoint, "agentTraces": True}
    if case == "custom":
        telemetry["collector"] = {"namespace": "site-telemetry", "podLabels": labels, "port": 9443}
    elif case == "site-managed":
        telemetry["collector"] = None
    elif case == "existing-rule":
        explicit = {"name": "ocsf-collector", "to": [{"networks": ["192.0.2.11/32"]}],
                    "ports": [{"portNumber": {"protocol": "TCP", "port": 9443}}]}
        site["network"]["egress"].append(explicit)
    site["telemetry"] = telemetry
    overrides = tmp_path / "site.yaml"
    overrides.write_text(yaml.safe_dump(inputs))
    parent = docs_from(helm("template", "saw-users", str(ROOT / "charts/saw-users"),
                            "-f", str(ROOT / "overrides/saw-container.yaml"), "-f", str(overrides)))
    apps = {d["metadata"]["name"]: d["spec"] for d in parent if d["kind"] == "Application"}
    gateway = apps["saw-pilot-gateway"]["source"]["helm"]["valuesObject"]["gatewayConfig"]
    sources = {s["path"]: s["helm"]["valuesObject"] for s in apps["saw-pilot"]["sources"]}
    companion = sources["charts/saw-container-workspace"]["network"]["gateway"]["egress"]
    runtime = sources["charts/saw-runtime-policies"]
    assert runtime["ocsfEndpoint"] == runtime["agentTraceEndpoint"] == endpoint
    otlp = {key: value for key, value in gateway.items() if key.startswith("openshell.gateway.otlp.")}
    assert otlp == ({f"openshell.gateway.otlp.{name}": {"enabled": True, "endpoint": endpoint}
                     for name in ("ocsf", "agent")} if endpoint else {})
    collector_rules = [rule for rule in runtime["network"]["egress"] if rule["name"] == "ocsf-collector"]
    if case == "custom":
        peer = {"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "site-telemetry"}},
                "podSelector": {"matchLabels": labels}}
        assert collector_rules == [{"name": "ocsf-collector", "to": [{"pods": peer}],
                                    "ports": [{"portNumber": {"protocol": "TCP", "port": 9443}}]}]
        assert {"to": [peer], "ports": [{"protocol": "TCP", "port": 9443}]} in companion
    elif case == "existing-rule":
        assert collector_rules == [explicit]
    else:
        assert not collector_rules
        assert not {4317, 9443} & {port["port"] for rule in companion for port in rule["ports"]}


def test_container_and_kata_share_site_priorities_with_disjoint_subjects(tmp_path):
    inputs = workspace_values(workspace("pilot"), workspace("katapilot", "kata"))
    site = inputs["openshellWorkspace"]
    capabilities = ["--api-versions", "policy.networking.k8s.io/v1alpha1/AdminNetworkPolicy",
                    "--api-versions", "admissionregistration.k8s.io/v1/ValidatingAdmissionPolicy"]
    source_file = tmp_path / "site.json"
    source_file.write_text(json.dumps(inputs))
    parent = docs_from(helm("template", "parent", str(ROOT / "charts/saw-users"), "-f", str(source_file)))
    workspaces = [doc for doc in parent if doc["kind"] == "Application"
                  and doc["metadata"]["name"] in {"saw-pilot", "saw-katapilot"}]
    assert len(workspaces) == 2
    api_priorities, supervisor_priorities = [], []
    for app in workspaces:
        namespace = app["metadata"]["name"]
        gateway = f"{namespace}-gateway"
        policies = {}
        for source in app["spec"]["sources"]:
            chart = source["path"]
            if chart not in ("charts/saw-container-workspace", "charts/saw-runtime-policies"):
                continue
            rendered_values = source["helm"]["valuesObject"]
            source_file.write_text(json.dumps(rendered_values))
            rendered = docs_from(helm("template", source["helm"]["releaseName"], str(ROOT / chart),
                                      "-f", str(source_file), "-n", namespace, *capabilities))
            policies.update({doc["metadata"]["name"]: doc for doc in rendered
                             if doc["kind"] in ("AdminNetworkPolicy", "NetworkPolicy")})

        api = policies[f"{gateway}-api"]["spec"]
        supervisor = next(doc["spec"] for name, doc in policies.items() if doc["kind"] == "AdminNetworkPolicy"
                          and name.endswith("-runtime-egress"))
        api_priorities.append(api["priority"])
        supervisor_priorities.append(supervisor["priority"])
        for subject in (api["subject"]["pods"], supervisor["subject"]["pods"]):
            assert subject["namespaceSelector"] == {"matchLabels": {"kubernetes.io/metadata.name": namespace}}
        assert api["subject"]["pods"]["podSelector"] == {
            "matchLabels": {"saw.redhat.com/kubernetes-api": "allow"},
            "matchExpressions": [{"key": "openshell.ai/boundary-role", "operator": "DoesNotExist"}],
        }
        assert supervisor["subject"]["pods"]["podSelector"] == {"matchLabels": {
            "openshell.ai/boundary-role": "supervisor", "openshell.ai/gateway-id": gateway,
        }}
        for name in (f"{gateway}-api", f"{gateway}-reconciler-gateway"):
            assert policies[name]["metadata"]["annotations"]["argocd.argoproj.io/sync-wave"] == "-13"
    assert api_priorities == [site["companionNetwork"]["api"]["priority"]] * 2
    assert supervisor_priorities == [site["network"]["priority"]] * 2
