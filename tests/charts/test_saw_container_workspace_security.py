import base64
import copy
import hashlib
import json
import runpy
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml


CHART = Path(__file__).resolve().parents[2] / "charts/saw-container-workspace"
NS = "saw-pilot"
GW = "saw-pilot-gateway"


@pytest.fixture(scope="module")
def companion_command(tmp_path_factory):
    if not shutil.which("helm"):
        pytest.skip("Helm is required")
    from test_saw_users_chart import ROOT, app, docs_from, helm

    parent = docs_from(helm("template", "saw-users", str(ROOT / "charts/saw-users"),
                            "-f", str(ROOT / "overrides/saw-container.yaml"),
                            "--set", "users[0].name=pilot,users[0].values.deployment.mode=container"))
    sources = app(parent, NS)["spec"]["sources"]
    companion = next(s for s in sources if s["path"] == "charts/saw-container-workspace")
    values = tmp_path_factory.mktemp("workspace") / "companion.json"
    values.write_text(json.dumps(companion["helm"]["valuesObject"]))
    return ["helm", "template", NS, str(CHART), "-n", NS, "-f", str(values),
            "--api-versions", "policy.networking.k8s.io/v1alpha1/AdminNetworkPolicy"]


@pytest.fixture(scope="module")
def objects(companion_command):
    result = subprocess.run(companion_command, check=True, capture_output=True, text=True)
    return {(doc["kind"], doc["metadata"]["name"]): doc for doc in yaml.safe_load_all(result.stdout) if doc}


def test_bootstrap_identity_has_only_two_fixed_reads(objects):
    roles = objects["Role", f"{GW}-bootstrap"]["rules"]
    assert roles == [
        {"apiGroups": [""], "resources": ["secrets"], "verbs": ["create"]},
        {"apiGroups": [""], "resources": ["secrets"], "verbs": ["get"],
         "resourceNames": [f"{GW}-{suffix}" for suffix in ("public-ca", "kek")]},
    ]
    pod = objects["Job", f"{GW}-bootstrap"]["spec"]["template"]["spec"]
    assert pod["automountServiceAccountToken"] is False
    issued = next(volume["secret"] for volume in pod["volumes"] if volume["name"] == "issued-ca")
    assert issued == {"secretName": f"{GW}-server-tls", "items": [{"key": "ca.crt", "path": "ca.crt"}]}
    assert not any(kind == "Secret" for kind, _ in objects)


def test_only_gateway_and_relay_reach_the_router(objects):
    routers = {name: doc["spec"] for (kind, name), doc in objects.items()
               if kind == "AdminNetworkPolicy" and name.endswith("router")}
    assert routers.keys() == {f"{GW}-router", f"{GW}-relay-router"}
    labels = {name: spec["subject"]["pods"]["podSelector"]["matchLabels"] for name, spec in routers.items()}
    assert labels == {f"{GW}-router": {"app.kubernetes.io/name": "openshell", "app.kubernetes.io/instance": GW},
                      f"{GW}-relay-router": {"role": "relay"}}
    for spec in routers.values():
        pods = spec["subject"]["pods"]
        assert pods["namespaceSelector"] == {"matchLabels": {"kubernetes.io/metadata.name": NS}}
        # Agents and supervisors carry a boundary role; they never match.
        assert pods["podSelector"]["matchExpressions"] == [
            {"key": "openshell.ai/boundary-role", "operator": "DoesNotExist"}]
        assert spec["egress"] == [{"name": "openshift-router", "action": "Allow", "to": [{"nodes": {}}],
                                   "ports": [{"portNumber": {"protocol": "TCP", "port": 443}}]}]
    # The selectors are safe only while admission keeps both identities reserved.
    reserved = next(v["expression"] for (kind, _), doc in objects.items()
                    if kind == "ValidatingAdmissionPolicy" for v in doc["spec"]["validations"]
                    if v.get("message") == "Platform and private ingress identities are reserved for their owning controllers.")
    assert f"variables.labels['app.kubernetes.io/instance'] != '{GW}' || variables.gateway" in reserved
    assert "variables.labels['role'] != 'relay' || variables.relay" in reserved


