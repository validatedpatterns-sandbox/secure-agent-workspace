#!/usr/bin/env python3
"""Prepare the upstream weekly SAW installer release PR."""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import urllib.request
from pathlib import Path
from typing import Any

import yaml

try:
    from .release_images import (ReleaseRecord, Resolver, apply_consumers,
                            regenerate_catalog, render_checks)
except ImportError:  # Direct script execution
    from release_images import (ReleaseRecord, Resolver, apply_consumers,
                            regenerate_catalog, render_checks)

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_BRANCH = "main"
RELEASE_BRANCH = "release/weekly"
SHA = re.compile(r"[0-9a-f]{40}")
VERSION = re.compile(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)"
                     r"(?:-[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?"
                     r"(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?")


class WeeklyReleaseError(Exception):
    pass


def version_precedence(version: str) -> tuple[tuple[int, int, int], bool, tuple[tuple[int, int | str], ...]]:
    core, _, prerelease = version.split("+", 1)[0].partition("-")
    major, minor, patch = (int(number) for number in core.split("."))
    identifiers = tuple((0, int(part)) if part.isdigit() else (1, part)
                        for part in prerelease.split(".")) if prerelease else ()
    return (major, minor, patch), not prerelease, identifiers


class GitHub:
    def __init__(self, repository: str, token: str):
        self.repository = repository
        self.token = token

    def request(self, method: str, path: str, payload: dict[str, Any] | None = None) -> Any:
        request = urllib.request.Request(
            f"https://api.github.com/repos/{self.repository}/{path.lstrip('/')}",
            data=json.dumps(payload).encode() if payload is not None else None,
            method=method,
            headers={
                "Authorization": f"Bearer {self.token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
                "Content-Type": "application/json",
                "User-Agent": "saw-weekly-release",
            },
        )
        with urllib.request.urlopen(request, timeout=30) as response:
            body = response.read()
        return json.loads(body) if body else {}

    def open_pr(self, branch: str) -> dict[str, Any] | None:
        owner = self.repository.split("/", 1)[0]
        pulls = self.request("GET", f"pulls?state=open&head={owner}:{branch}&base={DEFAULT_BRANCH}")
        return pulls[0] if pulls else None

    def latest_merged_version(self, branch: str) -> str | None:
        owner = self.repository.split("/", 1)[0]
        versions = set()
        page = 1
        while True:
            pulls = self.request("GET", f"pulls?state=closed&head={owner}:{branch}&base={DEFAULT_BRANCH}"
                                 f"&per_page=100&page={page}")
            for pull in pulls:
                tag = pull.get("title", "").rsplit(" ", 1)[-1]
                if pull.get("merged_at") and tag.startswith("v") and VERSION.fullmatch(tag[1:]):
                    versions.add(tag[1:])
            if len(pulls) < 100:
                return max(versions, key=version_precedence, default=None)
            page += 1

    def tagged_versions(self) -> set[str]:
        refs = self.request("GET", "git/matching-refs/tags/")
        versions = (item["ref"].removeprefix("refs/tags/v") for item in refs)
        return {version for version in versions if VERSION.fullmatch(version)}

    def update_pr(self, number: int, title: str, body: str) -> None:
        self.request("PATCH", f"pulls/{number}", {"title": title, "body": body})


def update_chart_version(path: Path, version: str) -> None:
    if not VERSION.fullmatch(version):
        raise WeeklyReleaseError(f"invalid installer version: {version}")
    chart = yaml.safe_load(path.read_text())
    chart["version"] = version
    path.write_text(yaml.safe_dump(chart, sort_keys=False), encoding="utf-8")


def write_release_inventory(path: Path, version: str, base_sha: str,
                            records: list[ReleaseRecord]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "schemaVersion": 1,
        "installerVersion": version,
        "baseGitSha": base_sha,
        "images": [
            {"name": item.name, "repository": item.repository, "digest": item.digest}
            for item in records
        ],
    }, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def old_digests(path: Path) -> dict[str, str]:
    try:
        candidate = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return {item["name"]: item["digest"] for item in candidate.get("images", [])
            if isinstance(item, dict)}


