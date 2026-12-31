import json
from fnmatch import fnmatchcase

import pytest
import yaml

from openshell_chart import CHART_OCI, MANIFEST_DIGEST, SANDBOX_API, pinned_archive, render_source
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


def upstream_config(mode="container"):
    cfg = site()
    if mode == "kata":
        cfg["kataRuntimeClassDigest"] = "a" * 64
    return {"global": {"clusterDomain": "pilot.test"}, "openshellWorkspace": cfg}


@pytest.mark.parametrize("issuer_ca,relay_ca", [
    ("issuer-root\nissuer-intermediate\n", None),
    ("issuer-root\nissuer-intermediate\n", ""),
    ("issuer-root\nissuer-intermediate\n", "relay-root\nrelay-intermediate\n"),
    (None, None),
])
def test_workspace_sources_share_relay_ca(tmp_path, issuer_ca, relay_ca):
    config = upstream_config()
    site_values = config["openshellWorkspace"]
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



@pytest.mark.parametrize("override", [None, "", "ghcr.io/example/runtime@sha256:" + "b" * 64])
def test_upstream_runtime_image_defaults_and_can_be_overridden(tmp_path, override):
    inputs = upstream_config()
    config = inputs["openshellWorkspace"]
    default = yaml.safe_load((ROOT / "charts/saw-container-workspace/values.yaml").read_text())["bootstrapImage"]
    del config["reconcilerImage"]
    if override is not None:
        config["reconcilerImage"] = override

    docs = docs_from(render_file(tmp_path, [workspace("pilot")], inputs))
    companion = next(app for app in by_kind(docs, "Application") if app["metadata"]["name"] == "saw-pilot")
    values = {source["path"]: source["helm"]["valuesObject"] for source in companion["spec"]["sources"]}
    expected = override or default
    companion_values = values["charts/saw-container-workspace"]
    assert "enabled" not in companion_values["workspace"]
    assert "enabled" not in companion_values["reconciler"]

    assert values["charts/saw-container-workspace"]["reconciler"]["image"] == expected
    assert values["charts/saw-container-workspace"]["bootstrapImage"] == expected
    assert values["charts/saw-runtime-policies"]["preparationImage"] == expected


@pytest.mark.ci_external
@pytest.mark.parametrize("mode", ["container", "kata"])
def test_reconciler_image_upgrade_preserves_workspace_identity_and_storage(tmp_path, mode):
    namespace = "saw-pilot"
    reconciler = f"{namespace}-gateway-reconciler"
    inputs = upstream_config(mode=mode)
    site = inputs["openshellWorkspace"]
    original_image = site["reconcilerImage"]
    new_image = "ghcr.io/validatedpatterns-sandbox/saw-kubernetes-runtime@sha256:" + "b" * 64
    assert new_image != original_image
    api_versions = ("policy.networking.k8s.io/v1alpha1/AdminNetworkPolicy",
                    "admissionregistration.k8s.io/v1/ValidatingAdmissionPolicy")

    def render_upgrade(image):
        site["reconcilerImage"] = image
        parent = docs_from(render_file(tmp_path, [workspace("pilot", mode)], inputs))
        app = one(parent, "Application", namespace)
        source = next(s for s in app["spec"]["sources"] if s["path"] == "charts/saw-container-workspace")
        companion = docs_from(render_source(source, namespace, tmp_path / "companion.json", api_versions=api_versions))
        return [doc for doc in parent if doc is not app], companion

    original_parent, original = render_upgrade(original_image)
    new_parent, upgraded = render_upgrade(new_image)

    # The workspace, desired state, gateway and BOM Applications retain their identities.
    assert new_parent == original_parent
    claims = by_kind(original, "PersistentVolumeClaim")
    assert {claim["metadata"]["name"] for claim in claims} >= {f"{reconciler}-state", "workspace-notebook"}
    assert by_kind(upgraded, "PersistentVolumeClaim") == claims
    for name in (f"{reconciler}-config", "saw-runtime-status"):
        assert one(upgraded, "ConfigMap", name) == one(original, "ConfigMap", name)

    original_deployment = one(original, "Deployment", reconciler)
    container = original_deployment["spec"]["template"]["spec"]["containers"][0]
    assert container["image"] == original_image
    container["image"] = new_image
    assert one(upgraded, "Deployment", reconciler) == original_deployment