def test_operator_signer_is_separate_from_stock_certgen(objects):
    assert not {kind for kind, _ in objects} & {"Issuer", "Certificate", "Secret"}
    job = objects["Job", f"{GW}-pki"]
    assert job["metadata"]["annotations"]["argocd.argoproj.io/hook"] == "Sync"
    def wave(name):
        return int(objects["Job", f"{GW}-{name}"]["metadata"]["annotations"]["argocd.argoproj.io/sync-wave"])

    assert wave("pki") < wave("bootstrap")
    pod = job["spec"]["template"]["spec"]
    assert pod["serviceAccountName"] == f"{GW}-pki"
    assert pod["automountServiceAccountToken"] is False
    assert not pod.get("initContainers")
    volumes = {v["name"]: v for v in pod["volumes"]}
    assert volumes["pki"]["emptyDir"]["medium"] == "Memory"
    sources = volumes["stock"]["projected"]["sources"]
    assert {s["secret"]["name"]: {i["key"] for i in s["secret"]["items"]} for s in sources} == {
        f"{GW}-server-tls": {"ca.crt", "tls.crt"}, f"{GW}-peer-tls": {"ca.crt", "tls.crt"},
        f"{GW}-jwt": {"public.pem", "kid"}}
    assert not any("secret" in v for v in volumes.values())
    [signer] = pod["containers"]
    assert {"name": "stock", "mountPath": "/stock", "readOnly": True} in signer["volumeMounts"]
    names = [f"{GW}-{leaf}" for leaf in ("ca-signing", "client-trust", "reconciler-tls", "public-ca")]
    assert [rule for rule in objects["Role", f"{GW}-pki"]["rules"] if "secrets" in rule["resources"]] == [
        {"apiGroups": [""], "resources": ["secrets"], "verbs": ["create"]},
        {"apiGroups": [""], "resources": ["secrets"], "verbs": ["get"], "resourceNames": names},
    ]
    for actor, suffixes in (("certgen", ["server-tls", "peer-tls", "jwt"]),
                            ("pki", ["ca-signing", "client-trust", "reconciler-tls"])):
        policy = objects["ValidatingAdmissionPolicy", f"{GW}-{actor}-writes"]["spec"]
        assert policy["failurePolicy"] == "Fail"
        assert policy["matchConditions"][0]["expression"] == (
            f'request.userInfo.username == "system:serviceaccount:{NS}:{GW}-{actor}"')
        expression = policy["validations"][0]["expression"]
        assert "request.operation == 'CREATE'" in expression
        assert all(f"'{GW}-{name}'" in expression for name in suffixes)
        if actor == "pki":
            assert "object.immutable" in expression
        else:
            assert all(f"'{GW}-{name}'" not in expression for name in ["ca-signing", "client-trust", "reconciler-tls"])


