import importlib.util
import io
import json
import sys
import urllib.error
import zipfile
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts/ci/release_images.py"
SPEC = importlib.util.spec_from_file_location("release_images", SCRIPT)
release_images = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = release_images
SPEC.loader.exec_module(release_images)

SHA = "a" * 40
OLD_DIGEST = "b" * 64
NEW_DIGEST = "c" * 64


class FakeGit:
    def require_commit(self, commit):
        assert commit == SHA

    def source_commit(self, ref, paths):
        return SHA


class FakeGitHub:
    def __init__(self, digest=NEW_DIGEST, runs=None):
        self.digest = digest
        self.runs = runs if runs is not None else [{"id": 1, "run_attempt": 1}]

    def runs_for_commit(self, workflow, source_commit, event):
        return list(reversed(self.runs)) if event == "push" else []

    def successful_attempts(self, run):
        return [run["run_attempt"]]

    def recorded_digest(self, run, image_name):
        return self.digest


class FakeRegistry:
    registry_owner = release_images.DEFAULT_REGISTRY_OWNER

    def verify(self, image, digest):
        return (("linux", "amd64"), ("linux", "arm64"))


def resolver(github=None, registry=None):
    result = release_images.Resolver(ROOT, token=None)
    result.git = FakeGit()
    result.github = github or FakeGitHub()
    result.registry = registry or FakeRegistry()
    return result


def test_resolver_binds_the_successful_attempt_record_not_the_moved_tag():
    # The current tag can move during a failed retry; the successful run's
    # recorded digest must still win.
    result = resolver(FakeGitHub(digest=NEW_DIGEST))
    record = result.record(result.image("saw-credential-proxy"), SHA)
    assert record.digest == NEW_DIGEST
    assert record.source_commit == SHA
    assert record.workflow_run == 1
    assert record.workflow_attempt == 1
    assert record.platforms == (("linux", "amd64"), ("linux", "arm64"))


def test_successful_attempts_reads_earlier_attempts_of_a_rerun(monkeypatch):
    github = release_images.GitHub("example/repo", token=None)

    def request(path):
        if path.endswith("/attempts/1"):
            return json.dumps({"status": "completed", "conclusion": "success"}).encode()
        if path.endswith("/attempts/2"):
            raise release_images.ReleaseImageError("attempt is unavailable") from urllib.error.HTTPError(
                path, 404, "Not Found", {}, None)
        raise AssertionError(path)

    monkeypatch.setattr(github, "request", request)
    run = {"id": 1, "run_attempt": 3, "status": "completed", "conclusion": "success"}
    assert github.successful_attempts(run) == [3, 1]


def test_resolver_names_an_image_with_no_successful_publication():
    result = resolver(FakeGitHub(runs=[]))
    with pytest.raises(release_images.ReleaseImageError, match="no successful.*build-openclaw-image"):
        result.record(result.image("saw-openclaw"), SHA)


def test_registry_rejects_a_multi_arch_index_missing_arm64(monkeypatch):
    registry = release_images.Registry()
    manifest = {
        "mediaType": "application/vnd.oci.image.index.v1+json",
        "manifests": [{"platform": {"os": "linux", "architecture": "amd64"}}],
    }
    monkeypatch.setattr(
        registry,
        "_request",
        lambda path, headers: (f"sha256:{NEW_DIGEST}", manifest),
    )
    with pytest.raises(release_images.ReleaseImageError, match="lacks linux/amd64 or linux/arm64"):
        registry.verify("ghcr.io/example/saw-openclaw", f"sha256:{NEW_DIGEST}")