@pytest.mark.parametrize("mode", ["container", "kata"])
def test_new_workspace_renders_one_namespace_and_exactly_three_owned_apps(tmp_path, mode):
    docs = docs_from(render_file(tmp_path, [workspace("pilot", mode)], upstream_config(mode=mode)))
    assert [d["metadata"]["name"] for d in by_kind(docs, "Namespace")] == ["saw-pilot"]
    applications = {d["metadata"]["name"]: d for d in by_kind(docs, "Application")}
    assert set(applications) == {"saw-pilot", "saw-pilot-gateway", "saw-pilot-bom"}
    assert {name: app["spec"]["syncPolicy"]["retry"] for name, app in applications.items()} == {
        "saw-pilot": {"limit": -1, "refresh": True},
        "saw-pilot-gateway": {"limit": 20},
        "saw-pilot-bom": {"limit": 20},
    }
    for application in applications.values():
        assert application["spec"]["destination"]["namespace"] == "saw-pilot"
        assert application["metadata"]["labels"]["saw.redhat.com/workspace-intake"] == "git"
        compare = application["metadata"]["annotations"].get("argocd.argoproj.io/compare-options")
        expected = "ServerSideDiff=true" if application["metadata"]["name"] == "saw-pilot-gateway" else None
        assert compare == expected
    source = applications["saw-pilot-gateway"]["spec"]["source"]
    assert source["repoURL"] == CHART_OCI
    assert source["targetRevision"] == MANIFEST_DIGEST
    assert source["path"] == "." and "chart" not in source
    assert not {"apiVersions", "kubeVersion"}.intersection(source["helm"])
    values = source["helm"]["valuesObject"]
    assert values["server"]["oidc"]["issuer"] == "https://sso.apps.pilot.test/realms/openshell"
    assert values["openshiftRoute"]["host"] == "saw-pilot-gateway.apps.pilot.test"
    assert values["pkiInitJob"]["enabled"]
    assert values["openshiftRoute"]["host"] in values["pkiInitJob"]["serverDnsNames"]
    assert {"name": "OPENSHELL_TLS_CLIENT_CA", "value": "/etc/saw-client-trust/ca.crt"} in values["server"]["extraEnv"]
    assert values["server"].get("defaultRuntimeClassName", "") == ("saw-kata" if mode == "kata" else "")
    assert by_kind(docs, "ApplicationSet") == []
    namespace = by_kind(docs, "Namespace")[0]
    assert "saw.redhat.com/registration" not in namespace["metadata"]["labels"]
    assert not any(doc["metadata"]["name"].startswith("saw-claim-") for doc in by_kind(docs, "ConfigMap"))
    desired = next(d for d in by_kind(docs, "ConfigMap") if d["metadata"]["name"] == "saw-workspace-desired")
    assert json.loads(desired["data"]["workspace.json"]) == {
        "schemaVersion": 1, "desiredState": "Running", "profile": "data-science",
    }
    deny = one(docs, "NetworkPolicy", "saw-intake-deny")
    assert deny["spec"] == {
        "podSelector": {}, "policyTypes": ["Ingress", "Egress"], "ingress": [], "egress": [],
    }
    assert int(deny["metadata"]["annotations"]["argocd.argoproj.io/sync-wave"]) < min(
        int(app["metadata"]["annotations"]["argocd.argoproj.io/sync-wave"]) for app in applications.values())


