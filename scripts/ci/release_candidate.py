"""Shared validation for a SAW installer release candidate."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

SHA_RE = re.compile(r"^[0-9a-f]{40}$")
DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
SEMVER_RE = re.compile(
    r"^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)"
    r"(?:-[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?$"
)
FIELDS = {
    "schemaVersion", "installerVersion", "baseGitSha", "candidateGitSha",
    "packageWorkflowRun", "packageWorkflowAttempt", "artifactId", "archiveSha256", "images",
}


class CandidateError(Exception):
    pass


def load_candidate(
    path: Path,
    *,
    expected_sha: str | None = None,
    package_workflow_run: int | None = None,
) -> dict[str, Any]:
    try:
        candidate = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise CandidateError(f"cannot read candidate metadata {path}: {exc}") from exc
    if not isinstance(candidate, dict):
        raise CandidateError("candidate metadata must be a JSON object")
    if set(candidate) != FIELDS:
        missing = sorted(FIELDS - set(candidate))
        extra = sorted(set(candidate) - FIELDS)
        raise CandidateError(
            f"candidate metadata fields are invalid; missing={missing}, extra fields={extra}")
    if candidate["schemaVersion"] != 1:
        raise CandidateError("candidate metadata schema version must be 1")
    if not isinstance(candidate["installerVersion"], str) or not SEMVER_RE.fullmatch(candidate["installerVersion"]):
        raise CandidateError("candidate metadata has an invalid installerVersion")
    for key in ("packageWorkflowRun", "packageWorkflowAttempt"):
        if not isinstance(candidate[key], int) or candidate[key] < 1:
            raise CandidateError(f"candidate metadata has an invalid {key}")
    if not isinstance(candidate["artifactId"], str) or not candidate["artifactId"]:
        raise CandidateError("candidate metadata has an invalid artifactId")
    for key in ("baseGitSha", "candidateGitSha"):
        if not isinstance(candidate[key], str) or not SHA_RE.fullmatch(candidate[key]):
            raise CandidateError(f"candidate metadata has an invalid {key}")
    if not isinstance(candidate["archiveSha256"], str) or not DIGEST_RE.fullmatch(candidate["archiveSha256"]):
        raise CandidateError("candidate metadata has an invalid archive checksum")
    if expected_sha is not None and candidate["candidateGitSha"] != expected_sha:
        raise CandidateError(
            f"candidate Git SHA {candidate['candidateGitSha']} does not match {expected_sha}")
    if (package_workflow_run is not None and
            candidate["packageWorkflowRun"] != package_workflow_run):
        raise CandidateError(
            f"package workflow run {candidate['packageWorkflowRun']} does not match {package_workflow_run}")
    if not isinstance(candidate["images"], list) or not candidate["images"]:
        raise CandidateError("candidate metadata must contain at least one image")
    for image in candidate["images"]:
        if not isinstance(image, dict) or set(image) != {"name", "repository", "digest"}:
            raise CandidateError("candidate image entries must have exactly name, repository, and digest")
        if not all(isinstance(image[key], str) and image[key] for key in image):
            raise CandidateError("candidate image fields must be non-empty strings")
        if not DIGEST_RE.fullmatch(image["digest"]):
            raise CandidateError(f"image {image['name']} has an invalid digest")
    return candidate


def archive_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as archive:
        for block in iter(lambda: archive.read(1024 * 1024), b""):
            digest.update(block)
    return "sha256:" + digest.hexdigest()


def verify_archive(candidate: dict[str, Any], archive: Path) -> None:
    if not archive.is_file():
        raise CandidateError(f"candidate archive {archive} is missing")
    if archive_sha256(archive) != candidate["archiveSha256"]:
        raise CandidateError(
            f"archive checksum does not match {candidate['archiveSha256']}")