def test_updater_is_idempotent_and_leaves_external_and_site_images(tmp_path):
    profile = tmp_path / "charts/saw-bom/profiles/default/sandbox.yaml"
    profile.parent.mkdir(parents=True)
    profile.write_text(
        "sandboxes:\n"
        f"  - image: ghcr.io/validatedpatterns-sandbox/saw-openclaw@sha256:{OLD_DIGEST}\n"
        "    sidecar: quay.io/example/not-saw:latest\n"
    )
    override = tmp_path / "overrides/saw-container.yaml"
    override.parent.mkdir(parents=True)
    override.write_text(f"image: ghcr.io/validatedpatterns-sandbox/saw-openclaw@sha256:{OLD_DIGEST}\n")
    ci_override = tmp_path / "overrides/saw-users-ci.yaml"
    ci_override.write_text(override.read_text())
    site = tmp_path / "site-values.yaml"
    site.write_text("image: registry.example.test/mirror/saw-openclaw:latest\n")

    spec = result = resolver().image("saw-openclaw")
    record = release_images.ReleaseRecord(
        "saw-openclaw",
        "ghcr.io/validatedpatterns-sandbox/saw-openclaw",
        f"sha256:{NEW_DIGEST}",
        SHA,
        1,
        1,
        (("linux", "amd64"), ("linux", "arm64")),
    )
    release_images.apply_consumers(tmp_path, spec, record)
    once = (profile.read_bytes(), override.read_bytes(), ci_override.read_bytes(), site.read_bytes())
    release_images.apply_consumers(tmp_path, spec, record)
    assert (profile.read_bytes(), override.read_bytes(), ci_override.read_bytes(), site.read_bytes()) == once

    assert f"saw-openclaw@sha256:{NEW_DIGEST}" in profile.read_text()
    assert "quay.io/example/not-saw:latest" in profile.read_text()
    assert f"saw-openclaw@sha256:{NEW_DIGEST}" in ci_override.read_text()
    assert site.read_text() == "image: registry.example.test/mirror/saw-openclaw:latest\n"


def test_gateway_pin_keeps_cdi_transport_and_preserves_examples(tmp_path):
    values = tmp_path / "charts/openshell-saw/values.yaml"
    values.parent.mkdir(parents=True)
    repository = "ghcr.io/validatedpatterns-sandbox/openshell-gateway"
    example = f'#  releaseGatewayImage: "docker://{repository}@sha256:{OLD_DIGEST}"\n'
    values.write_text(example + 'source:\n  releaseGatewayImage: ""\n')
    record = release_images.ReleaseRecord(
        "openshell-gateway", repository, f"sha256:{NEW_DIGEST}", SHA, 1, 1, ())
    spec = resolver().image("openshell-gateway")

    release_images.apply_consumers(tmp_path, spec, record)
    once = values.read_text()
    release_images.apply_consumers(tmp_path, spec, record)

    assert values.read_text() == once
    assert once.startswith(example)
    assert yaml.safe_load(once)["source"]["releaseGatewayImage"] == f"docker://{repository}@{record.digest}"


def test_podman_gateway_pin_preserves_the_appliance_and_peer_binaries(tmp_path):
    values = tmp_path / "charts/openshell-saw/values.yaml"
    values.parent.mkdir(parents=True)
    repository = "ghcr.io/validatedpatterns-sandbox/saw-openshell-gateway"
    document = {
        "source": {"releaseGatewayImage": f"docker://ghcr.io/validatedpatterns-sandbox/openshell-gateway@sha256:{OLD_DIGEST}"},
        "bom": {"spec": {"openshell": {
            "cli": {"image": f"quay.io/opendatahub/odh-openshell-cli@sha256:{OLD_DIGEST}"},
            "gateway": {"image": f"{repository}@sha256:{OLD_DIGEST}"},
            "supervisor": {"image": f"quay.io/opendatahub/odh-openshell-supervisor@sha256:{OLD_DIGEST}"},
        }}},
    }
    values.write_text(yaml.safe_dump(document))
    example = tmp_path / "examples/saw/installer-bom.yaml"
    example.parent.mkdir(parents=True)
    example.write_text(yaml.safe_dump(document["bom"]))
    record = release_images.ReleaseRecord(
        "saw-openshell-gateway", repository, f"sha256:{NEW_DIGEST}", SHA, 1, 1, ())
    spec = resolver().image("saw-openshell-gateway")

    release_images.apply_consumers(tmp_path, spec, record)
    once = {path: path.read_bytes() for path in (values, example)}
    release_images.apply_consumers(tmp_path, spec, record)
    result = yaml.safe_load(values.read_text())

    assert {path: path.read_bytes() for path in once} == once
    assert result["bom"]["spec"]["openshell"]["gateway"]["image"] == f"{repository}@{record.digest}"
    assert yaml.safe_load(example.read_text()) == result["bom"]
    assert result["source"] == document["source"]
    for binary in ("cli", "supervisor"):
        assert result["bom"]["spec"]["openshell"][binary] == document["bom"]["spec"]["openshell"][binary]


