#!/usr/bin/env python3
"""Publish the exact SAW installer archive that passed release E2E."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shlex
import sys
import subprocess
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

try:
    from . import release_handoff
    from .release_candidate import CandidateError, load_candidate, verify_archive
except ImportError:  # Direct script execution
    import release_handoff
    from release_candidate import CandidateError, load_candidate, verify_archive

ROOT = Path(__file__).resolve().parents[2]
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
QUALIFICATION_MODES = ("vm", "container", "kata")


def parse_e2e_selection(raw: str) -> dict[str, dict[str, Any]]:
    """Parse the mode-to-E2E-run mapping passed by the qualification chain."""
    try:
        selection = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise PublishError(f"E2E selection is not valid JSON: {exc}") from exc
    if not isinstance(selection, dict) or set(selection) != set(QUALIFICATION_MODES):
        raise PublishError(
            "E2E selection must cover exactly the vm, container, and kata qualification modes")
    parsed: dict[str, dict[str, Any]] = {}
    for mode, item in selection.items():
        if not isinstance(item, dict):
            raise PublishError(f"E2E selection for {mode} is invalid")
        try:
            run, attempt = int(item["e2e_run"]), int(item["e2e_attempt"])
        except (KeyError, TypeError, ValueError) as exc:
            raise PublishError(f"E2E selection for {mode} has no valid run and attempt") from exc
        artifact = item.get("e2e_artifact")
        if run < 1 or attempt < 1 or not isinstance(artifact, str) or not artifact:
            raise PublishError(f"E2E selection for {mode} is invalid")
        parsed[mode] = {"run": run, "attempt": attempt, "artifact": artifact}
    return parsed


class PublishError(Exception):
    pass


class Git:
    def __init__(self, root: Path = ROOT):
        self.root = root

    def tree(self, sha: str) -> str:
        result = subprocess.run(
            ["git", "rev-parse", f"{sha}^{{tree}}"], cwd=self.root,
            capture_output=True, text=True)
        if result.returncode or not result.stdout.strip():
            raise PublishError(f"cannot determine the tree for {sha}")
        return result.stdout.strip()

    def contains(self, ancestor: str, descendant: str) -> bool:
        return subprocess.run(
            ["git", "merge-base", "--is-ancestor", ancestor, descendant], cwd=self.root,
            capture_output=True).returncode == 0


class GitHub:
    def __init__(self, repository: str, token: str):
        self.repository = repository
        self.token = token

    def request(self, method: str, path: str, payload: bytes | None = None,
                accept: str = "application/vnd.github+json", content_type: str | None = None):
        headers = {
            "Accept": accept,
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "saw-installer-publication",
        }
        if content_type:
            headers["Content-Type"] = content_type
        request = urllib.request.Request(
            f"https://api.github.com/repos/{self.repository}/{path.lstrip('/')}",
            data=payload, method=method, headers=headers)
        request.add_unredirected_header("Authorization", f"Bearer {self.token}")
        with urllib.request.urlopen(request, timeout=30) as response:
            body = response.read()
        return json.loads(body) if body else {}

    def ref_object(self, tag: str) -> str | None:
        try:
            ref = self.request("GET", f"git/ref/tags/{tag}")
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return None
            raise
        return ref.get("object", {}).get("sha")

    def create_ref(self, tag: str, merge_sha: str) -> None:
        self.request("POST", "git/refs", json.dumps({
            "ref": f"refs/tags/{tag}", "sha": merge_sha,
        }).encode(), content_type="application/json")

    def release_by_tag(self, tag: str) -> dict[str, Any] | None:
        try:
            return self.request("GET", f"releases/tags/{tag}")
        except urllib.error.HTTPError as exc:
            if exc.code != 404:
                raise
        for page in range(1, 101):
            releases = self.request("GET", f"releases?per_page=100&page={page}")
            for release in releases:
                if release.get("tag_name") == tag:
                    return release
            if len(releases) < 100:
                return None
        raise PublishError("release lookup did not finish")

    def create_release(self, tag: str, merge_sha: str, body: str, draft: bool) -> dict[str, Any]:
        return self.request("POST", "releases", json.dumps({
            "tag_name": tag, "target_commitish": merge_sha, "name": f"SAW installer {tag}",
            "body": body, "draft": draft,
        }).encode(), content_type="application/json")

    def asset(self, release: dict[str, Any], name: str) -> dict[str, Any] | None:
        return next((item for item in release.get("assets", []) if item.get("name") == name), None)

    def asset_digest(self, release: dict[str, Any], asset: dict[str, Any]) -> str:
        digest = str(asset.get("digest") or "")
        if digest:
            return digest
        request = urllib.request.Request(
            f"https://api.github.com/repos/{self.repository}/releases/assets/{asset['id']}",
            headers={"Accept": "application/octet-stream"})
        request.add_unredirected_header("Authorization", f"Bearer {self.token}")
        with urllib.request.urlopen(request, timeout=120) as response:
            content = response.read()
        return "sha256:" + hashlib.sha256(content).hexdigest()

    def upload_asset(self, release: dict[str, Any], path: Path) -> None:
        upload_url = release["upload_url"].split("{", 1)[0]
        request = urllib.request.Request(
            f"{upload_url}?name={path.name}", data=path.read_bytes(), method="POST",
            headers={
                "Content-Type": "application/gzip",
                "Content-Length": str(path.stat().st_size),
            })
        request.add_unredirected_header("Authorization", f"Bearer {self.token}")
        with urllib.request.urlopen(request, timeout=120):
            pass

    def update_release(self, release: dict[str, Any], body: str, draft: bool) -> None:
        self.request("PATCH", f"releases/{release['id']}", json.dumps({
            "body": body, "draft": draft,
        }).encode(), content_type="application/json")


class Publisher:
    def __init__(
        self, git: Git, github: GitHub, candidate: dict[str, Any], archive: Path,
        package_attempt: int, package_artifact: str,
        e2e_selection: dict[str, dict[str, Any]],
    ):
        self.git = git
        self.github = github
        self.candidate = candidate
        self.archive = archive
        self.package_attempt = package_attempt
        self.package_artifact = package_artifact
        self.e2e_selection = e2e_selection

    def release_body(self, e2e_urls: dict[str, str]) -> str:
        images = "\n".join(
            f"- `{item['repository']}@{item['digest']}`" for item in self.candidate["images"])
        archive = shlex.quote(self.archive.name)
        checksum = self.candidate["archiveSha256"].removeprefix("sha256:")
        repository = self.github.repository
        server = os.environ.get("GITHUB_SERVER_URL", "https://github.com")
        revision = self.candidate["candidateGitSha"]
        return (
            "## SAW installer\n\n"
            f"Download `{self.archive.name}` and run the commands below. Set `SITE_VALUES` to the absolute "
            "path of your site values file and choose `vm`, `container`, or `kata` for `MODE`. "
            f"Review [operator prerequisites]({server}/{repository}/blob/{revision}/docs/saw-installer.md"
            "#operator-supplied-prerequisites). If your site uses an image mirror, configure it "
            "to serve the images at the pinned digests listed below.\n\n"
            "```bash\n"
            f"printf '%s  %s\\n' '{checksum}' {archive} | sha256sum --check &&\n"
            f"tar -xzf {archive} &&\n"
            "cd saw-installer &&\n"
            "MODE=vm SITE_VALUES=/path/to/site-values.yaml \\\n"
            f"GLOBAL_REPO_URL={server}/{repository}.git \\\n"
            f"GLOBAL_TARGET_REVISION={revision} \\\n"
            "bash files/install.sh\n"
            "```\n\n"
            f"- Candidate SHA: `{revision}`\n"
            f"- Archive SHA-256: `{self.candidate['archiveSha256']}`\n"
            + "".join(f"- E2E ({mode}): {e2e_urls[mode]}\n" for mode in QUALIFICATION_MODES)
            + "\n## Image digests\n\n" + images + "\n"
        )

    def eligible(self, merge_sha: str, e2e_results: dict[str, Any],
                 e2e_urls: dict[str, str]) -> None:
        if not SHA_RE.fullmatch(merge_sha):
            raise PublishError("accepted merge SHA is invalid")
        verify_archive(self.candidate, self.archive)
        if self.candidate["packageWorkflowAttempt"] != self.package_attempt:
            raise PublishError("package workflow attempt does not match candidate metadata")
        if self.candidate["artifactId"] != self.package_artifact:
            raise PublishError("package artifact does not match candidate metadata")
        if set(e2e_results) != set(QUALIFICATION_MODES):
            raise PublishError("publication requires a passing E2E result for each "
                               "qualification mode: vm, container, and kata")
        for mode in QUALIFICATION_MODES:
            selected = self.e2e_selection[mode]
            e2e_result = e2e_results[mode]
            if not isinstance(e2e_result, dict):
                raise PublishError(f"{mode} E2E result is invalid")
            expected_e2e = {
                "packageWorkflowRun": self.candidate["packageWorkflowRun"],
                "packageWorkflowAttempt": self.package_attempt,
                "packageArtifactId": self.package_artifact,
                "e2eWorkflowRun": selected["run"],
                "e2eWorkflowAttempt": selected["attempt"],
                "e2eArtifactId": selected["artifact"],
            }
            for key, expected in expected_e2e.items():
                if e2e_result.get(key) != expected:
                    raise PublishError(f"{mode} E2E result {key} does not match the selected run")
            if e2e_result.get("candidateGitSha") != self.candidate["candidateGitSha"]:
                raise PublishError(f"{mode} E2E result candidate SHA does not match")
            if e2e_result.get("archiveSha256") != self.candidate["archiveSha256"]:
                raise PublishError(f"{mode} E2E result checksum does not match")
            if e2e_result.get("e2eRunUrl") != e2e_urls[mode]:
                raise PublishError(f"{mode} E2E result does not belong to the successful E2E run")
            if e2e_result.get("passed") is not True:
                raise PublishError(f"{mode} E2E result is not a pass")
            if (e2e_result.get("qualification") or {}).get("installMode") != mode:
                raise PublishError(f"{mode} E2E result did not qualify mode {mode}")
        if self.git.tree(merge_sha) != self.git.tree(self.candidate["candidateGitSha"]):
            raise PublishError(
                "merge changed the release inputs; repackage and rerun E2E before publishing")
        if not self.git.contains(self.candidate["candidateGitSha"], merge_sha):
            raise PublishError("accepted merge does not retain the qualified source revision")

    def publish(self, merge_sha: str, e2e_results: dict[str, Any],
                e2e_urls: dict[str, str]) -> None:
        self.eligible(merge_sha, e2e_results, e2e_urls)
        tag = "v" + self.candidate["installerVersion"]
        existing = self.github.ref_object(tag)
        if existing is not None and existing != merge_sha:
            raise PublishError(f"tag {tag} points to a different commit; publication stopped")

        release = self.github.release_by_tag(tag)
        asset = self.github.asset(release, self.archive.name) if release is not None else None
        if asset is not None and self.github.asset_digest(release, asset) != self.candidate["archiveSha256"]:
            raise PublishError("release asset checksum conflict; publication stopped")

        body = self.release_body(e2e_urls)
        if existing is None:
            self.github.create_ref(tag, merge_sha)
        if release is None:
            release = self.github.create_release(tag, merge_sha, body, draft=True)
        if asset is None:
            self.github.upload_asset(release, self.archive)
        self.github.update_release(release, body, draft=False)


def selected_artifacts(github: GitHub, branch: str, number: int, candidate_sha: str,
                       merge_sha: str, package_run: int, package_attempt: int,
                       package_artifact: str,
                       e2e_selection: dict[str, dict[str, Any]], *,
                       wait: bool = False) -> tuple[int, dict[str, int], dict[str, str]]:
    def get(path):
        return github.request("GET", path)

    head, merge = release_handoff.merged_release(get, number, github.repository, branch)
    if merge_sha != merge:
        raise PublishError("selected merge is not the accepted merge of the weekly PR")
    package_id = release_handoff.package_artifact(
        get, github.repository, branch, candidate_sha, head, merge, package_run,
        package_attempt, package_artifact)
    e2e_ids: dict[str, int] = {}
    e2e_urls: dict[str, str] = {}
    for mode in QUALIFICATION_MODES:
        selected = e2e_selection[mode]
        attempt = release_handoff.selected_run(
            get, selected["run"], selected["attempt"], release_handoff.E2E, github.repository,
            branch, "workflow_dispatch", wait=wait)
        e2e_id = release_handoff.artifact_id(
            get, selected["run"], selected["attempt"], selected["artifact"],
            release_handoff.E2E_ARTIFACT)
        if e2e_id is None:
            raise PublishError(f"selected {mode} E2E artifact is missing or expired")
        e2e_ids[mode] = e2e_id
        e2e_urls[mode] = attempt["html_url"].split("/attempts/", 1)[0]
    return package_id, e2e_ids, e2e_urls


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--metadata", type=Path)
    parser.add_argument("--archive", type=Path)
    parser.add_argument("--merge-sha", required=True)
    parser.add_argument("--candidate-sha", required=True)
    parser.add_argument("--e2e-result", action="append", default=[], metavar="MODE=PATH",
                        help="path to the release-candidate-result.json of one qualification mode")
    parser.add_argument("--e2e-selection", required=True,
                        help="JSON object of qualification mode to E2E run, attempt and artifact")
    parser.add_argument("--pr-number", required=True, type=int)
    parser.add_argument("--default-branch", required=True)
    parser.add_argument("--package-run", required=True, type=int)
    parser.add_argument("--package-attempt", required=True, type=int)
    parser.add_argument("--package-artifact", required=True)
    parser.add_argument("--resolve", action="store_true")
    parser.add_argument("--root", type=Path, default=ROOT, help=argparse.SUPPRESS)
    parser.add_argument("--repository", default=os.environ.get("GITHUB_REPOSITORY", ""))
    parser.add_argument("--token-env", default="GH_TOKEN")
    args = parser.parse_args(argv)
    try:
        token = os.environ.get(args.token_env, "")
        if not args.repository or not token:
            raise PublishError("GITHUB_REPOSITORY and the API token are required")
        github = GitHub(args.repository, token)
        selection = parse_e2e_selection(args.e2e_selection)
        package_id, e2e_ids, e2e_urls = selected_artifacts(
            github, args.default_branch, args.pr_number, args.candidate_sha, args.merge_sha,
            args.package_run, args.package_attempt, args.package_artifact, selection,
            wait=args.resolve)
        if args.resolve:
            with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
                print(f"package_id={package_id}", file=output)
                for mode in QUALIFICATION_MODES:
                    print(f"{mode}_e2e_id={e2e_ids[mode]}", file=output)
            return 0

        e2e_results: dict[str, Any] = {}
        for entry in args.e2e_result:
            mode, separator, path = entry.partition("=")
            if not separator or mode not in QUALIFICATION_MODES:
                raise PublishError(f"invalid E2E result argument: {entry}")
            if mode in e2e_results:
                raise PublishError(f"duplicate E2E result for {mode}")
            e2e_results[mode] = json.loads(Path(path).read_text(encoding="utf-8"))
        if args.metadata is None or args.archive is None or not e2e_results:
            raise PublishError("publication requires the package archive, metadata and E2E results")
        candidate = load_candidate(
            args.metadata, expected_sha=args.candidate_sha, package_workflow_run=args.package_run)
        publisher = Publisher(
            Git(args.root), github, candidate, args.archive,
            args.package_attempt, args.package_artifact, selection)
        publisher.publish(args.merge_sha, e2e_results, e2e_urls)
        return 0
    except (CandidateError, PublishError, OSError, RuntimeError, KeyError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
