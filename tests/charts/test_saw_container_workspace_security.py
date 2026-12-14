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


def test_bootstrap_identity_has_only_three_fixed_reads(objects):
    roles = objects["Role", f"{GW}-bootstrap"]["rules"]
    assert roles == [
        {"apiGroups": [""], "resources": ["secrets"], "verbs": ["create"]},
        {"apiGroups": [""], "resources": ["secrets"], "verbs": ["get"],
         "resourceNames": [f"{GW}-{suffix}" for suffix in ("public-ca", "jwt", "kek")]},
    ]
    pod = objects["Job", f"{GW}-bootstrap"]["spec"]["template"]["spec"]
    assert pod["automountServiceAccountToken"] is False
    issued = next(volume["secret"] for volume in pod["volumes"] if volume["name"] == "issued-ca")
    assert issued == {"secretName": f"{GW}-server-tls", "items": [{"key": "ca.crt", "path": "ca.crt"}]}
    assert not any(kind == "Secret" for kind, _ in objects)


def test_certificates_use_same_issuer_and_separate_private_keys(objects):
    issuer = objects["Issuer", f"{GW}-ca-issuer"]["spec"]
    assert issuer["ca"]["secretName"] == f"{GW}-ca-signing"
    ca = objects["Certificate", f"{GW}-ca"]["spec"]
    assert ca["isCA"] is True
    assert ca["privateKey"]["rotationPolicy"] == "Never"
    peer = objects["Certificate", f"{GW}-peer"]["spec"]
    operator = objects["Certificate", f"{GW}-reconciler"]["spec"]
    server = objects["Certificate", f"{GW}-server"]["spec"]
    assert len({peer["secretName"], operator["secretName"], server["secretName"]}) == 3
    assert all(spec["issuerRef"]["name"] == f"{GW}-ca-issuer" for spec in [peer, operator, server])
    assert operator["subject"]["organizationalUnits"] == ["operator"]
    assert "client auth" in operator["usages"]
    assert "server auth" in server["usages"]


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
    assert writes == [f"{GW}-{name}" for name in ["public-ca", "jwt", "kek"]]
    module["bootstrap"](call, NS, GW, b"test CA")
    assert len(writes) == 3
    with pytest.raises(module["Failure"], match="CA changed"):
        module["bootstrap"](call, NS, GW, b"new test CA")
    assert len(writes) == 3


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
