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


def test_interrupted_cleanup_certifies_only_after_verification(monkeypatch, tmp_path):
    result = runner(monkeypatch, tmp_path, install_attempted=True)
    calls = []
    result.owned_releases = [{"release": "openshell-keycloak", "namespace": "saw-keycloak"}]
    result.owned_namespaces = {"saw-keycloak"}
    fake_call(result, calls)
    updates = []
    monkeypatch.setattr(result, "restore_storage_class", lambda: None)
    monkeypatch.setattr(result, "update_lock_data", lambda update: updates.append(update))
    released = []
    monkeypatch.setattr(result, "release_lock", lambda: released.append(True))

    result.cleanup_release()

    verified = next(item for item in updates if item.get("cleanup-verified") == "true")
    assert updates.index(verified) == len(updates) - 1
    assert released == [True]
    assert result.report["cleanup_verified"] is True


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
