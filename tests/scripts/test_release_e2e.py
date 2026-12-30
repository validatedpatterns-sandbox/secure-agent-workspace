from pathlib import Path
import hashlib
import io
import json
import tarfile
from types import SimpleNamespace

import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import scripts.ci.release_e2e as release_e2e


SHA = "a" * 40
DIGEST = "sha256:" + "b" * 64
ARCHIVE_BYTES = b"archive"


ARCHIVE_PATH = None


def candidate(archive_bytes=ARCHIVE_BYTES):
    return {
        "schemaVersion": 1,
        "installerVersion": "0.1.0",
        "baseGitSha": SHA,
        "candidateGitSha": SHA,
        "packageWorkflowRun": 1,
        "packageWorkflowAttempt": 1,
        "artifactId": "saw-installer-candidate",
        "archiveSha256": "sha256:" + hashlib.sha256(archive_bytes).hexdigest(),
        "images": [{
            "name": "example",
            "repository": "ghcr.io/example/example",
            "digest": DIGEST,
        }],
    }


def archive(tmp_path):
    path = tmp_path / "saw-installer.tgz"
    payload = io.BytesIO()
    with tarfile.open(fileobj=payload, mode="w:gz") as bundle:
        info = tarfile.TarInfo("saw-installer/files/install.sh")
        info.size = len(b"exit 0\n")
        bundle.addfile(info, io.BytesIO(b"exit 0\n"))
    path.write_bytes(payload.getvalue())
    return path


def test_install_extracts_the_verified_archive_and_runs_the_documented_entry_point(tmp_path, monkeypatch):
    calls = []

    def fake_call(args, env=None, cwd=None):
        calls.append((args, env, cwd))
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(release_e2e, "call", fake_call)
    result = release_e2e.install_candidate(
        candidate(archive(tmp_path).read_bytes()), archive(tmp_path), "container", tmp_path / "site.yaml",
        "https://example.invalid/repo.git", SHA, tmp_path, "run-123",
    )
    install = calls[0]
    assert install[0] == ["bash", str(result / "files/install.sh")]
    assert install[1]["MODE"] == "container"
    assert install[1]["SITE_VALUES"] == str(tmp_path / "site.yaml")
    assert install[1]["GLOBAL_TARGET_REVISION"] == SHA
    assert install[1]["INSTALLER_RUN_ID"] == "run-123"


def test_verify_images_requires_a_matching_observation_and_accepts_verified_mirrors():
    matching = [{
        "kind": "Deployment",
        "spec": {"template": {"spec": {"containers": [
            {"image": f"ghcr.io/example/example@{DIGEST}"}
        ]}}},
    }]
    release_e2e.verify_images(candidate(), matching, mirrors={})

    documents = [{
        "kind": "Deployment",
        "spec": {"template": {"spec": {"containers": [
            {"image": f"registry.example.test/mirror/example@{DIGEST}"}
        ]}}},
    }]

    release_e2e.verify_images(candidate(), documents, mirrors={
        "ghcr.io/example/example": "registry.example.test/mirror/example",
    })

    bad = [{
        "kind": "Deployment",
        "spec": {"template": {"spec": {"containers": [
            {"image": "ghcr.io/example/example@sha256:" + "c" * 64}
        ]}}},
    }]
    with pytest.raises(release_e2e.ReleaseE2EError, match="example"):
        release_e2e.verify_images(candidate(), bad, mirrors={})


def test_result_is_bound_to_candidate_archive_package_and_e2e_ids(tmp_path):
    path = release_e2e.write_result(
        tmp_path / "results", candidate(), SHA, "https://example.invalid/run/789", True,
        789, 2, "pattern-e2e-results",
    )
    result = json.loads(path.read_text())
    assert result["candidateGitSha"] == SHA
    assert result["archiveSha256"] == candidate()["archiveSha256"]
    assert result["e2eRunUrl"] == "https://example.invalid/run/789"
    assert result["packageWorkflowRun"] == 1
    assert result["packageWorkflowAttempt"] == 1
    assert result["packageArtifactId"] == "saw-installer-candidate"
    assert result["e2eWorkflowRun"] == 789
    assert result["e2eWorkflowAttempt"] == 2
    assert result["e2eArtifactId"] == "pattern-e2e-results"
    assert result["passed"] is True


def test_verify_images_handles_disk_import_urls():
    url = f"docker://ghcr.io/example/example@{DIGEST}"
    documents = [{"kind": "DataVolume", "spec": {"source": {"registry": {"url": url}}}}]
    release_e2e.verify_images(candidate(), documents, mirrors={})


def test_verify_images_rejects_a_missing_expected_image():
    with pytest.raises(release_e2e.ReleaseE2EError, match="example is not deployed"):
        release_e2e.verify_images(candidate(), [], mirrors={})


def test_verify_images_rejects_unrelated_observations_without_a_matching_pin():
    documents = [{
        "kind": "Deployment",
        "spec": {"template": {"spec": {"containers": [
            {"image": "ghcr.io/example/unrelated@sha256:" + "d" * 64}
        ]}}},
    }]
    with pytest.raises(release_e2e.ReleaseE2EError, match="example is not deployed"):
        release_e2e.verify_images(candidate(), documents, mirrors={})


