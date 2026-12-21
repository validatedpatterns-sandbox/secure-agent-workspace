import hashlib
import json

import pytest
import yaml

from test_saw_users_chart import ROOT, by_kind, docs_from, helm


@pytest.mark.parametrize("mode", ["container", "kata"])
def test_one_user_entry_renders_the_workspace_without_owner_admission(mode):
    docs = docs_from(helm(
        "template", "saw-users", str(ROOT / "charts/saw-users"),
        "-f", str(ROOT / "overrides/saw-container.yaml"),
        "--set", "users[0].name=alice",
        "--set", f"users[0].values.deployment.mode={mode}",
        "--set", "users[1].name=bob",
    ))

    namespaces = {resource["metadata"]["name"]: resource for resource in by_kind(docs, "Namespace")}
    assert set(namespaces) == {"saw-alice", "saw-bob"}
    namespace = namespaces["saw-alice"]["metadata"]
    assert namespace["labels"]["saw.redhat.com/workspace-intake"] == "git"
    assert namespace["labels"]["saw.redhat.com/workspace-mode"] == mode
    assert namespace["annotations"]["argocd.argoproj.io/sync-options"] == "PruneLast=true"
    applications = {resource["metadata"]["name"]: resource for resource in by_kind(docs, "Application")}
    assert set(applications) == {"saw-alice", "saw-alice-bom", "saw-alice-gateway",
                                  "saw-bob", "saw-bob-bom", "saw-bob-secrets"}
    assert applications["saw-bob"]["spec"]["source"]["path"] == "charts/openshell-saw"
    for name in ("saw-alice", "saw-alice-bom", "saw-alice-gateway"):
        assert applications[name]["metadata"]["finalizers"] == ["resources-finalizer.argocd.argoproj.io"]
        assert applications[name]["spec"]["destination"]["namespace"] == "saw-alice"
    source = applications["saw-alice-gateway"]["spec"]["source"]
    assert source["repoURL"] == "oci://quay.io/ai-openshell/charts/openshell"
    assert source["targetRevision"].startswith("sha256:")
    server = source["helm"]["valuesObject"]["server"]
    assert server["oidc"]["issuer"] == "https://openshell-keycloak-ingress-saw-keycloak.apps.example.com/realms/openshell"
    assert server.get("defaultRuntimeClassName", "") == ("saw-kata" if mode == "kata" else "")
    assert by_kind(docs, "ApplicationSet") == []
    assert all(not obj["metadata"]["name"].startswith("saw-claim-") for obj in by_kind(docs, "ConfigMap"))
    assert all(obj["metadata"]["name"] != "saw-users-awaiting-owner" for obj in by_kind(docs, "ConfigMap"))
    if mode == "kata":
        values = yaml.safe_load((ROOT / "charts/saw-kata/values.yaml").read_text())["runtimeClass"]
        placement = {"handler": values["handler"], "overhead": values["overhead"],
                     "scheduling": {"nodeSelector": values["nodeSelector"]}}
        digest = hashlib.sha256(json.dumps(placement, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        companion = applications["saw-alice"]["spec"]["sources"][0]["helm"]["valuesObject"]
        assert companion["reconciler"]["compiler"]["workloadRuntimeClassDigest"] == digest