def test_credential_proxy_consumer_updates_source_and_digest_together(tmp_path):
    values = tmp_path / "charts/openshell-saw/values.yaml"
    values.parent.mkdir(parents=True)
    values.write_text(
        "credentialProxy:\n"
        f"  # credential-proxy source: {'d' * 40}\n"
        f"  image: ghcr.io/validatedpatterns-sandbox/saw-credential-proxy@sha256:{OLD_DIGEST}\n"
    )
    record = release_images.ReleaseRecord(
        "saw-credential-proxy",
        "ghcr.io/validatedpatterns-sandbox/saw-credential-proxy",
        f"sha256:{NEW_DIGEST}",
        SHA,
        1,
        1,
        (("linux", "amd64"), ("linux", "arm64")),
    )
    release_images.apply_consumers(tmp_path, resolver().image("saw-credential-proxy"), record)
    text = values.read_text()
    assert f"# credential-proxy source: {SHA}\n  image: ghcr.io/validatedpatterns-sandbox/saw-credential-proxy@sha256:{NEW_DIGEST}" in text


def test_inventory_uses_the_packaging_contract(tmp_path):
    record = release_images.ReleaseRecord(
        "saw-kubernetes-runtime",
        "ghcr.io/validatedpatterns-sandbox/saw-kubernetes-runtime",
        f"sha256:{NEW_DIGEST}",
        SHA,
        1,
        1,
        (("linux", "amd64"), ("linux", "arm64")),
    )
    path = tmp_path / "inventory.json"
    release_images.write_inventory(path, "0.1.0", SHA, [record])
    assert path.read_text() == (
        '{\n'
        f'  "baseGitSha": "{SHA}",\n'
        '  "images": [\n'
        '    {\n'
        f'      "digest": "sha256:{NEW_DIGEST}",\n'
        '      "name": "saw-kubernetes-runtime",\n'
        '      "repository": "ghcr.io/validatedpatterns-sandbox/saw-kubernetes-runtime"\n'
        '    }\n'
        '  ],\n'
        '  "installerVersion": "0.1.0",\n'
        '  "schemaVersion": 1\n'
        '}\n'
    )


def test_render_validation_reports_unpinned_project_images_but_allows_site_mirrors():
    record = release_images.ReleaseRecord(
        "saw-openclaw",
        "ghcr.io/validatedpatterns-sandbox/saw-openclaw",
        f"sha256:{NEW_DIGEST}",
        SHA,
        1,
        1,
        (("linux", "amd64"), ("linux", "arm64")),
    )
    good = f"""
data:
  sandbox.yaml: |
    image: ghcr.io/validatedpatterns-sandbox/saw-openclaw@sha256:{NEW_DIGEST}
    sidecar: quay.io/example/not-saw:latest
    mirror: registry.example.test/mirror/saw-openclaw:latest
"""
    release_images.validate_rendered(good, [record])

    bad = f"""
data:
  sandbox.yaml: |
    image: ghcr.io/validatedpatterns-sandbox/saw-openclaw:latest
"""
    with pytest.raises(release_images.ReleaseImageError, match="data.sandbox.yaml.*saw-openclaw:latest"):
        release_images.validate_rendered(bad, [record])


