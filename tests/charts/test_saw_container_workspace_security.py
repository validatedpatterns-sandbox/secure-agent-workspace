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
def objects():
    if not shutil.which("helm"):
        pytest.skip("Helm is required")
    result = subprocess.run(["helm", "template", NS, str(CHART), "-n", NS], check=True,
                            capture_output=True, text=True)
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


def test_stock_certgen_has_no_api_token_and_signer_has_fixed_names(objects):
    assert not {kind for kind, _ in objects} & {"Issuer", "Certificate", "Secret"}
    job = objects["Job", f"{GW}-pki"]
    assert job["metadata"]["annotations"]["argocd.argoproj.io/hook"] == "Sync"
    assert int(job["metadata"]["annotations"]["argocd.argoproj.io/sync-wave"]) < int(
        objects["Job", f"{GW}-bootstrap"]["metadata"]["annotations"]["argocd.argoproj.io/sync-wave"])
    pod = job["spec"]["template"]["spec"]
    assert pod["serviceAccountName"] == f"{GW}-pki"
    assert pod["automountServiceAccountToken"] is False
    certgen, = pod["initContainers"]
    assert certgen["command"] == ["/usr/local/bin/openshell-gateway"]
    assert certgen["args"] == [
        "generate-certs", "--output-dir=/pki/certgen", *(
            f"--server-san={name}" for name in (GW, f"{GW}.{NS}", f"{GW}.{NS}.svc", f"{GW}.{NS}.svc.cluster.local")
        )
    ]
    assert certgen["volumeMounts"] == [{"name": "pki", "mountPath": "/pki"}]
    assert next(v["emptyDir"]["medium"] for v in pod["volumes"] if v["name"] == "pki") == "Memory"
    assert not any("secret" in v for v in pod["volumes"])
    names = [f"{GW}-{leaf}" for leaf in ("pki-seed", "ca-signing", "server-tls", "peer-tls",
                                       "reconciler-tls", "jwt", "public-ca")]
    assert objects["Role", f"{GW}-pki"]["rules"] == [
        {"apiGroups": [""], "resources": ["secrets"], "verbs": ["create"]},
        {"apiGroups": [""], "resources": ["secrets"], "verbs": ["get"], "resourceNames": names},
        {"apiGroups": [""], "resources": ["secrets"], "verbs": ["delete"], "resourceNames": names[:1]},
    ]
    policy = objects["ValidatingAdmissionPolicy", f"{GW}-pki-writes"]["spec"]
    assert policy["failurePolicy"] == "Fail"
    rule, = policy["matchConstraints"]["resourceRules"]
    assert rule["resources"] == ["secrets"]
    assert {"CREATE", "DELETE"} <= set(rule["operations"])
    expression = policy["validations"][0]["expression"]
    assert f"request.operation == 'DELETE' && oldObject.metadata.name == '{GW}-pki-seed'" in expression
    assert "request.operation == 'CREATE' && has(object.immutable)" in expression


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


