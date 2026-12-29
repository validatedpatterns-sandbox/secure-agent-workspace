import hashlib
import io
import json
import subprocess
import tarfile
from pathlib import Path

import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import scripts.ci.publish_installer as publisher


SHA = "a" * 40
MERGE_SHA = "b" * 40
DIGEST = "sha256:" + "c" * 64
ARCHIVE_BYTES = b"archive"
CHECKSUM = "sha256:" + hashlib.sha256(ARCHIVE_BYTES).hexdigest()
RUN_URL = "https://github.com/example/repo/actions/runs/789"


def candidate():
    return {
        "schemaVersion": 1,
        "installerVersion": "0.1.0",
        "baseGitSha": SHA,
        "candidateGitSha": SHA,
        "packageWorkflowRun": 123,
        "packageWorkflowAttempt": 1,
        "artifactId": "saw-installer-candidate",
        "archiveSha256": CHECKSUM,
        "images": [{
            "name": "example", "repository": "ghcr.io/example/example", "digest": DIGEST,
        }],
    }


def e2e_result(**updates):
    value = {
        "schemaVersion": 1,
        "candidateGitSha": SHA,
        "archiveSha256": CHECKSUM,
        "installerVersion": "0.1.0",
        "baseGitSha": SHA,
        "packageWorkflowRun": 123,
        "packageWorkflowAttempt": 1,
        "packageArtifactId": "saw-installer-candidate",
        "e2eWorkflowRun": 789,
        "e2eWorkflowAttempt": 1,
        "e2eArtifactId": "pattern-e2e-results",
        "e2eRunUrl": RUN_URL,
        "passed": True,
    }
    value.update(updates)
    return value


def selection():
    return {mode: {"run": 789, "attempt": 1, "artifact": "pattern-e2e-results"}
            for mode in publisher.QUALIFICATION_MODES}


def all_results(**updates):
    results = {}
    for mode in publisher.QUALIFICATION_MODES:
        result = e2e_result(qualification={"installMode": mode})
        result.update(updates)
        results[mode] = result
    return results


def urls():
    return {mode: RUN_URL for mode in publisher.QUALIFICATION_MODES}


class FakeGit:
    def tree(self, sha):
        return "release-tree"

    def contains(self, ancestor, descendant):
        return True


class FakeGitHub:
    repository = "example/repo"

    def __init__(self, ref=None, release=None, asset_digest=None):
        self.ref = ref
        self.release = release
        self.configured_asset_digest = asset_digest
        self.created_ref = None
        self.created_release = None
        self.uploads = []
        self.updated = []

    def ref_object(self, tag):
        return self.ref

    def create_ref(self, tag, merge_sha):
        self.created_ref = (f"refs/tags/{tag}", merge_sha)

    def release_by_tag(self, tag):
        return self.release

    def create_release(self, tag, merge_sha, body, draft):
        self.created_release = (tag, merge_sha, body, draft)
        self.release = {"id": 1, "tag_name": tag, "draft": draft, "assets": []}
        return self.release

    def asset(self, release, name):
        for item in release.get("assets", []):
            if item["name"] == name:
                return item
        return None

    def asset_digest(self, release, asset):
        return self.configured_asset_digest or asset["digest"]

    def upload_asset(self, release, path):
        self.uploads.append((release["id"], path))
        release.setdefault("assets", []).append({
            "id": 3, "name": path.name,
            "digest": "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest(),
        })

    def update_release(self, release, body, draft):
        self.updated.append((release["id"], body, draft))


