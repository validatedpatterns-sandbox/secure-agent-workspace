"""governance engine switch: the OpenShell governance interceptor or APF.

Check workspace APF inputs, the pinned upstream chart, and gateway registration.
"""
import hashlib
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest
from helm_cache import run_helm
import yaml

ROOT = Path(__file__).resolve().parents[2]
GOV_CHART = ROOT / "charts" / "governance-interceptor"
SAW_CHART = ROOT / "charts" / "openshell-saw"
USERS_CHART = ROOT / "charts" / "saw-users"
HELM = shutil.which("helm")

pytestmark = pytest.mark.skipif(not HELM, reason="helm is not installed")

sys.path.insert(0, str(ROOT / "tests" / "scripts"))
from test_apf_bundle import load_script  # noqa: E402

# crates/openshell-gateway-interceptors/src/routes.rs: the only RPCs a gateway
# lets an interceptor bind to. Anything else stops the gateway at startup.
INTERCEPTABLE = {
    "CreateSandbox", "AttachSandboxProvider", "DetachSandboxProvider", "DeleteSandbox",
    "CreateSshSession", "ExposeService", "DeleteService", "RevokeSshSession",
    "CreateProvider", "ImportProviderProfiles", "UpdateProviderProfiles", "UpdateProvider",
    "ConfigureProviderRefresh", "RotateProviderCredential", "DeleteProviderRefresh",
    "DeleteProvider", "DeleteProviderProfile", "UpdateConfig", "SubmitPolicyAnalysis",
    "ApproveDraftChunk", "RejectDraftChunk", "ApproveAllDraftChunks", "EditDraftChunk",
    "UndoDraftChunk", "ClearDraftChunks",
}


def template(chart, *args, namespace="openshell-agents"):
    return run_helm([HELM, "template", "governance-interceptor", str(chart),
                           "--namespace", namespace, *args], capture_output=True, text=True)


def docs(chart, *args):
    result = template(chart, *args)
    assert result.returncode == 0, result.stderr
    return {(d["kind"], d["metadata"]["name"]): d for d in yaml.safe_load_all(result.stdout) if d}


@pytest.fixture(scope="module")
def apf_chart(tmp_path_factory):
    """The chart with a bundle signed by a throwaway key in files/apf."""
    tmp = tmp_path_factory.mktemp("apf")
    chart = tmp / "governance-interceptor"
    shutil.copytree(GOV_CHART, chart, ignore=shutil.ignore_patterns("files"))
    mod = load_script(tmp / "policy", chart / "files" / "apf", tmp / "keys" / "apf.seed")
    mod.cmd_keygen(type("A", (), {"force": False})())
    mod.cmd_build(type("A", (), {"bump": False})())
    return chart


@pytest.mark.ci_external
def test_interceptor_is_the_default():
    rendered = docs(GOV_CHART)
    assert ("Deployment", "governance-interceptor") in rendered
    assert ("Service", "governance-interceptor") in rendered
    assert not [k for k in rendered if k[0] in ("Application", "ExternalSecret")]
    pod = rendered[("NetworkPolicy", "governance-interceptor")]["spec"]["podSelector"]
    assert pod == {"matchLabels": {"app.kubernetes.io/name": "governance-interceptor"}}


def render_apf(chart, *flags):
    result = template(chart, "--set", "engine=apf", "--set", "apf.workspace=alice",
                      *flags, namespace="saw-alice")
    assert result.returncode == 0, result.stderr
    return {(d["kind"], d["metadata"]["name"]): d for d in yaml.safe_load_all(result.stdout) if d}


@pytest.mark.ci_external
def test_apf_needs_a_signed_bundle(tmp_path):
    chart = tmp_path / "governance-interceptor"
    shutil.copytree(GOV_CHART, chart, ignore=shutil.ignore_patterns("files"))
    result = template(chart, "--set", "engine=apf", "--set", "apf.workspace=alice", namespace="saw-alice")
    assert result.returncode != 0
    assert "make apf-keys apf-bundle" in result.stderr