def test_pki_recovers_first_stock_seed_and_renews_only_operator(tmp_path, monkeypatch):
    if not shutil.which("openssl"):
        pytest.skip("OpenSSL is required to exercise workspace PKI")
    monkeypatch.syspath_prepend(str(CHART / "files"))
    pki = runpy.run_path(CHART / "files/pki.py")
    openssl = pki["openssl"]
    issued = tmp_path / "issued"
    candidate = tmp_path / "next"
    work = tmp_path / "work"
    work.mkdir()
    sans = [f"{GW}.{NS}.svc", f"{GW}.{NS}.svc.cluster.local", "cli.example.test"]
    stock_bundle(openssl, issued, sans)
    stock_bundle(openssl, candidate, sans)
    objects = {}
    writes = []
    fail_jwt_once = True
    race_seed_once = True

    def call(method, path, body=None):
        nonlocal fail_jwt_once, race_seed_once
        name = path.rsplit("/", 1)[-1]
        if method == "GET":
            return copy.deepcopy(objects.get(name))
        if method == "POST":
            name = body["metadata"]["name"]
            if name == f"{GW}-jwt" and fail_jwt_once:
                fail_jwt_once = False
                raise OSError("interrupted after creating the TLS leaves")
            if name in objects:
                return None
            writes.append((method, name))
            meta = body["metadata"]
            meta["uid"] = f"uuid-{len(writes)}"
            meta["resourceVersion"] = str(len(writes))
            if name.endswith("-pki-seed") and race_seed_once:
                # Another Job won the atomic POST with this validated seed.
                race_seed_once = False
                objects[name] = copy.deepcopy(body)
                return None
            objects[name] = copy.deepcopy(body)
            return objects[name]
        assert method == "DELETE" and name == f"{GW}-pki-seed"
        assert body["preconditions"] == {key: objects[name]["metadata"][key] for key in ("uid", "resourceVersion")}
        writes.append((method, name))
        del objects[name]

    def provision(material):
        pki["provision"](call, NS, GW, material, sans, work)

    def data(suffix):
        return {key: base64.b64decode(value) for key, value in objects[f"{GW}-{suffix}"]["data"].items()}

    with pytest.raises(OSError, match="interrupted"):
        provision(issued)
    assert f"{GW}-pki-seed" in objects
    provision(candidate)
    assert f"{GW}-pki-seed" not in objects
    root = data("ca-signing")
    assert root["ca.crt"] == (issued / "ca.crt").read_bytes()
    assert (issued / "ca.crt").read_bytes() != (candidate / "ca.crt").read_bytes()
    peer = data("peer-tls")
    server = data("server-tls")
    operator = data("reconciler-tls")
    assert server["tls.crt"] == (issued / "server/tls.crt").read_bytes()
    assert peer["tls.crt"] == (issued / "client/tls.crt").read_bytes()
    assert data("jwt") == {key: (issued / "jwt" / key).read_bytes() for key in ("signing.pem", "public.pem", "kid")}
    assert {leaf["ca.crt"] for leaf in (peer, server, operator)} == {root["ca.crt"]}
    assert len({leaf["tls.key"] for leaf in (peer, server, operator)}) == 3
    openssl("x509", "-noout", "-checkend", str(89 * 86400), stdin=operator["tls.crt"])
    with pytest.raises(subprocess.CalledProcessError):
        openssl("x509", "-noout", "-checkend", str(91 * 86400), stdin=operator["tls.crt"])
    with pytest.raises(pki["Failure"], match="unexpected subject"):
        pki["validate_leaf"](work, root, GW, "reconciler", peer)

    restored = copy.deepcopy(objects)
    write_count = len(writes)
    provision(candidate)
    assert len(writes) == write_count
    assert objects == restored
    public_identity = f"{GW}-apf-jwt-public"
    assert public_identity not in objects
    pki["provision"](call, NS, GW, candidate, sans, work, project_public_jwt=True)
    assert writes[write_count:] == [("POST", public_identity)]
    projected = objects[public_identity]
    assert projected["kind"] == "ConfigMap" and projected["immutable"]
    assert projected["data"] == {key: data("jwt")[key].decode() for key in ("kid", "public.pem")}
    pki["provision"](call, NS, GW, candidate, sans, work, project_public_jwt=True)
    assert writes[write_count:] == [("POST", public_identity)]
    projected["data"]["kid"] = "0" * 32
    with pytest.raises(pki["Failure"], match="APF public identity differs"):
        pki["provision"](call, NS, GW, candidate, sans, work, project_public_jwt=True)
    write_count = len(writes)
    del objects[f"{GW}-reconciler-tls"]
    provision(candidate)
    assert writes[write_count:] == [("POST", f"{GW}-reconciler-tls")]
    assert data("reconciler-tls")["tls.key"] != operator["tls.key"]
    assert all(objects[name] == original for name, original in restored.items() if not name.endswith("-reconciler-tls"))
    del objects[f"{GW}-peer-tls"]
    with pytest.raises(pki["Failure"], match="Restore it from the workspace backup"):
        provision(candidate)


def test_opt_in_workspace_keeps_raw_vault_key_and_uses_projected_owner(tmp_path):
    if not shutil.which("helm"):
        pytest.skip("Helm is required")
    values = Path(__file__).resolve().parents[1] / "fixtures/upstream-openshell-companion-values.yaml"
    command = ["helm", "template", NS, str(CHART), "-n", NS,
               "--api-versions", "policy.networking.k8s.io/v1alpha1/AdminNetworkPolicy", "-f", str(values)]
    result = subprocess.run(command, check=True, capture_output=True, text=True)
    by_kind = {}
    for doc in yaml.safe_load_all(result.stdout):
        if doc:
            by_kind.setdefault(doc["kind"], []).append(doc)
    claims = {doc["metadata"]["name"] for doc in by_kind["PersistentVolumeClaim"]}
    assert claims == {"workspace-openclaw", "saw-gate-openclaw", "saw-audit-openclaw"}
    secret = by_kind["ExternalSecret"][0]["spec"]
    assert secret["target"]["name"] == "inference"
    assert secret["data"] == [{"secretKey": "api-key", "remoteRef": {
        "key": "secret/data/hub/saw-pilot/inference", "property": "api-key"}}]
    prep = next(doc for doc in by_kind["Job"] if doc["metadata"]["name"].startswith("saw-gate-preparation-"))
    prep_wave = prep["metadata"]["annotations"]["argocd.argoproj.io/sync-wave"]
    assert prep_wave == "2"
    assert all(doc["metadata"]["annotations"]["argocd.argoproj.io/sync-wave"] == prep_wave
               for doc in by_kind["PersistentVolumeClaim"])
    assert prep["spec"]["template"]["spec"]["containers"][0]["env"] == [{
        "name": "SAW_OWNER_SUBJECT", "valueFrom": {"configMapKeyRef": {"name": "saw-owner-subject", "key": "subject"}},
    }]
    policy = next(doc for doc in by_kind["NetworkPolicy"] if doc["metadata"]["name"] == "default-deny")
    assert policy["spec"] == {"podSelector": {}, "policyTypes": ["Ingress", "Egress"], "ingress": [], "egress": []}
    for setting in ("confidential", "auditReceipts"):
        rejected = subprocess.run(command + ["--set", f"workspace.{setting}=true"],
                                  capture_output=True, text=True)
        assert rejected.returncode != 0
        assert "ordinary runtime and local audit" in rejected.stderr
import base64
import copy
import hashlib
