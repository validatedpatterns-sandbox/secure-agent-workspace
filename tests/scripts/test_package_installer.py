import hashlib
import sys
import io
import json
import subprocess
import tarfile
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from scripts.ci import package_installer

BASE_SHA = "a" * 40
CANDIDATE_SHA = "b" * 40
DIGEST = "sha256:" + "c" * 64
IMAGE = {"name": "saw-openclaw", "repository": "ghcr.io/example/saw-openclaw", "digest": DIGEST}
RUNTIME_DIGEST = "sha256:" + "d" * 64
RUNTIME_IMAGE = {"name": "saw-kubernetes-runtime", "repository": "ghcr.io/example/saw-kubernetes-runtime", "digest": RUNTIME_DIGEST}
GATEWAY_IMAGE = {"name": "saw-openshell-gateway", "repository": "ghcr.io/example/saw-openshell-gateway", "digest": DIGEST}


def write_archive(path: Path) -> None:
    payload = io.BytesIO()
    with tarfile.open(fileobj=payload, mode="w:gz") as bundle:
        content = b"exit 0\n"
        info = tarfile.TarInfo("saw-installer/files/install.sh")
        info.size = len(content)
        bundle.addfile(info, io.BytesIO(content))
        for chart in ("openshell-keycloak", "agent-sandbox", "saw-users",
                      "openshell-rhdh", "saw-kata", "saw-telemetry",
                      "governance-policy", "governance-interceptor"):
            child = tarfile.TarInfo(f"saw-installer/charts/{chart}-0.1.0.tgz")
            child.size = 1
            bundle.addfile(child, io.BytesIO(b"x"))
    path.write_bytes(payload.getvalue())


def fake_helm(monkeypatch, root: Path, *, gateway_digest=DIGEST):
    def run(command, cwd):
        if command[:2] == ["helm", "package"]:
            write_archive(root / "dist/saw-installer-0.1.0.tgz")

    def subprocess_run(command, cwd=None, **_kwargs):
        if command[:2] == ["helm", "template"]:
            return SimpleNamespace(returncode=0, stdout=(
                'kind: Deployment\nspec:\n  template:\n    spec:\n      containers:\n'
                f'        - image: ghcr.io/example/saw-openclaw@{DIGEST}\n'
                f'        - image: ghcr.io/example/saw-kubernetes-runtime@{RUNTIME_DIGEST}\n'
                '---\n' + yaml.safe_dump({
                    'kind': 'ConfigMap', 'data': {'installer-bom.yaml': yaml.safe_dump({
                        'spec': {'openshell': {'gateway': {
                            'image': f"{GATEWAY_IMAGE['repository']}@{gateway_digest}"
                            if gateway_digest else None,
                        }}},
                    })},
                })
            ), stderr="")
        raise AssertionError(command)

    monkeypatch.setattr(package_installer, "run", run)
    monkeypatch.setattr(package_installer.subprocess, "run", subprocess_run)


@pytest.fixture
def repo(tmp_path, monkeypatch):
    chart = tmp_path / "charts/saw-installer"
    (chart / "files").mkdir(parents=True)
    (chart / "Chart.yaml").write_text("apiVersion: v2\nname: saw-installer\nversion: 0.1.0\n")
    (chart / "files/install.sh").write_text("#!/bin/sh\nexit 0\n")
    inventory = tmp_path / "inventory.json"
    inventory.write_text(json.dumps({
        "schemaVersion": 1,
        "installerVersion": "0.1.0",
        "baseGitSha": BASE_SHA,
        "images": [IMAGE, RUNTIME_IMAGE, GATEWAY_IMAGE],
    }))
    monkeypatch.setattr(package_installer, "head_sha", lambda root: CANDIDATE_SHA)
    fake_helm(monkeypatch, tmp_path)
    return tmp_path, chart, inventory


def package(repo, **overrides):
    root, _, inventory = repo
    values = {
        "root": root,
        "chart": Path("charts/saw-installer"),
        "inventory_path": inventory,
        "candidate_sha": CANDIDATE_SHA,
        "workflow_run": 1,
        "workflow_attempt": 1,
        "artifact_id": "saw-installer-candidate",
        "destination": Path("dist"),
    }
    values.update(overrides)
    return package_installer.package(**values)