def test_verify_images_rejects_a_conflicting_observation():
    documents = [{
        "kind": "Deployment",
        "spec": {"template": {"spec": {"containers": [
            {"image": "ghcr.io/example/example@sha256:" + "d" * 64}
        ]}}},
    }]
    with pytest.raises(release_e2e.ReleaseE2EError, match="example uses sha256:" + "d" * 64):
        release_e2e.verify_images(candidate(), documents, mirrors={})


def test_oc_documents_reads_only_owned_namespaces():
    calls = []

    def command(args):
        calls.append(args)
        return SimpleNamespace(returncode=0, stdout='{"items": []}', stderr="")

    release_e2e.oc_documents(command, namespaces=("openshell-agents", "rhdh"))
    assert all("-n" in args for args in calls)
    assert all("-A" not in args for args in calls)


def test_verify_images_rejects_a_candidate_repository_that_is_only_tagged():
    documents = [{
        "kind": "Deployment",
        "spec": {"template": {"spec": {"containers": [
            {"image": "ghcr.io/example/example:latest"}
        ]}}},
    }]
    with pytest.raises(release_e2e.ReleaseE2EError, match="example uses tag latest"):
        release_e2e.verify_images(candidate(), documents, mirrors={})


def test_verify_cli_does_not_require_a_repository_url(tmp_path, monkeypatch):
    path = tmp_path / "candidate.json"
    path.write_text(json.dumps(candidate(archive(tmp_path).read_bytes())))
    called = []

    def fake_verify(*args, **kwargs):
        called.append(args)

    monkeypatch.setattr(release_e2e, "verify", fake_verify)
    result = release_e2e.main([
        "verify", "--metadata", str(path), "--archive", str(archive(tmp_path)),
        "--candidate-sha", SHA, "--package-run", "1", "--package-attempt", "1",
        "--package-artifact", "saw-installer-candidate", "--e2e-run", "789",
        "--e2e-attempt", "1", "--e2e-artifact", "pattern-e2e-results",
    ])
    assert result == 0
    assert called


def test_verify_images_does_not_accept_configmap_strings_as_deployed():
    documents = [{
        "data": {
            "values.yaml": (
                f"# Example: ghcr.io/example/example:latest\n"
                f"image: ghcr.io/example/example@{DIGEST}\n"
            )
        }
    }]
    with pytest.raises(release_e2e.ReleaseE2EError, match="example is not deployed"):
        release_e2e.verify_images(candidate(), documents, mirrors={})


def test_verified_mirrors_must_map_source_repositories_to_mirrors():
    with pytest.raises(release_e2e.ReleaseE2EError, match="mirrors must map"):
        release_e2e.verify_images(candidate(), [], mirrors=[])


def test_vm_evidence_waits_for_ready_owned_vm_and_proxy_with_exact_pins():
    pins = ("openshell-gateway", "saw-credential-proxy", "governance-interceptor",
            "saw-kubernetes-runtime", "saw-openshell-sandbox")
    metadata = candidate()
    metadata["images"] = [
        {"name": name, "repository": f"ghcr.io/example/{name}", "digest": DIGEST}
        for name in pins
    ]

    def deployment(namespace, name, container):
        return {
            "kind": "Deployment",
            "metadata": {"namespace": namespace, "labels": {release_e2e.OWNER: "123"}},
            "spec": {"template": {"spec": {"containers": [
                {"name": container, "image": f"ghcr.io/example/{name}@{DIGEST}"}
            ]}}},
            "status": {"readyReplicas": 1, "observedGeneration": 1},
        }

    resources = [deployment("openshell-agents", "governance-interceptor", "interceptor")]
    for namespace in sorted(release_e2e.WORKSPACE_NAMESPACES):
        resources.append(deployment(namespace, "saw-credential-proxy", "credential-proxy"))
        resources.append({
            "kind": "VirtualMachine",
            "metadata": {"namespace": namespace, "labels": {release_e2e.OWNER: "123"}},
            "spec": {"dataVolumeTemplates": [{"spec": {"source": {
                "registry": {"url": f"docker://ghcr.io/example/openshell-gateway@{DIGEST}"},
            }}}]},
            "status": {"ready": True},
        })
    errors, images, placement = release_e2e.live_evidence(metadata, resources, [], "123", "vm", {})
    assert errors == []
    assert images["saw-ciowner"]["openshell-gateway"] == [f"ghcr.io/example/openshell-gateway@{DIGEST}"]
    assert placement == {}
    resources[-1]["status"]["ready"] = False
    assert "openshell-gateway" in release_e2e.live_evidence(
        metadata, resources, [], "123", "vm", {})[0][0]
    assert release_e2e.live_evidence(metadata, resources, [], "456", "vm", {})[0]
    extra = deployment("openshell-agents", "some-other-image", "interceptor")
    with pytest.raises(release_e2e.ReleaseE2EError, match="unexpected repository"):
        release_e2e.live_evidence(metadata, [extra, *resources], [], "123", "vm", {})


def test_verify_images_cannot_overwrite_a_conflicting_observation_with_a_matching_one():
    documents = [
        {"kind": "Pod", "spec": {"containers": [{"image": f"ghcr.io/example/example@{digest}"}]}}
        for digest in ("sha256:" + "c" * 64, DIGEST)
    ]
    with pytest.raises(release_e2e.ReleaseE2EError, match="example uses"):
        release_e2e.verify_images(candidate(), documents, mirrors={})