def pr_body(version: str, base_sha: str, candidate_sha: str,
            records: list[ReleaseRecord], previous: dict[str, str],
            repository: str) -> str:
    lines = [
        "## Weekly SAW installer release",
        "",
        f"- Installer version: `{version}`",
        f"- Candidate base SHA: `{base_sha}`",
        f"- Candidate PR head SHA: `{candidate_sha}`",
        "",
        "### Image digests",
        "",
        "| Image | Old digest | New digest | Publishing attempt |",
        "| --- | --- | --- | --- |",
    ]
    for item in records:
        old = previous.get(item.name, "not pinned")
        attempt = (f"https://github.com/{repository}/actions/runs/"
                   f"{item.workflow_run}/attempts/{item.workflow_attempt}")
        lines.append(f"| `{item.name}` | `{old}` → `{item.digest}` | [run]({attempt}) |")
    lines.extend([
        "",
        "Package CI uploads the candidate archive and metadata from this exact PR head.",
        "Release E2E gates publication; it does not gate merging this PR.",
    ])
    return "\n".join(lines) + "\n"


def validate_version_reservation(
    version: str,
    open_pull: dict[str, Any] | None,
    merged_version: str | None,
    tagged_versions: set[str],
) -> None:
    tag = "v" + version
    actual = open_pull.get("title", "").rsplit(" ", 1)[-1] if open_pull else ""
    if open_pull and tag != actual:
        raise WeeklyReleaseError(
            f"open release PR already uses {actual or 'unknown'}; rerun with that version")
    if version in tagged_versions:
        raise WeeklyReleaseError(f"{tag} is already published; choose a new version")
    if version == merged_version:
        raise WeeklyReleaseError(
            f"merged {tag} candidate is awaiting publication; do not prepare a new candidate")
    reserved_versions = tagged_versions | ({merged_version} if merged_version else set())
    latest = max(reserved_versions, key=version_precedence, default=None)
    if latest is not None and version_precedence(version) <= version_precedence(latest):
        raise WeeklyReleaseError(f"installer version {tag} must be newer than v{latest}")


def run(root: Path, command: list[str]) -> str:
    result = subprocess.run(command, cwd=root, capture_output=True, text=True)
    if result.returncode:
        raise WeeklyReleaseError(f"command failed: {' '.join(command)}\n{result.stderr.strip()}")
    return result.stdout.strip()


def open_candidate_sha(pull: dict[str, Any] | None) -> str | None:
    if pull is None:
        return None
    sha = (pull.get("head") or {}).get("sha")
    if not isinstance(sha, str) or not SHA.fullmatch(sha):
        raise WeeklyReleaseError("open release PR has no valid head SHA")
    return sha