@pytest.mark.ci_external
@pytest.mark.parametrize("mode", ["container", "kata"])
def test_stock_workspace_openshell_pins_match_backend_boms(tmp_path, mode):
    vm_values = yaml.safe_load((ROOT / "charts/openshell-saw/values.yaml").read_text())
    vm_openshell = vm_values["bom"]["spec"]["openshell"]

    docs = docs_from(render_file(tmp_path, [workspace("pilot", mode)], upstream_config(mode=mode)))
    gateway = one(docs, "Application", "saw-pilot-gateway")["spec"]["source"]
    gateway_values = gateway["helm"]["valuesObject"]
    sources = one(docs, "Application", "saw-pilot")["spec"]["sources"]
    companion = next(source for source in sources if source["path"] == "charts/saw-container-workspace")
    compiler = companion["helm"]["valuesObject"]["reconciler"]["compiler"]

    # The Podman carry replaces the VM gateway. Kubernetes keeps its pinned base.
    carry = (ROOT / "openshell-gateway-carry/Dockerfile.podman").read_text()
    base = next(line.removeprefix("ARG BASE_IMAGE=") for line in carry.splitlines()
                if line.startswith("ARG BASE_IMAGE="))
    gateway_image = "{registry}/{repository}@{digest}".format(**gateway_values["gateway"]["image"])
    assert gateway_image == base
    assert vm_openshell["gateway"]["image"].startswith(
        "ghcr.io/validatedpatterns-sandbox/saw-openshell-gateway@sha256:")
    assert gateway_image != vm_openshell["gateway"]["image"]

    supervisor = gateway_values["supervisor"]["image"]
    assert "{registry}/{repository}@{digest}".format(**supervisor) == vm_openshell["supervisor"]["image"]
    # Both backends use the same protocol version and supervisor binary.
    for component in ("gateway", "supervisor"):
        assert compiler["gatewayVersion"] == vm_openshell[component]["version"], component


def test_pattern_uses_gateway_owned_pki_without_cert_manager():
    spec = yaml.safe_load((ROOT / "values-prod.yaml").read_text())["clusterGroup"]
    assert "cert-manager" not in spec["subscriptions"]


def test_workspace_owner_intake_and_mode_cannot_change(tmp_path):
    docs = docs_from(render_file(tmp_path, [workspace("pilot")], upstream_config()))
    policy = one(docs, "ValidatingAdmissionPolicy", "saw-workspace-intake-identity")["spec"]
    assert all(rule["operations"] == ["UPDATE"] for rule in policy["matchConstraints"]["resourceRules"])
    expression = policy["validations"][0]["expression"]
    for label in ("openshell.pattern/owner", "saw.redhat.com/workspace-backend",
                  "saw.redhat.com/workspace-intake", "saw.redhat.com/workspace-mode"):
        assert f"'{label}'" in expression
    assert "variables.oldLabels[field] == variables.newLabels[field]" in expression


def test_generated_app_children_fit_app_project_destinations(tmp_path):
    docs = docs_from(render_file(tmp_path, [workspace("pilot")], upstream_config()))
    project = by_kind(docs, "AppProject")[0]
    destinations = {dest["namespace"] for dest in project["spec"]["destinations"]}
    applications = {d["metadata"]["name"]: d["spec"] for d in by_kind(docs, "Application")}
    sources = [*applications["saw-pilot"]["sources"], applications["saw-pilot-bom"]["source"]]
    archive = pinned_archive()
    if archive:
        sources.append(applications["saw-pilot-gateway"]["source"])
    namespaces = set()
    for source in sources:
        values = tmp_path / (source["helm"]["releaseName"] + "-values.json")
        path = archive if source["repoURL"].startswith("oci:") else None
        children = docs_from(render_source(source, "saw-pilot", values, chart=path, api_versions=(
            "policy.networking.k8s.io/v1alpha1/AdminNetworkPolicy",
            "admissionregistration.k8s.io/v1/ValidatingAdmissionPolicy", SANDBOX_API)))
        namespaces.update(d["metadata"]["namespace"] for d in children if d["metadata"].get("namespace"))
    assert all(any(fnmatchcase(ns, allowed) for allowed in destinations) for ns in namespaces)
    assert all(any(fnmatchcase(ns, allowed) for allowed in destinations)
               for ns in ("saw-pilot", "openshell-agents", "saw-keycloak"))
    assert not any(fnmatchcase("kube-system", allowed) for allowed in destinations)