@pytest.mark.ci_external
@pytest.mark.parametrize("mode,route", [("container", False), ("kata", True)])
def test_pinned_certgen_job_matches_companion_admission(tmp_path, mode, route):
    from openshell_chart import pinned_archive, render_source
    from test_workspace_chart import docs_from, render_file, upstream_config, workspace

    chart = pinned_archive()
    if not chart:
        pytest.skip("Set SAW_UPSTREAM_OPENSHELL_CHART to the pinned archive.")
    config = upstream_config(mode)
    config["openshellWorkspace"]["gatewayRoute"] = route
    apps = {d["metadata"]["name"]: d["spec"] for d in docs_from(
        render_file(tmp_path, [workspace("pilot", mode)], config)) if d["kind"] == "Application"}
    companion = next(source for source in apps[NS]["sources"] if source["path"] == "charts/saw-container-workspace")
    actual = docs_from(render_source(apps[GW]["source"], NS, tmp_path / "gateway.json", chart=chart,
                                    api_versions=["agents.x-k8s.io/v1beta1/Sandbox"]))
    actual += docs_from(render_source(companion, NS, tmp_path / "companion.json", api_versions=[
        "policy.networking.k8s.io/v1alpha1/AdminNetworkPolicy", "admissionregistration.k8s.io/v1/ValidatingAdmissionPolicy"]))
    objects = {(doc["kind"], doc["metadata"]["name"]): doc for doc in actual}
    name = f"{GW}-certgen"
    job = objects["Job", name]
    assert job["metadata"]["annotations"]["helm.sh/hook"] == "pre-install,pre-upgrade"
    assert job["spec"]["activeDeadlineSeconds"] == 300
    pod = job["spec"]["template"]
    assert pod["metadata"]["labels"]["saw.redhat.com/kubernetes-api"] == "allow"
    assert pod["spec"]["serviceAccountName"] == name
    assert not pod["spec"].get("volumes") and not pod["spec"].get("initContainers")
    [container] = pod["spec"]["containers"]
    assert container["command"] == ["/usr/local/bin/openshell-gateway"]
    policy = objects["ValidatingAdmissionPolicy", f"{GW}-sandbox-pods"]["spec"]
    [rule] = [v["expression"] for v in policy["validations"] if v["expression"].startswith("!variables.certgen ||")]
    assert container["image"] in rule
    assert json.dumps(container["args"], separators=(",", ":")) in rule
    assert "kube-api-access-" in rule and "!has(c.envFrom)" in rule
    assert objects["Role", name]["rules"] == [{"apiGroups": [""], "resources": ["secrets"], "verbs": ["get", "create"]}]
    assert objects["RoleBinding", name]["subjects"] == [{"kind": "ServiceAccount", "name": name, "namespace": NS}]
    gateway = objects["StatefulSet", GW]["spec"]["template"]["spec"]
    [listener] = gateway["containers"]
    assert container["image"] == listener["image"]
    env = {item["name"]: item.get("value") for item in listener["env"]}
    assert env["OPENSHELL_TLS_CLIENT_CA"] == "/etc/saw-client-trust/ca.crt"
    assert env["OPENSHELL_PEER_TLS_CA_FILE"] == "/etc/openshell-tls/server/ca.crt"
    assert {"name": "saw-client-trust", "mountPath": "/etc/saw-client-trust", "readOnly": True} in listener["volumeMounts"]
    volumes = {v["name"]: v["secret"] for v in gateway["volumes"] if "secret" in v}
    assert volumes["saw-client-trust"] == {"secretName": f"{GW}-client-trust", "items": [{"key": "ca.crt", "path": "ca.crt"}]}
    assert not {v["secretName"] for v in volumes.values()} & {f"{GW}-ca-signing", f"{GW}-reconciler-tls"}
    identity = next(v["secret"] for v in objects["Deployment", f"{GW}-reconciler"]["spec"]["template"]["spec"]["volumes"]
                    if v["name"] == "identity")
    assert identity["secretName"] == f"{GW}-reconciler-tls"
    assert {i["key"] for i in identity["items"]} == {"ca.crt", "tls.crt", "tls.key"}
    rules = objects["ClusterRole", f"{NS}-{GW}"]["rules"]
    assert [r["verbs"] for r in rules if "nodes" in r["resources"]] == [["list"]]
    assert [r["resourceNames"] for r in rules if "runtimeclasses" in r["resources"]] == (
        [["saw-kata"]] if mode == "kata" else [])