@pytest.mark.ci_external
def test_unknown_engine_fails():
    result = template(GOV_CHART, "--set", "engine=opa")
    assert result.returncode != 0
    assert "interceptor or apf" in result.stderr


def test_legacy_global_switch_keeps_shared_interceptor(apf_chart):
    rendered = docs(apf_chart, "--set", "global.governance.engine=apf")
    assert ("Deployment", "governance-interceptor") in rendered
    assert not [kind for kind, _ in rendered if kind == "Application"]


def test_apf_workspace_has_pinned_chart_tls_and_separate_secrets(apf_chart):
    rendered = render_apf(apf_chart)
    app = rendered[("Application", "saw-alice-apf-runtime")]["spec"]
    assert app["destination"]["namespace"] == "saw-alice"
    source = app["source"]
    assert source["repoURL"] == "oci://ghcr.io/validatedpatterns-sandbox/charts/apf"
    assert source["path"] == "." and source["targetRevision"].startswith("sha256:")
    values = source["helm"]["valuesObject"]
    service = values["policyService"]
    gateway = values["policyGateway"]
    for component in (gateway, service):
        assert component["image"]["repository"].startswith("validatedpatterns-sandbox/apf-policy-")
        assert component["image"]["digest"].startswith("sha256:")
    assert service["bundle"]["local"]["manifest"] == "bundle/manifest.yaml"
    assert service["signing"]["existingSecret"] == service["http"]["tokenSecret"] == "saw-apf-runtime"
    assert gateway["openshell"]["admission"]["tlsSecret"] == "saw-apf-admission"
    assert gateway["openshell"]["egress"]["tlsSecret"] == "saw-apf-egress"
    assert gateway["openshell"]["egress"]["enabled"]
    assert gateway["extraArgs"] == ["--openshell-compute-driver=podman"]
    assert values["persistence"]["state"]["retain"]
    assert values["persistence"]["audit"]["enabled"]
    assert values["networkPolicy"]["admissionFrom"] == values["networkPolicy"]["egressFrom"]
    assert values["networkPolicy"]["egressFrom"][0]["podSelector"]["matchLabels"]["app.kubernetes.io/instance"] == "alice"
    assert ("ConfigMap", "governance-apf-bundle") in rendered
    assert "apf-dev.pub" in rendered[("ConfigMap", "governance-apf-trust")]["data"]
    secrets = {name: value for (kind, name), value in rendered.items() if kind == "ExternalSecret"}
    assert set(secrets) == {"saw-apf-runtime", "saw-apf-egress", "saw-apf-admission"}
    assert {entry["remoteRef"]["key"] for eso in secrets.values() for entry in eso["spec"]["data"]} == {
        "secret/data/hub/saw-alice/apf-runtime"
    }
    assert ("Deployment", "governance-interceptor") not in rendered


@pytest.mark.parametrize("mode", ["container", "kata"])
def test_apf_workspace_values_fence_kubernetes_gateway_and_supervisor_peers(apf_chart, mode):
    rendered = render_apf(apf_chart, "--set", f"apf.runtimeMode={mode}")
    values = rendered[("Application", "saw-alice-apf-runtime")]["spec"]["source"]["helm"]["valuesObject"]
    assert values["policyGateway"]["extraArgs"] == ["--openshell-compute-driver=kubernetes"]
    gateway = {"podSelector": {"matchLabels": {"app.kubernetes.io/name": "openshell",
                                            "app.kubernetes.io/instance": "saw-alice-gateway"}}}
    supervisor = {"podSelector": {"matchLabels": {"openshell.ai/boundary-role": "supervisor",
                                               "openshell.ai/gateway-id": "saw-alice-gateway"}}}
    assert values["networkPolicy"] == {"enabled": True, "admissionFrom": [gateway],
                                       "egressFrom": [gateway, supervisor]}