def test_rejects_conflicting_image_values_for_duplicate_sandbox_names(tmp_path):
    inputs = upstream_config()
    slots = inputs["openshellWorkspace"]["profiles"]["data-science"]["slots"]
    slots["cuda-dev/notebook"] = slots.pop("cuda-dev/cuda-sandbox")
    result = render_file(tmp_path, [workspace("pilot")], inputs)
    assert result.returncode != 0
    assert "cannot assign different images" in result.stderr


def test_the_pattern_installs_the_collector():
    values = yaml.safe_load((ROOT / "values-prod.yaml").read_text())["clusterGroup"]
    assert values["subscriptions"]["opentelemetry"]["name"] == "opentelemetry-product"
    assert values["applications"]["saw-telemetry"]["path"] == "charts/saw-telemetry"
    collector, = docs_from(helm("template", "saw-telemetry", str(ROOT / "charts/saw-telemetry"), "-n", "openshell-agents"))
    assert collector["metadata"]["name"] == "saw-ocsf"  # Service saw-ocsf-collector
    assert collector["spec"]["config"]["exporters"]["debug"] == {
        "verbosity": "detailed", "sampling_thereafter": 1, "use_internal_logger": False}
    pipelines = collector["spec"]["config"]["service"]["pipelines"]
    for signal in ("logs", "traces"):   # OCSF events and relayed agent traces
        assert pipelines[signal]["receivers"] == ["otlp"] and pipelines[signal]["exporters"] == ["debug"]
    assert collector["spec"]["config"]["receivers"]["otlp"]["protocols"] == {"grpc": {"endpoint": "0.0.0.0:4317"}}


@pytest.mark.parametrize("field", ["gatewayResources", "agentResources"])
@pytest.mark.parametrize("quantity", ["cpu", "memory"])
def test_site_cannot_drop_resource_limits(tmp_path, field, quantity):
    config = upstream_config()
    config["openshellWorkspace"][field] = {"limits": {quantity: None}}
    result = render_file(tmp_path, [workspace("pilot")], config)
    assert result.returncode and f"{field}.limits.{quantity} is required" in result.stderr


def test_gateway_cpu_limit_requires_a_quantity(tmp_path):
    config = upstream_config()
    config["openshellWorkspace"]["gatewayResources"] = {"limits": {"cpu": True}}
    result = render_file(tmp_path, [workspace("pilot")], config)
    assert result.returncode and "gatewayResources.limits.cpu must be a resource quantity" in result.stderr


def test_site_overrides_workspace_resources(tmp_path):
    config = upstream_config()
    config["openshellWorkspace"].update(
        gatewayResources={"requests": {"cpu": "1500m"}, "limits": {"cpu": "2"}},
        agentResources={"limits": {"memory": "3Gi"}},
    )
    docs = docs_from(render_file(tmp_path, [workspace("pilot")], config))
    apps = {d["metadata"]["name"]: d["spec"] for d in by_kind(docs, "Application")}
    gateway = apps["saw-pilot-gateway"]["source"]["helm"]["valuesObject"]
    assert gateway["resources"] == {"requests": {"cpu": "1500m", "memory": "256Mi"},
                                    "limits": {"cpu": "2", "memory": "1Gi"}}
    source = next(s for s in apps["saw-pilot"]["sources"] if s["path"] == "charts/saw-container-workspace")
    bindings = source["helm"]["valuesObject"]["reconciler"]["compiler"]["bindings"]
    assert all(binding["resources"]["limits"] == {"cpu": "2", "memory": "3Gi"} for binding in bindings.values())
