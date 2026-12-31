import json

import pytest
from types import SimpleNamespace

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from scripts.ci import pattern_e2e, release_e2e


SHA = "a" * 40


def runner(monkeypatch, tmp_path, *, install_attempted=False):
    variables = {
        "CI_HEAD_SHA": SHA,
        "GITHUB_RUN_ID": "123",
        "GITHUB_RUN_ATTEMPT": "2",
        "CI_RUN_URL": "https://example.invalid/run/123",
        "GITHUB_REPOSITORY": "example/repo",
        "CI_TARGET_BRANCH": "ci/pattern-e2e/123-2",
        "CI_TARGET_LABEL": "PR #42",
        "CI_ARTIFACT_DIR": str(tmp_path / "results"),
        "CI_CANDIDATE_DIR": str(tmp_path / "candidate"),
        "CI_PACKAGE_RUN": "456",
        "CI_PACKAGE_ATTEMPT": "1",
        "CI_PACKAGE_ARTIFACT": "saw-installer-candidate",
        "CI_E2E_ARTIFACT": "pattern-e2e-results",
        "CI_INSTALL_MODE": "container",
    }
    for key, value in variables.items():
        monkeypatch.setenv(key, value)
    result = pattern_e2e.Runner(phase="release")
    result.locked = True
    result.install_attempted = install_attempted
    result.baseline_namespaces = set()
    if install_attempted:
        result.owned_releases = list(release_e2e.installer_releases("container"))
        result.owned_namespaces = set(release_e2e.installer_namespaces("container"))
    result.report["release_candidate"] = True
    return result


def fake_call(result, calls, *, releases=None, namespace_labels=None, failed_kind=None):
    releases = dict(releases or {})
    namespace_labels = dict(namespace_labels or {})

    def call(args, **_kwargs):
        calls.append(args)
        if args[:2] == ["helm", "uninstall"]:
            releases.pop(args[2])
        if args[:2] == ["oc", "get"]:
            kind = args[2]
            if kind == failed_kind:
                return SimpleNamespace(returncode=1, stdout="", stderr="Forbidden")
            items = []
            if kind == "secrets":
                name = args[args.index("-l") + 1].split("name=")[1]
                if name in releases:
                    items = [{"metadata": {"labels": {release_e2e.OWNER: releases[name]}}}]
            elif kind == "namespaces":
                items = [{"metadata": {"name": name, "labels": {release_e2e.OWNER: owner}}}
                         for name, owner in namespace_labels.items()]
            return SimpleNamespace(returncode=0, stdout=json.dumps({"items": items}), stderr="")
        if args[:3] == ["oc", "delete", "namespace"]:
            namespace_labels.pop(args[3])
        return SimpleNamespace(returncode=0, stdout="{}", stderr="")
    result.call = call


def test_release_runner_installs_the_archive_and_skips_source_build(monkeypatch, tmp_path):
    result = runner(monkeypatch, tmp_path)
    calls = []
    monkeypatch.setattr(result, "setup_files", lambda: None)
    monkeypatch.setattr(result, "preflight", lambda: None)
    monkeypatch.setattr(result, "install_release_candidate", lambda: calls.append("install"))
    monkeypatch.setattr(result, "verify_release_images", lambda: calls.append("verify"))

    result.run_release()

    assert calls == ["install", "verify"]
    assert result.report["test_outcome"] == "success"
    assert result.report["release_candidate"] is True
    assert "build-and-record-digests" not in [stage["name"] for stage in result.report["stages"]]
    assert "EXTRA_HELM_OPTS" not in result.env


def test_failed_preflight_leaves_existing_releases_and_applications_untouched(monkeypatch, tmp_path):
    result = runner(monkeypatch, tmp_path, install_attempted=False)
    calls = []
    fake_call(result, calls, releases={"saw-users": "123"},
              namespace_labels={"openshell-agents": "123"})
    monkeypatch.setattr(result, "restore_storage_class", lambda: None)
    monkeypatch.setattr(result, "update_lock_data", lambda updates: None)
    monkeypatch.setattr(result, "release_lock", lambda: None)

    result.cleanup_release()

    commands = [" ".join(args) for args in calls]
    assert commands == []
    assert result.report["cleanup_verified"] is True