def test_apf_compute_driver_cannot_override_runtime_mode(apf_chart):
    result = template(apf_chart, "--set", "engine=apf", "--set", "apf.workspace=alice",
                      "--set", "apf.runtimeMode=kata", "--set",
                      "apf.values.policyGateway.extraArgs[0]=--openshell-compute-driver=podman",
                      namespace="saw-alice")
    assert result.returncode != 0
    assert "compute driver comes from the workspace runtime" in result.stderr


def test_vm_user_selects_apf_through_governance_engine():
    result = template(USERS_CHART, "--set", "users[0].name=alice", "--set", "users[1].name=bob",
                      "--set", "users[0].values.governance.engine=apf", "--set-string",
                      "users[0].values.governance.apf.caBundle=public-ca")
    assert result.returncode == 0, result.stderr
    apps = {doc["metadata"]["name"]: doc for doc in yaml.safe_load_all(result.stdout)
            if doc and doc["kind"] == "Application"}
    assert "saw-alice-apf" in apps and "saw-bob-apf" not in apps
    parameters = yaml.safe_load(apps["saw-alice"]["spec"]["source"]["helm"]["values"])
    assert parameters["governance"] == {"engine": "apf", "apf": {"caBundle": "public-ca"}}


@pytest.mark.parametrize("mode", ["container", "kata"])
def test_kubernetes_user_cannot_select_apf_with_the_vm_gateway_image(mode):
    apf_values = yaml.safe_load((GOV_CHART / "values.yaml").read_text())["apf"]["values"]
    vm_digest = apf_values["policyGateway"]["image"]["digest"]
    result = template(USERS_CHART, "-f", str(ROOT / "overrides/saw-container.yaml"),
                      "--set-string", f"openshellWorkspace.apf.gatewayImageDigest={vm_digest}",
                      "--set", "users[0].name=alice", "--set", f"users[0].values.deployment.mode={mode}",
                      "--set", "users[0].values.governance.engine=apf")
    assert result.returncode != 0
    assert "APF require an APF gateway image" in result.stderr


def test_workspace_with_shared_interceptor_publishes_the_public_identity(tmp_path):
    rendered = docs(USERS_CHART, "-f", str(ROOT / "overrides/saw-container.yaml"),
                    "--set", "users[0].name=alice", "--set", "users[0].values.deployment.mode=container")
    sources = rendered[("Application", "saw-alice")]["spec"]["sources"]
    companion = next(source["helm"]["valuesObject"] for source in sources
                     if source["path"] == "charts/saw-container-workspace")
    assert "apfImages" not in companion
    values = tmp_path / "companion.yaml"
    values.write_text(yaml.safe_dump(companion))
    result = template(ROOT / "charts/saw-container-workspace", "-f", str(values),
                      "--api-versions", "policy.networking.k8s.io/v1alpha1/AdminNetworkPolicy", namespace="saw-alice")
    assert result.returncode == 0, result.stderr
    objects = {(item["kind"], item["metadata"]["name"]): item
               for item in yaml.safe_load_all(result.stdout) if item}
    gateway_name = "saw-alice-gateway"
    pki_name = f"{gateway_name}-pki"
    role = objects["Role", pki_name]
    [read_public] = [rule for rule in role["rules"] if rule["resources"] == ["configmaps"] and rule["verbs"] == ["get"]]
    assert read_public["resourceNames"] == ["saw-alice-gateway-apf-jwt-public"]
    [signer] = objects["Job", pki_name]["spec"]["template"]["spec"]["containers"]
    assert signer["env"] == [
        {"name": "PYTHONDONTWRITEBYTECODE", "value": "1"},
        {"name": "SAW_PROJECT_APF_PUBLIC_JWT", "value": "true"},
    ]
    pod_policy = objects["ValidatingAdmissionPolicy", f"{gateway_name}-sandbox-pods"]
    [pki_validation] = [rule["expression"] for rule in pod_policy["spec"]["validations"]
                        if rule["expression"].startswith("!variables.pki ||")]
    assert "!has(c.envFrom) && c.env.size() == 2" in pki_validation
    assert "!has(c.env[0].valueFrom) && c.env[0].name == 'PYTHONDONTWRITEBYTECODE' && c.env[0].value == '1'" in pki_validation
    assert "!has(c.env[1].valueFrom) && c.env[1].name == 'SAW_PROJECT_APF_PUBLIC_JWT' && c.env[1].value == 'true'" in pki_validation
    gateway = rendered[("Application", "saw-alice-gateway")]["spec"]["source"]["helm"]["valuesObject"]
    [interceptor] = gateway["gatewayConfig"]["openshell.gateway.interceptors"]
    assert interceptor["name"] == "governance"
    assert all(source["path"] != "charts/governance-interceptor" for source in sources)
    assert not any(source.startswith("oci://ghcr.io") for source in rendered[("AppProject", "saw-upstream")]["spec"]["sourceRepos"])