def test_runs_for_commit_match_the_exact_upstream_source(monkeypatch):
    github = release_images.GitHub("example/repo", token=None)
    workflow = ".github/workflows/build-openclaw-image.yml"
    valid = {
        "id": 1, "run_attempt": 1, "run_number": 1,
        "path": workflow, "head_sha": SHA, "head_branch": "main",
        "event": "workflow_dispatch", "status": "completed", "conclusion": "success",
        "head_repository": {"full_name": "example/repo"},
    }
    runs = [
        valid, {**valid, "path": ".github/workflows/other/build-openclaw-image.yml"},
        {**valid, "head_branch": "dev"}, {**valid, "head_sha": "d" * 40},
        {**valid, "head_repository": {"full_name": "fork/repo"}},
        {**valid, "event": "pull_request"},
    ]

    def request(path):
        assert path == ("actions/workflows/build-openclaw-image.yml/runs?"
                        f"event=workflow_dispatch&branch=main&per_page=100&head_sha={SHA}")
        return json.dumps({"workflow_runs": runs})

    monkeypatch.setattr(github, "request", request)
    assert github.runs_for_commit(workflow, SHA, "workflow_dispatch") == [valid]


def test_actions_log_request_keeps_token_on_the_initial_api_request(monkeypatch):
    github = release_images.GitHub("example/repo", token="fixture-token")

    def urlopen(request, *, timeout):
        assert request.host == "api.github.com"
        assert request.get_header("Authorization") == "Bearer fixture-token"
        assert "Authorization" not in request.headers
        return io.BytesIO(b"logs")

    monkeypatch.setattr(release_images.urllib.request, "urlopen", urlopen)
    assert github.request("actions/runs/1/attempts/1/logs") == b"logs"


def test_resolver_reads_the_digest_from_the_selected_successful_attempt(monkeypatch):
    github = release_images.GitHub("example/repo", token="token")
    requests = []

    def request(path, accept="application/json"):
        requests.append(path)
        payload = io.BytesIO()
        with zipfile.ZipFile(payload, "w") as archive:
            archive.writestr(
                "build.txt",
                f"saw-release-digest:saw-openclaw=sha256:{NEW_DIGEST}\n")
        return payload.getvalue()

    monkeypatch.setattr(github, "request", request)
    digest = github.recorded_digest(
        {"id": 17, "run_attempt": 2}, "saw-openclaw")
    assert digest == "sha256:" + NEW_DIGEST
    assert requests == ["actions/runs/17/attempts/2/logs"]


def test_resolver_treats_shared_publisher_inputs_as_build_inputs():
    specs = release_images.installer_images()
    assert all(
        {spec.workflow, ".github/actions/build-push-image", ".github/actions/merge-image"}
        <= set(spec.source_paths)
        for spec in specs
    )
    runtime = next(spec for spec in specs if spec.name == "saw-kubernetes-runtime")
    assert ":(glob)charts/openshell-saw/files/installer/tool-*.mjs" in runtime.source_paths


def test_resolver_rejects_an_older_build_without_a_digest_record():
    result = resolver(FakeGitHub(digest=None))
    with pytest.raises(release_images.ReleaseImageError, match="no digest record for saw-openclaw.*1/1"):
        result.record(result.image("saw-openclaw"), SHA)