@pytest.mark.parametrize(("suffix", "resources"), [
    ("sandbox-pods", ["pods", "pods/ephemeralcontainers"]),
    ("sandbox-templates", ["sandboxes"]),
])
def test_admission_enforces_ca_only_for_workload_references(objects, suffix, resources):
    name = f"{GW}-{suffix}"
    spec = objects["ValidatingAdmissionPolicy", name]["spec"]
    binding = objects["ValidatingAdmissionPolicyBinding", name]["spec"]
    assert spec["failurePolicy"] == "Fail"
    assert spec["matchConstraints"]["resourceRules"][0]["resources"] == resources
    assert binding["matchResources"]["namespaceSelector"]["matchLabels"]["kubernetes.io/metadata.name"] == NS
    assert binding["validationActions"] == ["Deny"]
    expression = spec["validations"][0]["expression"]
    assert "v.secret.items.size() == 1" in expression
    assert "key == 'ca.crt'" in expression and "path == 'ca.crt'" in expression
    assert f"'{GW}-peer-tls'" in expression
    assert "c.envFrom" in expression and "has(source.secret)" in expression


def test_bootstrap_repeats_without_rotating_and_refuses_changed_ca():
    if not shutil.which("openssl"):
        pytest.skip("OpenSSL is required to exercise the bootstrap key generator")
    module = runpy.run_path(CHART / "files/bootstrap.py")
    secrets = {}
    writes = []

    def call(method, path, body=None):
        if method == "GET":
            return secrets.get(path.rsplit("/", 1)[-1])
        assert method == "POST"
        writes.append(body["metadata"]["name"])
        secrets.setdefault(body["metadata"]["name"], body)
        return None

    module["bootstrap"](call, NS, GW, b"test CA")
    assert writes == [f"{GW}-{name}" for name in ["public-ca", "kek"]]
    module["bootstrap"](call, NS, GW, b"test CA")
    assert len(writes) == 2
    with pytest.raises(module["Failure"], match="CA changed"):
        module["bootstrap"](call, NS, GW, b"new test CA")
    assert len(writes) == 2


def stock_bundle(openssl, directory, sans):
    """Produce the pinned certgen output shape using strict X.509 extensions."""
    for name in ("server", "client", "jwt"):
        (directory / name).mkdir(parents=True, exist_ok=True)
    (directory / "ca.key").write_bytes(openssl("genpkey", "-algorithm", "EC", "-pkeyopt", "ec_paramgen_curve:P-256"))
    (directory / "ca.crt").write_bytes(openssl(
        "req", "-new", "-x509", "-days", "365", "-subj", "/O=openshell/CN=openshell-ca",
        "-addext", "basicConstraints=critical,CA:TRUE", "-addext", "keyUsage=critical,keyCertSign,cRLSign",
        "-key", str(directory / "ca.key"),
    ))
    for role, subject in (("server", "/CN=openshell-server"), ("client", "/CN=openshell-client/OU=openshell-user")):
        key = openssl("genpkey", "-algorithm", "EC", "-pkeyopt", "ec_paramgen_curve:P-256")
        request = openssl("req", "-new", "-key", "/dev/stdin", "-subj", subject, stdin=key)
        extensions = "authorityKeyIdentifier=keyid:always\n"
        if role == "server":
            extensions += "subjectAltName=" + ",".join(f"DNS:{name}" for name in sans) + "\n"
        (directory / "extensions").write_text(extensions)
        certificate = openssl(
            "x509", "-req", "-CA", str(directory / "ca.crt"), "-CAkey", str(directory / "ca.key"),
            "-set_serial", "1" if role == "server" else "2", "-days", "365",
            "-extfile", str(directory / "extensions"), stdin=request,
        )
        (directory / role / "tls.crt").write_bytes(certificate)
        (directory / role / "tls.key").write_bytes(key)
    signing = openssl("genpkey", "-algorithm", "ED25519")
    public = openssl("pkey", "-pubout", stdin=signing)
    der = openssl("pkey", "-pubout", "-outform", "DER", stdin=signing)
    (directory / "jwt/signing.pem").write_bytes(signing)
    (directory / "jwt/public.pem").write_bytes(public)
    (directory / "jwt/kid").write_text(hashlib.sha256(der).hexdigest()[:32])