def test_package_renders_modes_binds_head_and_base_and_verifies_pins(repo):
    root, _, _ = repo
    archive, metadata_path = package(repo)
    assert archive == root / "dist/saw-installer-0.1.0.tgz"
    metadata = json.loads(metadata_path.read_text())
    assert metadata["candidateGitSha"] == CANDIDATE_SHA
    assert metadata["baseGitSha"] == BASE_SHA
    assert metadata["archiveSha256"] == "sha256:" + hashlib.sha256(archive.read_bytes()).hexdigest()
    assert metadata["images"] == [IMAGE, RUNTIME_IMAGE, GATEWAY_IMAGE]


@pytest.mark.parametrize("digest", ["sha256:" + "e" * 64, None])
def test_package_rejects_wrong_or_missing_podman_gateway_digest(repo, monkeypatch, digest):
    fake_helm(monkeypatch, repo[0], gateway_digest=digest)
    with pytest.raises(package_installer.PackageError, match="saw-openshell-gateway"):
        package(repo)


def test_package_rejects_a_chart_version_that_drifted_from_inventory(repo):
    root, chart, _ = repo
    (chart / "Chart.yaml").write_text("apiVersion: v2\nname: saw-installer\nversion: 0.2.0\n")
    with pytest.raises(package_installer.PackageError, match="chart version does not match"):
        package(repo)


def test_package_rejects_a_candidate_sha_that_is_not_head(repo, monkeypatch):
    monkeypatch.setattr(package_installer, "head_sha", lambda root: "d" * 40)
    with pytest.raises(package_installer.PackageError, match="candidate SHA does not match HEAD"):
        package(repo)


def test_package_fails_when_a_rendered_mode_has_no_expected_image(repo, monkeypatch):
    def subprocess_run(command, cwd=None, **_kwargs):
        return SimpleNamespace(returncode=0, stdout="kind: ConfigMap\n", stderr="")

    monkeypatch.setattr(package_installer.subprocess, "run", subprocess_run)
    with pytest.raises(package_installer.PackageError, match="vm render: saw-openclaw is not deployed with its pinned digest"):
        package(repo)


def test_package_prepares_a_real_commit_and_passes_it_to_packaging(tmp_path, monkeypatch):
    root = tmp_path / "repo"
    root.mkdir()
    chart = root / "charts/saw-installer"
    (chart / "files").mkdir(parents=True)
    (chart / "Chart.yaml").write_text("apiVersion: v2\nname: saw-installer\nversion: 0.1.0\n")
    (chart / "files/install.sh").write_text("#!/bin/sh\nexit 0\n")
    inventory = root / "charts/saw-installer/release-inventory.json"
    inventory.write_text(json.dumps({
        "schemaVersion": 1, "installerVersion": "0.1.0",
        "baseGitSha": BASE_SHA, "images": [IMAGE, RUNTIME_IMAGE],
    }))
    for command in (
        ["git", "init", "-b", "main"], ["git", "config", "user.email", "test@example.invalid"],
        ["git", "config", "user.name", "Test"], ["git", "add", "-A"], ["git", "commit", "-m", "candidate"],
    ):
        subprocess.run(command, cwd=root, check=True, capture_output=True)
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, check=True,
                          text=True, capture_output=True).stdout.strip()
    monkeypatch.setattr(package_installer, "head_sha", lambda value: head)
    fake_helm(monkeypatch, root)
    archive, metadata_path = package_installer.package(
        root=root, chart=Path("charts/saw-installer"), inventory_path=inventory,
        candidate_sha=head, workflow_run=1, workflow_attempt=1,
        artifact_id="saw-installer-candidate", destination=Path("dist"))
    assert json.loads(metadata_path.read_text())["candidateGitSha"] == head
    assert json.loads(metadata_path.read_text())["baseGitSha"] == BASE_SHA
    assert archive.is_file()


def test_candidate_schema_matches_the_shared_contract():
    schema = json.loads((ROOT / "scripts/ci/schemas/saw-installer-candidate.schema.json").read_text())
    assert schema["additionalProperties"] is False
    assert set(schema["required"]) == {
        "schemaVersion", "installerVersion", "baseGitSha", "candidateGitSha",
        "packageWorkflowRun", "packageWorkflowAttempt", "artifactId", "archiveSha256", "images",
    }