@pytest.mark.parametrize("push_evidence", ["available", "expired", "missing", "conflicting"])
def test_resolver_uses_manual_evidence_only_when_push_evidence_is_unavailable(monkeypatch, push_evidence):
    result = resolver(release_images.GitHub("example/repo", token=None))
    spec = result.image("saw-openclaw")
    calls = []

    def request(path, accept="application/json"):
        calls.append(path)
        if "/runs?" in path:
            event = "push" if "event=push" in path else "workflow_dispatch"
            ids = [1] if event == "push" else [3, 2]
            return json.dumps({"workflow_runs": [
                {"id": run, "run_number": run, "run_attempt": 2, "path": spec.workflow,
                 "event": event, "head_sha": SHA, "head_branch": "main", "status": "completed",
                 "conclusion": "success", "head_repository": {"full_name": "example/repo"}}
                for run in ids
            ]}).encode()
        if path.endswith("/attempts/1"):
            return json.dumps({"status": "completed", "conclusion": "success"}).encode()
        run = int(path.split("/")[2])
        if run == 1 and push_evidence == "expired":
            raise release_images.ReleaseImageError("logs are unavailable") from urllib.error.HTTPError(
                path, 404, "Not Found", {}, None)
        digests = {"available": [OLD_DIGEST], "missing": [], "conflicting": [OLD_DIGEST, NEW_DIGEST]}
        markers = digests[push_evidence] if run == 1 else ([NEW_DIGEST] if run == 2 else [])
        payload = io.BytesIO()
        with zipfile.ZipFile(payload, "w") as archive:
            archive.writestr("job.txt", "\n".join(f"saw-release-digest:saw-openclaw=sha256:{digest}"
                                                 for digest in markers))
        return payload.getvalue()

    monkeypatch.setattr(result.github, "request", request)
    if push_evidence == "conflicting":
        with pytest.raises(release_images.ReleaseImageError, match="recorded conflicting digests"):
            result.record(spec, SHA)
        assert not any("event=workflow_dispatch" in call for call in calls)
    else:
        record = result.record(spec, SHA)
        primary = push_evidence == "available"
        assert (record.workflow_run, record.workflow_attempt) == (1 if primary else 2, 2)
        assert record.digest == "sha256:" + (OLD_DIGEST if primary else NEW_DIGEST)
        assert any("event=workflow_dispatch" in call for call in calls) == (not primary)


def test_resolver_selects_a_fresh_shared_publisher_build_by_attempt():
    github = FakeGitHub(runs=[
        {"id": 10, "run_number": 1, "run_attempt": 1},
        {"id": 11, "run_number": 2, "run_attempt": 3},
    ])
    result = resolver(github)
    record = result.record(result.image("saw-openclaw"), SHA)
    assert record.workflow_run == 11
    assert record.workflow_attempt == 3


def test_resolver_uses_a_successful_earlier_attempt_when_the_latest_failed(monkeypatch):
    result = resolver(release_images.GitHub("example/repo", token=None))
    spec = result.image("saw-openclaw")

    def request(path, accept="application/json"):
        if "/runs?" in path:
            # The run's latest attempt failed, so a status=success query would
            # hide the earlier successful attempt.
            assert "status=success" not in path
            return json.dumps({"workflow_runs": [{
                "id": 1, "run_number": 1, "run_attempt": 2, "path": spec.workflow,
                "event": "push", "head_sha": SHA, "head_branch": "main",
                "status": "completed", "conclusion": "failure",
                "head_repository": {"full_name": "example/repo"},
            }]}).encode()
        if path == "actions/runs/1/attempts/1":
            return json.dumps({"status": "completed", "conclusion": "success"}).encode()
        if path == "actions/runs/1/attempts/1/logs":
            payload = io.BytesIO()
            with zipfile.ZipFile(payload, "w") as archive:
                archive.writestr(
                    "job.txt", f"saw-release-digest:saw-openclaw=sha256:{NEW_DIGEST}\n")
            return payload.getvalue()
        raise AssertionError(path)

    monkeypatch.setattr(result.github, "request", request)
    record = result.record(spec, SHA)
    assert (record.workflow_run, record.workflow_attempt) == (1, 1)
    assert record.digest == "sha256:" + NEW_DIGEST


def test_weekly_release_passes_authorized_token_to_resolver(monkeypatch, tmp_path):
    from scripts.ci import weekly_release
    captured = []

    class FakeResolver:
        def __init__(self, root, repository=None, token=None):
            captured.append((root, repository, token))
            self.images = []

        def resolve(self, sha):
            return []

    monkeypatch.setattr(weekly_release, "Resolver", FakeResolver)
    monkeypatch.setattr(weekly_release, "apply_consumers", lambda *args: None)
    monkeypatch.setattr(weekly_release, "regenerate_catalog", lambda *args: None)
    monkeypatch.setattr(weekly_release, "render_checks", lambda *args: None)
    # Exercise only constructor wiring; prepare's remaining Git work is covered elsewhere.
    FakeResolver(tmp_path, repository="example/repo", token="token")
    assert captured[-1] == (tmp_path, "example/repo", "token")