def test_publication_blocks_until_a_matching_e2e_pass_and_tree_are_verified(tmp_path):
    archive = tmp_path / "installer.tgz"
    archive.write_bytes(ARCHIVE_BYTES)
    job = publisher.Publisher(FakeGit(), FakeGitHub(), candidate(), archive, 1, "saw-installer-candidate", selection())
    with pytest.raises(publisher.PublishError, match="E2E result is not a pass"):
        job.publish(MERGE_SHA, all_results(passed=False), urls())
    assert job.github.created_ref is None

    class ChangedTree(FakeGit):
        def tree(self, sha):
            return f"tree-{sha}-changed" if sha == MERGE_SHA else f"tree-{sha}"

    job = publisher.Publisher(ChangedTree(), FakeGitHub(), candidate(), archive, 1, "saw-installer-candidate", selection())
    with pytest.raises(publisher.PublishError, match="merge changed the release inputs"):
        job.publish(MERGE_SHA, all_results(), urls())
    assert job.github.created_ref is None


def test_publication_resumes_an_interrupted_draft_and_is_repeat_safe(tmp_path):
    archive = tmp_path / "installer.tgz"
    archive.write_bytes(ARCHIVE_BYTES)
    github = FakeGitHub(release={"id": 1, "tag_name": "v0.1.0", "draft": True, "assets": []})
    job = publisher.Publisher(FakeGit(), github, candidate(), archive, 1, "saw-installer-candidate", selection())
    job.publish(MERGE_SHA, all_results(), urls())
    assert github.created_ref == ("refs/tags/v0.1.0", MERGE_SHA)
    assert github.uploads == [(1, archive)]
    assert github.updated[-1][2] is False

    job.publish(MERGE_SHA, all_results(), urls())
    assert len(github.uploads) == 1


@pytest.mark.parametrize("draft", [True, False])
def test_publication_stops_on_conflicting_tag_or_checksum(tmp_path, draft):
    archive = tmp_path / "installer.tgz"
    archive.write_bytes(ARCHIVE_BYTES)
    conflicting_tag = FakeGitHub(ref="c" * 40)
    job = publisher.Publisher(FakeGit(), conflicting_tag, candidate(), archive, 1, "saw-installer-candidate", selection())
    with pytest.raises(publisher.PublishError, match="tag v0.1.0 points to a different commit"):
        job.publish(MERGE_SHA, all_results(), urls())

    bad_asset = {
        "id": 2, "name": "installer.tgz",
        "digest": "sha256:" + "d" * 64,
    }
    bad_checksum = FakeGitHub(
        release={"id": 1, "tag_name": "v0.1.0", "draft": draft, "assets": [bad_asset]},
    )
    job = publisher.Publisher(FakeGit(), bad_checksum, candidate(), archive, 1, "saw-installer-candidate", selection())
    with pytest.raises(publisher.PublishError, match="release asset checksum conflict"):
        job.publish(MERGE_SHA, all_results(), urls())
    assert bad_checksum.created_ref is None
    assert bad_checksum.uploads == bad_checksum.updated == []


def test_asset_download_keeps_token_on_the_initial_api_request(monkeypatch):
    github = publisher.GitHub("example/repo", "fixture-token")

    def urlopen(request, *, timeout):
        assert request.host == "api.github.com"
        assert request.get_header("Authorization") == "Bearer fixture-token"
        assert "Authorization" not in request.headers
        return io.BytesIO(ARCHIVE_BYTES)

    monkeypatch.setattr(publisher.urllib.request, "urlopen", urlopen)
    assert github.asset_digest({}, {"id": 1}) == CHECKSUM


@pytest.mark.parametrize("checksum_matches", [True, False])
def test_release_notes_install_commands_verify_the_asset_before_installing(tmp_path, checksum_matches):
    source = tmp_path / "source"
    installer = source / "files/install.sh"
    installer.parent.mkdir(parents=True)
    installer.write_text('printf "%s\\n" "$GLOBAL_TARGET_REVISION" > installed-revision\n')
    archive = tmp_path / "saw-installer-0.1.0.tgz"
    with tarfile.open(archive, "w:gz") as package:
        package.add(source, arcname="saw-installer")
    metadata = candidate()
    if checksum_matches:
        metadata["archiveSha256"] = "sha256:" + hashlib.sha256(archive.read_bytes()).hexdigest()
    job = publisher.Publisher(FakeGit(), FakeGitHub(), metadata, archive, 1,
                              "saw-installer-candidate", selection())
    commands = job.release_body(urls()).split("```bash\n", 1)[1].split("```", 1)[0]
    result = subprocess.run(["bash"], input=commands, cwd=tmp_path, text=True, capture_output=True)
    extracted = tmp_path / "saw-installer"
    assert (result.returncode == 0) is checksum_matches, result.stderr
    assert extracted.exists() is checksum_matches
    if checksum_matches:
        assert (extracted / "installed-revision").read_text().strip() == SHA