def prepare(
    root: Path,
    version: str,
    base_ref: str,
    repository: str,
    token: str,
    dry_run: bool = False,
) -> int:
    if not VERSION.fullmatch(version):
        raise WeeklyReleaseError(f"invalid installer version: {version}")
    if run(root, ["git", "status", "--porcelain"]):
        raise WeeklyReleaseError("working directory must be clean before preparing a release PR")
    base_sha = run(root, ["git", "rev-parse", "--verify", "--end-of-options", f"{base_ref}^{{commit}}"])
    if not SHA.fullmatch(base_sha):
        raise WeeklyReleaseError(f"cannot resolve base ref {base_ref}")
    upstream_main = run(root, ["git", "rev-parse", "--verify", f"refs/remotes/origin/{DEFAULT_BRANCH}^{{commit}}"])
    ancestry = subprocess.run(["git", "merge-base", "--is-ancestor", base_sha, upstream_main],
                              cwd=root, capture_output=True)
    if ancestry.returncode:
        raise WeeklyReleaseError(f"release base {base_sha} must be reachable from upstream {DEFAULT_BRANCH}")

    github = GitHub(repository, token)
    open_pull = github.open_pr(RELEASE_BRANCH)
    merged_version = github.latest_merged_version(RELEASE_BRANCH)
    validate_version_reservation(version, open_pull, merged_version, github.tagged_versions())
    open_sha = open_candidate_sha(open_pull)

    if open_sha:
        known = subprocess.run(["git", "cat-file", "-e", f"{open_sha}^{{commit}}"],
                               cwd=root, capture_output=True)
        if known.returncode:
            run(root, ["git", "fetch", "--no-tags", "origin", open_sha])

    inventory_path = root / "charts/saw-installer/release-inventory.json"
    previous = old_digests(inventory_path)
    resolver = Resolver(root, repository=repository, token=token)
    records = resolver.resolve(base_sha)
    run(root, ["git", "checkout", "--detach", base_sha])
    for spec, record in zip(resolver.images, records, strict=True):
        apply_consumers(root, spec, record)
    regenerate_catalog(root)
    render_checks(root, records)
    update_chart_version(root / "charts/saw-installer/Chart.yaml", version)
    write_release_inventory(inventory_path, version, base_sha, records)

    run(root, ["git", "add", "-A"])
    candidate_tree = run(root, ["git", "write-tree"])
    if open_sha and candidate_tree == run(root, ["git", "rev-parse", f"{open_sha}^{{tree}}"]):
        run(root, ["git", "checkout", "--detach", open_sha])
        print(f"Release PR #{open_pull['number']} already has the prepared candidate {open_sha}")
        return 0
    if candidate_tree == run(root, ["git", "rev-parse", f"{base_sha}^{{tree}}"]):
        print("No releasable changes")
        return 0
    run(root, ["git", "commit", "-m", f"chore(release): prepare SAW installer v{version}"])
    if dry_run:
        return 0

    release_ref = f"refs/heads/{RELEASE_BRANCH}"
    existing = run(root, ["git", "ls-remote", "--heads", "origin", release_ref]).split()
    remote_sha = existing[0] if existing else ""
    if open_sha and open_sha != remote_sha:
        raise WeeklyReleaseError("release branch moved during preparation; retry with the new head")
    run(root, ["git", "push", f"--force-with-lease={release_ref}:{remote_sha}",
               "origin", f"HEAD:{release_ref}"])

    candidate_sha = run(root, ["git", "rev-parse", "HEAD"])
    if not SHA.fullmatch(candidate_sha):
        raise WeeklyReleaseError("cannot determine the prepared PR head SHA")
    title = f"chore(release): SAW installer v{version}"
    body = pr_body(version, base_sha, candidate_sha, records, previous, repository)
    pull = github.open_pr(RELEASE_BRANCH)
    if pull is None:
        github.request("POST", "pulls", {
            "title": title, "body": body, "head": RELEASE_BRANCH,
            "base": DEFAULT_BRANCH,
        })
    else:
        github.update_pr(pull["number"], title, body)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", required=True)
    parser.add_argument("--base-ref", default=DEFAULT_BRANCH)
    parser.add_argument("--repository", default=os.environ.get("GITHUB_REPOSITORY", ""))
    parser.add_argument("--root", type=Path, default=ROOT, help=argparse.SUPPRESS)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    try:
        token = os.environ.get("RELEASE_PUSH_TOKEN", "").strip()
        if args.dry_run:
            token = token or os.environ.get("GH_TOKEN", "").strip()
            if not token:
                raise WeeklyReleaseError("GH_TOKEN or RELEASE_PUSH_TOKEN is required for dry runs")
        elif not token:
            raise WeeklyReleaseError("RELEASE_PUSH_TOKEN is required for non-dry runs")
        if not args.repository:
            raise WeeklyReleaseError("GITHUB_REPOSITORY is required")
        return prepare(args.root, args.version, args.base_ref, args.repository,
                       token, args.dry_run)
    except Exception as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