def test_partial_installation_cleans_only_persisted_owned_releases(monkeypatch, tmp_path):
    result = runner(monkeypatch, tmp_path, install_attempted=True)
    result.owned_releases = [
        {"release": "openshell-keycloak", "namespace": "saw-keycloak"},
        {"release": "saw-users", "namespace": "openshell-agents"},
    ]
    result.owned_namespaces = {"saw-keycloak", "openshell-agents"}
    calls = []
    fake_call(result, calls, releases={"saw-users": "123"},
              namespace_labels={"openshell-agents": "123"})
    monkeypatch.setattr(result, "restore_storage_class", lambda: None)
    monkeypatch.setattr(result, "update_lock_data", lambda updates: None)
    monkeypatch.setattr(result, "release_lock", lambda: None)

    result.cleanup_release()

    commands = [" ".join(args) for args in calls]
    assert "helm uninstall saw-users -n openshell-agents --wait" in commands
    assert "helm uninstall openshell-keycloak -n saw-keycloak --wait" not in commands
    assert "helm uninstall openshell-rhdh -n rhdh --wait" not in commands
    assert "oc delete namespace rhdh --wait=true --timeout=20m" not in commands
    assert result.report["cleanup_verified"] is True


@pytest.mark.parametrize("lock_release_fails", [False, True])
def test_interrupted_cleanup_certifies_only_after_verification(monkeypatch, tmp_path, lock_release_fails):
    result = runner(monkeypatch, tmp_path, install_attempted=True)
    calls = []
    result.owned_releases = [{"release": "openshell-keycloak", "namespace": "saw-keycloak"}]
    result.owned_namespaces = {"saw-keycloak"}
    fake_call(result, calls)
    updates = []
    monkeypatch.setattr(result, "restore_storage_class", lambda: None)
    monkeypatch.setattr(result, "update_lock_data", lambda update: updates.append(update))

    def release_lock():
        assert result.report["cleanup_verified"] is False
        if lock_release_fails:
            raise pattern_e2e.E2EError("cluster lock could not be released")

    monkeypatch.setattr(result, "release_lock", release_lock)
    if lock_release_fails:
        with pytest.raises(pattern_e2e.E2EError, match="cluster lock could not be released"):
            result.cleanup_release()
    else:
        result.cleanup_release()

    verified = next(item for item in updates if item.get("cleanup-verified") == "true")
    assert updates.index(verified) == len(updates) - 1
    assert result.report["cleanup_verified"] == (not lock_release_fails)


@pytest.mark.parametrize("legacy_lock", [False, True])
def test_fresh_recovery_uses_release_ownership_from_lock(monkeypatch, tmp_path, legacy_lock):
    original = runner(monkeypatch, tmp_path / "original")
    locks = []

    def create_lock(args, *, input_text, **kwargs):
        locks.append(json.loads(input_text))
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(original, "call", create_lock)
    original.acquire_lock()
    lock = locks[0]
    assert lock["data"]["release-candidate"] == "true"
    if legacy_lock:
        del lock["data"]["release-candidate"]
    lock["data"].update({
        "state": "cleanup-required", "install-attempted": "true",
        "owned-releases": json.dumps([{"release": "saw-users", "namespace": "openshell-agents"}]),
        "owned-namespaces": json.dumps(["openshell-agents"]),
    })
    monkeypatch.setenv("CI_RECOVERY_RUN_ID", "123")
    monkeypatch.setenv("CI_ARTIFACT_DIR", str(tmp_path / "recovery"))
    recovery = pattern_e2e.Runner(recovery=True)
    monkeypatch.setattr(recovery, "oc_json", lambda *args: lock)
    calls = []
    fake_call(recovery, calls, releases={"saw-users": "123"},
              namespace_labels={"openshell-agents": "123"})
    monkeypatch.setattr(recovery, "restore_storage_class", lambda: None)
    monkeypatch.setattr(recovery, "update_lock_data", lambda data: None)
    monkeypatch.setattr(recovery, "release_lock", lambda: None)

    recovery.load_recovery_state()
    recovery.cleanup()

    assert recovery.report["release_candidate"] is True
    assert recovery.report["cleanup_verified"] is True
    assert ["helm", "uninstall", "saw-users", "-n", "openshell-agents", "--wait"] in calls
    assert all(args[0] != "./pattern.sh" for args in calls)