def test_publication_requires_an_e2e_result_for_the_exact_archive(tmp_path):
    archive = tmp_path / "installer.tgz"
    archive.write_bytes(ARCHIVE_BYTES)
    job = publisher.Publisher(FakeGit(), FakeGitHub(), candidate(), archive, 1, "saw-installer-candidate", selection())
    with pytest.raises(publisher.PublishError, match="E2E result checksum does not match"):
        job.publish(MERGE_SHA, all_results(archiveSha256="sha256:" + "e" * 64), urls())


def test_publication_rejects_a_result_that_qualified_a_different_mode(tmp_path):
    archive = tmp_path / "installer.tgz"
    archive.write_bytes(ARCHIVE_BYTES)
    job = publisher.Publisher(
        FakeGit(), FakeGitHub(), candidate(), archive, 1,
        "saw-installer-candidate", selection())
    results = all_results()
    results["vm"] = e2e_result(qualification={"installMode": "container"})
    with pytest.raises(publisher.PublishError, match="did not qualify mode vm"):
        job.publish(MERGE_SHA, results, urls())
    assert job.github.created_ref is None


def test_publication_rejects_a_stale_pass_for_another_candidate(tmp_path):
    archive = tmp_path / "installer.tgz"
    archive.write_bytes(ARCHIVE_BYTES)
    job = publisher.Publisher(
        FakeGit(), FakeGitHub(), candidate(), archive, 1,
        "saw-installer-candidate", selection())
    stale = all_results(candidateGitSha="d" * 40)
    with pytest.raises(publisher.PublishError, match="E2E result candidate SHA does not match"):
        job.publish(MERGE_SHA, stale, urls())
    assert job.github.created_ref is None


def test_release_lookup_resumes_a_draft_and_distinguishes_access_errors(monkeypatch):
    from urllib.error import HTTPError

    github = publisher.GitHub("example/repo", "test-token")
    draft = {"tag_name": "v0.1.0", "draft": True}
    calls = []

    def request(method, path):
        calls.append((method, path))
        if path == "releases/tags/v0.1.0":
            raise HTTPError(path, 404, "missing", {}, None)
        return [draft]

    monkeypatch.setattr(github, "request", request)
    assert github.release_by_tag("v0.1.0") == draft
    assert calls == [
        ("GET", "releases/tags/v0.1.0"), ("GET", "releases?per_page=100&page=1"),
    ]

    def forbidden(method, path):
        raise HTTPError(path, 403, "forbidden", {}, None)

    monkeypatch.setattr(github, "request", forbidden)
    with pytest.raises(HTTPError, match="403"):
        github.release_by_tag("v0.1.0")
    with pytest.raises(HTTPError, match="403"):
        github.ref_object("v0.1.0")


def test_publication_rejects_unreachable_qualified_source_even_with_matching_tree(tmp_path):
    archive = tmp_path / "installer.tgz"
    archive.write_bytes(ARCHIVE_BYTES)

    class SquashedGit(FakeGit):
        def contains(self, ancestor, descendant):
            return False

    job = publisher.Publisher(
        SquashedGit(), FakeGitHub(), candidate(), archive, 1,
        "saw-installer-candidate", selection())
    with pytest.raises(publisher.PublishError, match="does not retain the qualified source"):
        job.publish(MERGE_SHA, all_results(), urls())
    assert job.github.created_ref is None