def test_operator_trust_is_workspace_local_and_only_leaf_renews(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(CHART / "files"))
    pki = runpy.run_path(CHART / "files/pki.py")
    openssl = pki["openssl"]
    stock, work = tmp_path / "stock", tmp_path / "work"
    work.mkdir()
    sans = [f"{GW}.{NS}.svc", f"{GW}.{NS}.svc.cluster.local", "cli.example.test"]
    stock_bundle(openssl, stock, sans)
    for src, dst in (("ca.crt", "peer-ca.crt"), ("client/tls.crt", "peer.crt"), ("server/tls.crt", "server.crt"),
                     ("jwt/kid", "kid"), ("jwt/public.pem", "public.pem")):
        shutil.copyfile(stock / src, stock / dst)
    objects = {}
    writes = []

    def call(method, path, body=None):
        if method == "GET":
            return copy.deepcopy(objects.get(path.rsplit("/", 1)[-1]))
        assert method == "POST"
        name = body["metadata"]["name"]
        assert name not in objects
        writes.append(name)
        objects[name] = copy.deepcopy(body)

    def provision():
        pki["provision"](call, NS, GW, stock, sans, work, project_public_jwt=True)

    def data(suffix):
        return {key: base64.b64decode(value) for key, value in objects[f"{GW}-{suffix}"]["data"].items()}

    issuer = f"{GW}-ca-signing"
    # Missing projected input must not mint an operator CA.
    kid = (stock / "kid").read_bytes()
    (stock / "kid").unlink()
    with pytest.raises(FileNotFoundError):
        provision()
    assert not writes
    (stock / "kid").write_bytes(kid)
    provision()
    server_ca = (stock / "ca.crt").read_bytes()
    root = data("ca-signing")
    operator = data("reconciler-tls")
    assert root["ca.crt"] != server_ca == operator["ca.crt"]
    assert data("client-trust") == {"ca.crt": server_ca + root["ca.crt"]}
    bundle = tmp_path / "client-trust.pem"
    bundle.write_bytes(data("client-trust")["ca.crt"])
    for leaf in (stock / "peer.crt", work / "leaf.crt"):
        openssl("verify", "-x509_strict", "-purpose", "sslclient", "-CAfile", str(bundle), str(leaf))
    with pytest.raises(subprocess.CalledProcessError):
        openssl("verify", "-purpose", "sslserver", "-CAfile", str(bundle), str(work / "leaf.crt"))
    with pytest.raises(pki["Failure"], match="unexpected subject"):
        pki["validate_leaf"](work, server_ca, GW, "reconciler",
                             {"ca.crt": server_ca, "tls.crt": (stock / "peer.crt").read_bytes()})
    other = pki["operator_root"]("saw-other-gateway")
    pki["validate_root"](work, other, "saw-other-gateway")
    foreign = pki["issue_operator"](work, other, "saw-other-gateway", server_ca)
    (work / "foreign.crt").write_bytes(foreign["tls.crt"])
    with pytest.raises(subprocess.CalledProcessError):
        openssl("verify", "-purpose", "sslclient", "-CAfile", str(bundle), str(work / "foreign.crt"))
    openssl("x509", "-noout", "-checkend", str(89 * 86400), stdin=operator["tls.crt"])
    with pytest.raises(subprocess.CalledProcessError):
        openssl("x509", "-noout", "-checkend", str(91 * 86400), stdin=operator["tls.crt"])

    original = copy.deepcopy(objects)
    assert writes == [issuer, f"{GW}-apf-jwt-public", f"{GW}-reconciler-tls", f"{GW}-client-trust"]
    writes.clear()
    provision()
    assert not writes and objects == original
    # Retry after interruption, then perform manual renewal.
    del objects[f"{GW}-client-trust"]
    provision()
    assert objects == original
    del objects[f"{GW}-reconciler-tls"]
    provision()
    assert writes == [f"{GW}-client-trust", f"{GW}-reconciler-tls"]
    assert data("reconciler-tls")["tls.key"] != operator["tls.key"]
    assert all(objects[name] == obj for name, obj in original.items() if not name.endswith("-reconciler-tls"))
    objects[f"{GW}-apf-jwt-public"]["data"]["kid"] = "0" * 32
    with pytest.raises(pki["Failure"], match="APF public identity differs"):
        provision()
    del objects[issuer]
    with pytest.raises(pki["Failure"], match="Missing operator signing root"):
        provision()
    assert issuer not in objects