@pytest.mark.parametrize("mode,fault", [
    ("kata", None), ("kata", "git-revision"), ("kata", "oci-digest"),
    ("kata", "runtime-class"), ("kata", "node"),
    ("container", None), ("container", "runtime-class"),
])
def test_release_qualification_verifies_argo_and_workload_evidence(monkeypatch, tmp_path, mode, fault):
    result = runner(monkeypatch, tmp_path)
    result.env["CI_INSTALL_MODE"] = mode
    digest = "sha256:" + "c" * 64
    repo_url = "https://github.com/example/repo.git"
    mirror = "mirror.example.invalid/project/saw-openclaw"
    result.env["CI_VERIFIED_MIRRORS"] = json.dumps({"ghcr.io/example/saw-openclaw": mirror})
    names = set(release_e2e.CONTAINER_PINS) | set(release_e2e.SHARED_PINS)
    candidate = {
        "candidateGitSha": SHA, "archiveSha256": digest, "installerVersion": "0.1.0",
        "packageWorkflowRun": 456, "packageWorkflowAttempt": 1, "artifactId": "saw-installer-candidate",
        "images": [{"name": name, "repository": f"ghcr.io/example/{name}", "digest": digest}
                   for name in sorted(names)],
    }
    monkeypatch.setattr(pattern_e2e, "load_candidate", lambda *args, **kwargs: candidate)

    def deployment(namespace, name, container):
        return {
            "kind": "Deployment",
            "metadata": {"name": name, "namespace": namespace, "labels": {release_e2e.OWNER: "123"}},
            "spec": {"template": {"spec": {"containers": [
                {"name": container, "image": f"ghcr.io/example/{name}@{digest}"},
            ]}}},
            "status": {"readyReplicas": 1, "observedGeneration": 1},
        }

    applications = []
    documents = [deployment("openshell-agents", "governance-interceptor", "interceptor")]
    runtime_class = "saw-kata" if mode == "kata" else ""
    if fault == "runtime-class":
        runtime_class = "" if mode == "kata" else "saw-kata"
    for namespace in sorted(release_e2e.WORKSPACE_NAMESPACES):
        applications.append({
            "metadata": {"name": namespace, "namespace": "vp-gitops", "labels": {release_e2e.OWNER: "123"}},
            "spec": {"destination": {"namespace": namespace}, "sources": [
                {"repoURL": repo_url, "targetRevision": SHA},
                {"repoURL": "oci://quay.io/example/chart", "targetRevision": digest},
                {"repoURL": repo_url, "targetRevision": SHA},
            ]},
            "status": {"sync": {"status": "Synced", "revisions": [
                SHA, "sha256:" + "d" * 64 if fault == "oci-digest" else digest,
                "d" * 40 if fault == "git-revision" else SHA,
            ]}},
        })
        applications.append({
            "metadata": {"name": f"{namespace}-bom", "namespace": "vp-gitops",
                         "labels": {release_e2e.OWNER: "123"}},
            "spec": {"destination": {"namespace": namespace},
                     "source": {"repoURL": repo_url, "targetRevision": SHA}},
            "status": {"sync": {"status": "Synced", "revision": SHA}},
        })
        documents.append(deployment(namespace, "saw-kubernetes-runtime", "reconciler"))
        documents.append({
            "kind": "Pod",
            "metadata": {"name": "demo", "namespace": namespace, "labels": {release_e2e.OWNER: "123"}},
            "spec": {
                "runtimeClassName": runtime_class,
                "nodeName": "regular-worker" if fault == "node" else "kata-worker",
                "containers": [{"name": "agent", "image": f"{mirror}@{digest}"}],
                "initContainers": [{"name": "openshell-sandbox-bootstrap",
                                    "image": f"ghcr.io/example/saw-openshell-sandbox@{digest}"}],
            },
            "status": {"conditions": [{"type": "Ready", "status": "True"}]},
        })
    monkeypatch.setattr(result, "installer_applications", lambda: applications)
    monkeypatch.setattr(release_e2e, "oc_documents", lambda *args, **kwargs: documents)
    monkeypatch.setattr(result, "oc_json", lambda *args: {
        "handler": "kata", "scheduling": {"nodeSelector": {"node-role.kubernetes.io/kata-oc": ""}},
    })
    monkeypatch.setattr(result, "release_list", lambda *args: [
        {"metadata": {"name": "kata-worker", "labels": {"node-role.kubernetes.io/kata-oc": ""}},
         "status": {"conditions": [{"type": "Ready", "status": "True"}]}},
        {"metadata": {"name": "regular-worker", "labels": {}},
         "status": {"conditions": [{"type": "Ready", "status": "True"}]}},
    ])

    def check_once(label, predicate, **kwargs):
        if not predicate():
            raise pattern_e2e.E2EError("qualification did not reconcile")

    monkeypatch.setattr(result, "wait_for", check_once)
    artifact = result.artifacts / "release-candidate-result.json"
    if fault:
        with pytest.raises(pattern_e2e.E2EError, match="qualification did not reconcile"):
            result.verify_release_images()
        assert not artifact.exists()
        return

    result.verify_release_images()

    payload = json.loads(artifact.read_text())
    assert payload["passed"] is True
    evidence = payload["qualification"]
    assert evidence == result.report["releaseQualification"]
    assert evidence["installMode"] == mode
    assert evidence["argoRevisions"]["vp-gitops/saw-ciowner"] == [SHA, digest, SHA]
    assert evidence["argoRevisions"]["vp-gitops/saw-ciowner-bom"] == [SHA]
    assert evidence["observedImages"]["saw-ciowner"]["saw-openclaw"] == [f"{mirror}@{digest}"]
    if mode == "kata":
        assert evidence["kataPlacement"] == {
            f"{namespace}/demo": {"nodeName": "kata-worker", "runtimeClassName": "saw-kata"}
            for namespace in release_e2e.WORKSPACE_NAMESPACES
        }
    else:
        assert "kataPlacement" not in evidence


