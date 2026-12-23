import hashlib
import json
from pathlib import Path

import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import scripts.ci.release_candidate as release_candidate


SHA = "a" * 40
DIGEST = "sha256:" + "b" * 64


def metadata(**updates):
    value = {
        "schemaVersion": 1,
        "installerVersion": "0.1.0",
        "baseGitSha": SHA,
        "candidateGitSha": SHA,
        "packageWorkflowRun": 123,
        "packageWorkflowAttempt": 1,
        "artifactId": "saw-installer-candidate",
        "archiveSha256": "sha256:" + "c" * 64,
        "images": [{"name": "example", "repository": "ghcr.io/example/example", "digest": DIGEST}],
    }
    value.update(updates)
    return value


def test_load_candidate_rejects_extra_fields(tmp_path):
    path = tmp_path / "candidate.json"
    path.write_text(json.dumps({**metadata(), "unexpected": True}))
    with pytest.raises(release_candidate.CandidateError, match="extra fields"):
        release_candidate.load_candidate(path)


def test_load_candidate_rejects_mismatched_candidate_or_package_run(tmp_path):
    path = tmp_path / "candidate.json"
    path.write_text(json.dumps(metadata()))
    with pytest.raises(release_candidate.CandidateError, match="candidate Git SHA"):
        release_candidate.load_candidate(path, expected_sha="d" * 40)
    with pytest.raises(release_candidate.CandidateError, match="package workflow run"):
        release_candidate.load_candidate(path, package_workflow_run=456)


def test_verify_archive_accepts_only_exact_candidate_bytes(tmp_path):
    archive = tmp_path / "installer.tgz"
    archive.write_bytes(b"candidate")
    checksum = "sha256:" + hashlib.sha256(b"candidate").hexdigest()
    candidate = metadata(archiveSha256=checksum)
    release_candidate.verify_archive(candidate, archive)
    archive.write_bytes(b"changed")
    with pytest.raises(release_candidate.CandidateError, match="archive checksum"):
        release_candidate.verify_archive(candidate, archive)


def test_load_candidate_rejects_invalid_version_workflow_identity_and_artifact(tmp_path):
    path = tmp_path / "candidate.json"
    for key, value in (
        ("installerVersion", "../escape"),
        ("packageWorkflowRun", 0),
        ("packageWorkflowAttempt", 0),
        ("artifactId", ""),
    ):
        path.write_text(json.dumps(metadata(**{key: value})))
        with pytest.raises(release_candidate.CandidateError, match=key):
            release_candidate.load_candidate(path)