@pytest.fixture(scope="module")
def kubernetes_apf_chart(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("kubernetes-apf")
    chart = tmp / "governance-interceptor"
    shutil.copytree(GOV_CHART, chart, ignore=shutil.ignore_patterns("files"))
    bundle = load_script(tmp / "policy", chart / "files" / "apf", tmp / "keys" / "apf.seed")
    bundle.cmd_keygen(type("A", (), {"force": False})())
    bundle.cmd_build(type("A", (), {"bump": False, "include_kubernetes": True})())
    return chart


@pytest.mark.parametrize("mode", ["container", "kata"])
def test_upstream_apf_uses_the_existing_companion_application(tmp_path, kubernetes_apf_chart, mode):
    bundle = kubernetes_apf_chart / "files/apf/bundle.tar.gz"
    bundle_hash = hashlib.sha256(bundle.read_bytes()).hexdigest()
    ca = "-----BEGIN CERTIFICATE-----\nY2E=\n-----END CERTIFICATE-----\n"
    values = tmp_path / "values.yaml"
    values.write_text(yaml.safe_dump({
        "users": [{"name": "alice", "values": {"deployment": {"mode": mode}, "governance": {
            "engine": "apf", "apf": {"caBundle": ca}}}}],
        "openshellWorkspace": {"apf": {"policyBundleSHA256": bundle_hash}},
    }))
    rendered = docs(USERS_CHART, "-f", str(ROOT / "overrides/saw-container.yaml"), "-f", str(values))
    applications = {name: item["spec"] for (kind, name), item in rendered.items() if kind == "Application"}
    assert set(applications) == {"saw-alice", "saw-alice-gateway", "saw-alice-bom"}
    gateway = applications["saw-alice-gateway"]["source"]["helm"]["valuesObject"]
    config = gateway["gatewayConfig"]
    assert {"name": "saw-apf-ca", "configMap": {"name": "saw-apf-listener-ca"}} in gateway["server"]["extraVolumes"]
    assert {"name": "saw-apf-ca", "mountPath": "/etc/apf-ca", "readOnly": True} in gateway["server"]["extraVolumeMounts"]
    [admission] = config["openshell.gateway.interceptors"]
    [middleware] = config["openshell.supervisor.middleware"]
    assert admission["grpc_endpoint"] == "https://saw-apf.saw-alice.svc.cluster.local:18081"
    assert admission["failure_policy"] == "fail_closed" and admission["binding_policy"] == "dynamic"
    assert admission["audience"] == "urn:openshell:extension:interceptor:saw-alice-gateway"
    assert middleware["grpc_endpoint"] == "https://saw-apf.saw-alice.svc.cluster.local:9099"
    assert middleware["audience"] == "urn:openshell:extension:middleware:saw-alice-gateway"
    assert {admission["tls_ca_cert_path"], middleware["tls_ca_cert_path"]} == {"/etc/apf-ca/ca.crt"}
    sources = {item["helm"]["releaseName"]: item for item in applications["saw-alice"]["sources"]}
    apf_runtime = sources["saw-apf"]
    assert apf_runtime["repoURL"] == "oci://ghcr.io/validatedpatterns-sandbox/charts/apf"
    assert apf_runtime["targetRevision"].startswith("sha256:") and apf_runtime["path"] == "."
    assert apf_runtime["repoURL"] in rendered[("AppProject", "saw-upstream")]["spec"]["sourceRepos"]
    chart_values = yaml.safe_load((USERS_CHART / "values.yaml").read_text())
    published_digest = chart_values["openshellWorkspace"]["apf"]["gatewayImageDigest"]
    assert apf_runtime["helm"]["valuesObject"]["policyGateway"]["image"]["digest"] == published_digest
    assert apf_runtime["helm"]["valuesObject"]["policyGateway"]["extraArgs"] == ["--openshell-compute-driver=kubernetes"]
    values.write_text(yaml.safe_dump(sources["saw-apf-inputs"]["helm"]["valuesObject"]))
    inputs = render_apf(kubernetes_apf_chart, "-f", str(values))
    assert not any(kind == "Application" for kind, _ in inputs)
    assert {name for kind, name in inputs if kind == "ExternalSecret"} == {
        "saw-apf-runtime", "saw-apf-admission", "saw-apf-egress"}
    invalid = template(kubernetes_apf_chart, "-f", str(values), "--set-string",
                       "apf.expectedBundleSHA256=" + "0" * 64, namespace="saw-alice")
    assert invalid.returncode and "pinned bundle hash" in invalid.stderr
    companion = sources["saw-alice"]["helm"]["valuesObject"]
    assert "governanceNamespace" not in companion["network"]
    assert companion["trustConfigMaps"]["saw-apf-listener-ca"] == {"ca.crt": ca}
    apf_peer = {"matchLabels": {"app.kubernetes.io/name": "apf", "app.kubernetes.io/instance": "saw-apf"}}
    [middleware_peer] = [rule for rule in sources["saw-alice-gateway"]["helm"]["valuesObject"]["network"]["egress"]
                         if rule["name"] == "apf-middleware"]
    assert middleware_peer["ports"] == [{"portNumber": {"protocol": "TCP", "port": 9099}}]
    assert middleware_peer["to"] == [{"pods": {"namespaceSelector": {"matchLabels": {
        "kubernetes.io/metadata.name": "saw-alice"}}, "podSelector": apf_peer}}]
    values.write_text(yaml.safe_dump(companion))
    companion_chart = ROOT / "charts/saw-container-workspace"
    output = template(companion_chart, "-f", str(values), "--api-versions",
                      "policy.networking.k8s.io/v1alpha1/AdminNetworkPolicy", namespace="saw-alice")
    assert output.returncode == 0, output.stderr
    companion_docs = [item for item in yaml.safe_load_all(output.stdout) if item]
    connectivity = next(item for item in companion_docs if item["kind"] == "NetworkPolicy"
                        and item["metadata"]["name"] == "saw-alice-gateway-gateway-connectivity")
    assert connectivity["spec"]["podSelector"] == {"matchLabels": {
        "app.kubernetes.io/name": "openshell", "app.kubernetes.io/instance": "saw-alice-gateway"}}
    [apf_egress] = [rule for rule in connectivity["spec"]["egress"] if {"podSelector": apf_peer} in rule["to"]]
    assert apf_egress == {"to": [{"podSelector": apf_peer}],
                          "ports": [{"protocol": "TCP", "port": 18081}, {"protocol": "TCP", "port": 9099}]}
    projection = next(item for item in companion_docs if
                      item["kind"] == "ValidatingAdmissionPolicy" and item["metadata"]["name"].endswith("-apf-jwt-public"))
    rule, = projection["spec"]["validations"]
    assert "object.data.size() == 2" in rule["expression"]
    assert "signing.pem" not in rule["expression"]


def test_apf_workspace_rejects_another_namespace_or_vault_path(apf_chart):
    result = template(apf_chart, "--set", "engine=apf", "--set", "apf.workspace=alice")
    assert result.returncode != 0 and "namespace saw-" in result.stderr
    result = template(apf_chart, "--set", "engine=apf", "--set", "apf.workspace=alice",
                      "--set", "apf.externalSecrets.vaultPrefix=secret/data/hub/saw-bob",
                      namespace="saw-alice")
    assert result.returncode != 0 and "exact workspace Vault prefix" in result.stderr


def test_quickstart_leaves_out_argo_and_vault(apf_chart):
    rendered = render_apf(apf_chart, "--set", "apf.application.enabled=false",
                          "--set", "apf.externalSecrets.enabled=false")
    assert not [k for k in rendered if k[0] in ("Application", "ExternalSecret")]
    assert ("ConfigMap", "governance-apf-bundle") in rendered


# -- the gateway side (openshell-saw) -----------------------------------------------

def gateway_toml_text(*args):
    result = run_helm([HELM, "template", "saw-test", str(SAW_CHART), "--namespace", "saw-alice",
                             "--set", "sandboxName=saw-test",
                             "-f", str(ROOT / "tests/fixtures/credential-proxy-values.yaml"), *args],
                            capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    for doc in yaml.safe_load_all(result.stdout):
        if doc and doc["kind"] == "ConfigMap" and "gateway.toml" in doc.get("data", {}):
            return doc["data"]["gateway.toml"]
    raise AssertionError("no gateway.toml")


def gateway_toml(*args):
    return tomllib.loads(gateway_toml_text(*args))


GOLDEN = Path(__file__).resolve().parent / "golden"


@pytest.mark.ci_external
@pytest.mark.parametrize("golden,args", [
    ("gateway-interceptor.toml", ()),
    ("gateway-interceptor-direct.toml", ("--set", "credentialProxy.enabled=false")),
    ("gateway-interceptor-oidc.toml", ("--set", "oidc.issuerUrl=https://kc.example.com/realms/openshell")),
])
def test_interceptor_engine_gateway_toml_is_byte_identical(golden, args):
    """Keep the gateway settings stable apart from intentional gate mounts."""
    assert gateway_toml_text(*args) == (GOLDEN / golden).read_text()


def bindings(interceptor):
    return {b["rpc"].removeprefix("openshell.v1.OpenShell/"): b["phases"] for b in interceptor["bindings"]}


@pytest.mark.ci_external
def test_interceptor_engine_keeps_its_four_bindings():
    [gov] = gateway_toml()["openshell"]["gateway"]["interceptors"]
    assert gov["binding_policy"] == "allowlist"
    assert bindings(gov) == {"CreateSandbox": ["modify_operation", "validate"],
                             "CreateProvider": ["validate"], "UpdateConfig": ["validate"],
                             "SubmitPolicyAnalysis": ["validate"]}


APF_FLAGS = (
    "--namespace", "saw-saw-test",
    "--set", "governance.engine=apf", "--set", "networkPolicy.enabled=true",
    "--set", "credentialProxy.enabled=false",
    "--set-string", "governance.apf.caBundle=-----BEGIN CERTIFICATE-----fixture",
)


@pytest.mark.ci_external
def test_apf_registers_both_authenticated_extensions():
    conf = gateway_toml(*APF_FLAGS)["openshell"]
    gateway = conf["gateway"]
    [admission] = gateway["interceptors"]
    [egress] = conf["supervisor"]["middleware"]
    assert admission["binding_policy"] == "dynamic"
    assert admission["failure_policy"] == "fail_closed"
    assert gateway["provider_profile_sources"] == [{"type": "interceptor", "name": admission["name"]}]
    assert admission["grpc_endpoint"] == "https://saw-apf.saw-saw-test.svc.cluster.local:18081"
    assert egress["grpc_endpoint"] == "https://saw-apf.saw-saw-test.svc.cluster.local:9099"
    assert egress["name"] == "apf-content-policy"
    assert admission["audience"] == "urn:openshell:extension:interceptor:saw-test"
    assert egress["audience"] == "urn:openshell:extension:middleware:saw-test"
    for listener in (admission, egress):
        assert not listener.get("allow_insecure_transport")
        assert listener["tls_ca_cert_path"] == "/etc/openshell/saw-apf-ca.pem"
    assert conf["drivers"]["podman"]["allow_driver_config"]


def test_the_apf_bundle_admits_the_mounts_the_installer_makes():
    """Each installer combination matches exactly one signed allowlist entry."""
    import importlib.util
    import json
    from types import SimpleNamespace
    spec = importlib.util.spec_from_file_location(
        "apply_bom_for_apf", ROOT / "charts" / "openshell-saw" / "files" / "installer" / "apply_bom.py")
    ab = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ab)
    rule = load_script_rule()
    for kind, ref, count in (("nemoclaw", {}, 2), ("openclaw", {"name": "demo"}, 3)):
        ws = SimpleNamespace(name="default")
        sb = SimpleNamespace(name="notebook", type=kind, harness_ref=ref)
        request = json.loads(ab.sandbox_mounts_json(ws, sb))
        matches = [entry for entry in rule["allowed"] if entry["max_mounts"] == count]
        assert len(matches) == 1
        entry, = matches
        assert list(request) == entry["drivers"] == ["podman"]
        assert entry["require_role"] == "openshell-admin"
        mounts = request["podman"]["mounts"]
        assert len(mounts) == count
        for mount, allowed in zip(mounts, entry["mounts"]):
            assert set(mount) == {"type", "source", "target", "read_only"}
            assert mount["type"] == allowed["type"] == "volume"
            assert mount["source"].startswith(allowed["source_prefix"])
            assert mount["target"] == allowed["target"]
            assert mount["read_only"] is allowed["read_only"]
    assert ab.sandbox_mounts(SimpleNamespace(name="default"),
                             SimpleNamespace(name="toolbox", type="generic", harness_ref={})) == []
    assert rule["deny_templates"] is True


def load_script_rule():
    import importlib.util
    spec = importlib.util.spec_from_file_location("apf_bundle_rule", ROOT / "scripts" / "apf-bundle.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.AGENT_DRIVER_CONFIG


@pytest.mark.ci_external
def test_interceptor_engine_keeps_agent_driver_config():
    gateway = gateway_toml()["openshell"]["drivers"]["podman"]
    assert gateway["allow_driver_config"] is True


@pytest.mark.ci_external
def test_unknown_engine_fails_in_openshell_saw():
    result = run_helm([HELM, "template", "saw-test", str(SAW_CHART), "--set", "sandboxName=x",
                             "--set", "governance.engine=opa",
                             "-f", str(ROOT / "tests/fixtures/credential-proxy-values.yaml")], capture_output=True, text=True)
    assert result.returncode != 0
    assert "governance.engine" in result.stderr


# -- the committed bundle ---------------------------------------------------------------

def test_committed_bundle_is_signed_and_current():
    """Only once someone has signed a bundle. With the pattern on apf, a
    governance-policy change must come with a re-signed bundle."""
    bundle = GOV_CHART / "files" / "apf" / "bundle.tar.gz"
    if not bundle.exists():
        pytest.skip("no APF bundle committed yet (make apf-keys apf-bundle)")
    mod = load_script()
    assert mod.verify() == []
    assert mod.history_problems() == []      # no revert to an older signed revision