@pytest.mark.parametrize("fault_user,gateway_digest", [
    (None, "sha256:" + "c" * 64),
    ("ciowner", "sha256:" + "d" * 64),
    ("cisecond", "sha256:" + "d" * 64),
    ("ciowner", None),
    ("cisecond", None),
])
def test_vm_qualification_checks_the_installed_gateway(monkeypatch, tmp_path, fault_user, gateway_digest):
    result = runner(monkeypatch, tmp_path)
    result.env["CI_INSTALL_MODE"] = "vm"
    digest = "sha256:" + "c" * 64
    names = {"saw-openclaw", "nemoclaw-cli", "saw-openshell-gateway"}
    candidate = {
        "candidateGitSha": SHA, "archiveSha256": digest, "installerVersion": "0.1.0",
        "packageWorkflowRun": 456, "packageWorkflowAttempt": 1, "artifactId": "saw-installer-candidate",
        "images": [{"name": name, "repository": f"ghcr.io/example/{name}", "digest": digest}
                   for name in sorted(names)],
    }
    monkeypatch.setattr(pattern_e2e, "load_candidate", lambda *args, **kwargs: candidate)
    applications = [{
        "metadata": {"name": namespace, "namespace": "vp-gitops", "labels": {release_e2e.OWNER: "123"}},
        "spec": {"destination": {"namespace": namespace},
                 "source": {"repoURL": "https://github.com/example/repo.git", "targetRevision": SHA}},
        "status": {"sync": {"status": "Synced", "revision": SHA}},
    } for namespace in sorted(release_e2e.WORKSPACE_NAMESPACES)]
    monkeypatch.setattr(result, "installer_applications", lambda: applications)
    monkeypatch.setattr(release_e2e, "oc_documents", lambda *args, **kwargs: [])
    monkeypatch.setattr(release_e2e, "live_evidence", lambda *args, **kwargs:
                        ([], {namespace: {} for namespace in release_e2e.WORKSPACE_NAMESPACES}, {}))
    monkeypatch.setattr(result, "verify_guest_install", lambda: None)
    monkeypatch.setattr(result, "wait_for", lambda label, predicate, **kwargs: predicate())

    def guest(args, **kwargs):
        user = kwargs["env"]["VM_NAME"]
        selected = gateway_digest if user == fault_user else digest
        components = {"nemoclaw": {"image": f"ghcr.io/example/nemoclaw-cli@{digest}"}}
        if selected:
            components["gateway"] = {"image": f"ghcr.io/example/saw-openshell-gateway@{selected}"}
        return SimpleNamespace(stdout=f"ghcr.io/example/saw-openclaw@{digest}\n" +
                               json.dumps({"components": components}), returncode=0)

    monkeypatch.setattr(result, "call", guest)
    artifact = result.artifacts / "release-candidate-result.json"
    if fault_user:
        with pytest.raises(pattern_e2e.E2EError, match="guest images: .*saw-openshell-gateway"):
            result.verify_release_images()
        assert not artifact.exists()
    else:
        result.verify_release_images()
        evidence = json.loads(artifact.read_text())["qualification"]["observedImages"]
        for namespace in release_e2e.WORKSPACE_NAMESPACES:
            assert evidence[namespace]["saw-openshell-gateway"] == [
                f"ghcr.io/example/saw-openshell-gateway@{digest}"]