def test_workspace_keeps_raw_vault_key_and_uses_projected_owner(objects):
    claims = {name for kind, name in objects if kind == "PersistentVolumeClaim"}
    assert claims == {f"{GW}-reconciler-state"} | {
        f"{prefix}-{slot}" for slot in ("cuda", "notebook") for prefix in ("workspace", "saw-gate", "saw-audit")}
    secret = objects["ExternalSecret", "inference"]["spec"]
    assert secret["target"]["name"] == "inference"
    assert secret["data"] == [{"secretKey": "api_key", "remoteRef": {
        "key": "secret/data/hub/saw-pilot/inference", "property": "api_key"}}]
    prep_jobs = [doc for (kind, name), doc in objects.items() if kind == "Job" and name.startswith("gate-")]
    assert len(prep_jobs) == 2
    for prep in prep_jobs:
        assert prep["metadata"]["annotations"] == {
            "argocd.argoproj.io/sync-wave": "2",
            "argocd.argoproj.io/hook": "Sync",
            "argocd.argoproj.io/hook-delete-policy": "BeforeHookCreation,HookFailed",
        }
        assert prep["spec"]["template"]["spec"]["containers"][0]["env"] == [{
            "name": "SAW_OWNER_SUBJECT", "valueFrom": {"configMapKeyRef": {"name": "saw-owner-subject", "key": "subject"}},
        }]
    for name in claims - {f"{GW}-reconciler-state"}:
        claim = objects["PersistentVolumeClaim", name]
        assert claim["metadata"]["annotations"]["argocd.argoproj.io/sync-wave"] == "2"
    assert objects["NetworkPolicy", "default-deny"]["spec"] == {
        "podSelector": {}, "policyTypes": ["Ingress", "Egress"], "ingress": [], "egress": []}


@pytest.mark.parametrize(("setting", "message"), [
    ("workspace.confidential", "confidential workspace requires matching enrollment"),
    ("reconciler.compiler.confidential.installationID", "confidential workspace requires matching enrollment"),
    ("reconciler.confidentialEnrollment.namespaceUID", "confidential workspace requires matching enrollment"),
    ("workspace.auditReceipts", "requires local audit"),
])
def test_unapproved_workspace_modes_fail_closed(companion_command, setting, message):
    rejected = subprocess.run(companion_command + ["--set-string", f"{setting}=true"],
                              capture_output=True, text=True)
    assert rejected.returncode != 0
    assert message in rejected.stderr


def test_explicit_confidential_opt_out_matches_ordinary_workspace(companion_command, objects):
    result = subprocess.run(companion_command + ["--set", "workspace.confidential=false"],
                            capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert {(doc["kind"], doc["metadata"]["name"]): doc for doc in yaml.safe_load_all(result.stdout) if doc} == objects


def test_explicit_confidential_opt_out_cannot_enable_confidential_approval(companion_command):
    result = subprocess.run(companion_command + ["--set", "workspace.confidential=false",
                            "--set-string", "reconciler.confidentialEnrollment.namespaceUID=test"],
                            capture_output=True, text=True)
    assert result.returncode != 0
    assert "confidential workspace requires matching enrollment" in result.stderr