def test_release_site_values_sets_each_requested_workspace_mode(monkeypatch, tmp_path):
    for mode in ("vm", "container", "kata"):
        result = runner(monkeypatch, tmp_path / mode)
        result.home = tmp_path / mode
        result.home.mkdir(parents=True, exist_ok=True)
        (result.home / "values-secret-secure-agent-workspace.yaml").write_text(
            "version: \"2.0\"\n"
        )
        monkeypatch.setattr(result, "oc_json", lambda *args: {"spec": {"domain": "apps.example.com"}})
        path = result.release_site_values(mode)
        values = __import__("yaml").safe_load(path.read_text())
        assert next(user for user in values["users"] if user["name"] == "ciowner")["values"]["deployment"]["mode"] == mode
        assert values["global"]["clusterDomain"] == "example.com"
        assert values["keycloak"]["userPasswords"]["externalSecret"]["enabled"] is True
        assert values["ownerResolver"]["enabled"] is True
        assert values["ownerResolution"]["enabled"] is True
        if mode in ("container", "kata"):
            assert values["relayProvisioner"]["enabled"] is True
        else:
            assert "relayProvisioner" not in values
        assert [user["username"] for user in values["keycloak"]["users"]] == ["ciowner", "cisecond"]


def test_install_persists_ownership_before_the_installer_runs(monkeypatch, tmp_path):
    result = runner(monkeypatch, tmp_path, install_attempted=False)
    monkeypatch.setenv("RUNNER_TEMP", str(tmp_path))
    candidate = {
        "installerVersion": "0.1.0", "candidateGitSha": SHA,
        "archiveSha256": "sha256:" + "b" * 64,
        "packageWorkflowAttempt": 1, "artifactId": "saw-installer-candidate",
    }
    archive = tmp_path / "candidate/saw-installer-0.1.0.tgz"
    archive.parent.mkdir(parents=True)
    archive.write_bytes(b"archive")
    updates = []
    calls = []
    monkeypatch.setattr(pattern_e2e, "load_candidate", lambda *args, **kwargs: candidate)
    monkeypatch.setattr(pattern_e2e, "verify_archive", lambda *args: None)
    monkeypatch.setattr(
        pattern_e2e.release_e2e, "safe_extract",
        lambda archive, destination: destination / "saw-installer")
    monkeypatch.setattr(result, "release_site_values", lambda mode: tmp_path / "site.yaml")
    monkeypatch.setattr(result, "update_lock_data", lambda update: updates.append(update))
    fake_call(result, calls)

    result.install_release_candidate()

    ownership = updates[0]
    assert ownership["install-attempted"] == "true"
    persisted = json.loads(ownership["owned-releases"])
    assert {"release": "agent-sandbox", "namespace": "agent-sandbox-system"} in persisted
    assert calls


def test_release_cleanup_never_uninstalls_a_replaced_release(monkeypatch, tmp_path):
    result = runner(monkeypatch, tmp_path, install_attempted=True)
    result.owned_releases = [{"release": "saw-users", "namespace": "openshell-agents"}]
    calls = []
    fake_call(result, calls, releases={"saw-users": "456"})
    monkeypatch.setattr(result, "update_lock_data", lambda updates: None)
    with pytest.raises(pattern_e2e.E2EError, match="not owned by this run"):
        result.cleanup_release()
    assert all(args[:2] != ["helm", "uninstall"] for args in calls)
    assert result.report["cleanup_verified"] is False


@pytest.mark.parametrize("resource", ["secrets", "applications.argoproj.io", "namespaces"])
def test_release_cleanup_cannot_certify_failed_list(monkeypatch, tmp_path, resource):
    result = runner(monkeypatch, tmp_path, install_attempted=True)
    result.owned_releases = [{"release": "saw-users", "namespace": "openshell-agents"}]
    fake_call(result, [], failed_kind=resource)
    monkeypatch.setattr(result, "update_lock_data", lambda updates: None)
    with pytest.raises(release_e2e.ReleaseE2EError, match="Forbidden"):
        result.cleanup_release()
    assert result.report["cleanup_verified"] is False


def test_release_install_rejects_existing_release_before_marking_attempted(monkeypatch, tmp_path):
    result = runner(monkeypatch, tmp_path)
    calls = []
    fake_call(result, calls, releases={"openshell-keycloak": "456"})
    monkeypatch.setattr(pattern_e2e, "load_candidate", lambda *args, **kwargs: {
        "installerVersion": "0.1.0", "candidateGitSha": SHA,
        "archiveSha256": "sha256:" + "b" * 64,
        "packageWorkflowAttempt": 1, "artifactId": "saw-installer-candidate",
    })
    monkeypatch.setattr(pattern_e2e, "verify_archive", lambda *args: None)
    with pytest.raises(pattern_e2e.E2EError, match="installer release already exists"):
        result.install_release_candidate()
    assert not result.install_attempted
    assert all(args[0] not in {"bash", "helm"} for args in calls)
