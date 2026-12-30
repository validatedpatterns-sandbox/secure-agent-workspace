#!/usr/bin/env python3
"""Trusted GitHub control for a manual Pattern E2E run."""

from __future__ import annotations

import http.client
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

SHA = re.compile(r"^[0-9a-f]{40}$")


class ApiError(RuntimeError):
    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


def ref_creation_error_details(error: urllib.error.HTTPError, token: str) -> str:
    request_id = error.headers.get("X-GitHub-Request-Id") if error.headers else None
    try:
        with error:
            body = json.loads(error.read(8192))
    except (http.client.HTTPException, OSError, ValueError, RecursionError):
        body = None
    message = body.get("message") if isinstance(body, dict) else None
    details = []
    for key, value in (("request_id", request_id), ("message", message)):
        if not isinstance(value, str) or not value:
            continue
        if token:
            value = value.replace(token, "[redacted]")
        literal = json.dumps(value[:500]).replace("##[", r"\u0023\u0023[").replace("::", r"\u003a\u003a")
        details.append(f"{key}={literal}")
    return " ".join(details)


def api(method: str, path: str, payload: dict | None = None) -> Any:
    token = os.environ["GH_TOKEN"]
    request = urllib.request.Request(
        "https://api.github.com" + path,
        data=json.dumps(payload).encode() if payload is not None else None,
        method=method,
        headers={"Authorization": "Bearer " + token,
                 "Accept": "application/vnd.github+json",
                 "X-GitHub-Api-Version": "2022-11-28",
                 "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            body = response.read()
        return json.loads(body) if body else {}
    except urllib.error.HTTPError as exc:
        failure = f"GitHub API {method} {path} returned HTTP {exc.code}"
        if method == "POST" and path.endswith("/git/refs"):
            details = ref_creation_error_details(exc, token)
            if details:
                failure += f" ({details})"
        raise ApiError(failure, exc.code) from exc


def status(repo: str, sha: str, state: str, description: str) -> None:
    api("POST", f"/repos/{repo}/statuses/{sha}", {
        "state": state, "context": "Pattern E2E", "description": description[:140],
        "target_url": os.environ["CI_RUN_URL"],
    })


def prepare() -> None:
    repo = os.environ["GITHUB_REPOSITORY"]
    release_candidate = os.environ.get("CI_RELEASE_CANDIDATE") == "true"
    pr_input = os.environ.get("CI_PR_NUMBER", "").strip()
    source_branch = os.environ.get("CI_SOURCE_BRANCH", "").strip()
    if bool(pr_input) == bool(source_branch):
        raise RuntimeError("provide exactly one PR number or branch name")

    merge_sha = None
    if pr_input:
        try:
            number = int(pr_input)
        except ValueError as exc:
            raise RuntimeError("PR number must be a positive integer") from exc
        if number <= 0:
            raise RuntimeError("PR number must be a positive integer")
        pr = api("GET", f"/repos/{repo}/pulls/{number}")
        if pr.get("state") not in ({"open", "closed"} if release_candidate else {"open"}):
            raise RuntimeError("PR is not open")
        if release_candidate and pr.get("state") == "closed" and not pr.get("merged"):
            raise RuntimeError("release candidate PR was closed without merging")
        base = pr.get("base")
        base_repo = base.get("repo") if isinstance(base, dict) else None
        base_name = base_repo.get("full_name") if isinstance(base_repo, dict) else None
        if not isinstance(base_name, str) or base_name.lower() != repo.lower():
            raise RuntimeError("PR does not target this repository")
        head = pr.get("head", {})
        sha = head.get("sha") if isinstance(head, dict) else None
        if not isinstance(sha, str) or not SHA.fullmatch(sha):
            raise RuntimeError("PR head SHA is invalid")
        source_repo = head.get("repo")
        source_name = (source_repo.get("full_name")
                       if isinstance(source_repo, dict) else None)
        if not isinstance(source_name, str) or not source_name:
            raise RuntimeError("PR source repository is unavailable")
        merge_sha = pr.get("merge_commit_sha")
        label = f"PR #{number}"
        target_url = f"{os.environ['GITHUB_SERVER_URL']}/{repo}/pull/{number}"
    else:
        encoded_branch = urllib.parse.quote(source_branch, safe="")
        ref = api("GET", f"/repos/{repo}/git/ref/heads/{encoded_branch}")
        obj = ref.get("object") if isinstance(ref, dict) else None
        sha = obj.get("sha") if isinstance(obj, dict) else None
        if not isinstance(sha, str) or not SHA.fullmatch(sha):
            raise RuntimeError("branch head SHA is invalid")
        if isinstance(obj, dict) and obj.get("type") != "commit":
            raise RuntimeError("branch does not point to a commit")
        source_name = repo
        label = f"branch {source_branch}"
        encoded_url_branch = urllib.parse.quote(source_branch, safe="/")
        target_url = f"{os.environ['GITHUB_SERVER_URL']}/{repo}/tree/{encoded_url_branch}"

    package_id = None
    if release_candidate:
        try:
            from . import release_handoff
        except ImportError:
            import release_handoff

        if not pr_input:
            raise RuntimeError("release qualification requires a weekly PR number")

        def get(path):
            return api("GET", f"/repos/{repo}/{path}")

        default_branch = os.environ["CI_DEFAULT_BRANCH"]
        head, merge = release_handoff.merged_release(
            get, number, repo, default_branch, allow_open=True)
        sha = os.environ["CI_CANDIDATE_SHA"]
        package_id = release_handoff.package_artifact(
            get, repo, default_branch, sha, head, merge,
            int(os.environ["CI_PACKAGE_RUN"]), int(os.environ["CI_PACKAGE_ATTEMPT"]),
            os.environ["CI_PACKAGE_ARTIFACT"], wait=True)

    automatic = []
    # pull_request jobs can be attached to GitHub's current merge commit.
    # For PRs, check both that commit and the latest PR head from the API.
    for commit in ({sha, merge_sha} - {None}) if not release_candidate else ():
        checks = api("GET", f"/repos/{repo}/commits/{commit}/check-runs?per_page=100")
        check_runs = checks.get("check_runs") if isinstance(checks, dict) else None
        if not isinstance(check_runs, list):
            raise RuntimeError("GitHub returned an invalid check-runs response")
        automatic.extend(check for check in check_runs
                         if check["name"] == "Deployment validation" and
                         check.get("app", {}).get("slug") == "github-actions")
    if not release_candidate and not any(check["conclusion"] == "success" for check in automatic):
        raise RuntimeError("Deployment validation has not passed at this SHA")

    # The environment approval is the trust gate before the cluster job gets
    # credentials. The temporary ref pins the PR commit for the full run.
    branch = f"ci/pattern-e2e/{os.environ['GITHUB_RUN_ID']}-{os.environ['GITHUB_RUN_ATTEMPT']}"
    api("POST", f"/repos/{repo}/git/refs", {"ref": "refs/heads/" + branch, "sha": sha})
    try:
        status(repo, sha, "pending", "Pattern E2E is queued for cluster test")
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
            output.write(f"sha={sha}\nbranch={branch}\nlabel={label}\nurl={target_url}\n")
            if package_id is not None:
                output.write(f"package_id={package_id}\n")
    except RuntimeError:
        api("DELETE", f"/repos/{repo}/git/refs/heads/{branch}")
        raise
    print(f"Prepared {label} from {source_name} at {sha} on {branch}")



QUALIFICATION_MODES = ("vm", "container", "kata")


def _qualification_progress(result) -> tuple[str, dict[str, dict[str, str]]]:
    """Own result plus the prior chain, keyed by mode and order-checked."""
    mode = (result.get("qualification") or {}).get("installMode")
    if mode not in QUALIFICATION_MODES:
        raise RuntimeError("release E2E result has no qualification mode")
    completed: dict[str, dict[str, str]] = {}
    raw = os.environ.get("CI_PRIOR_E2E_RESULTS", "").strip()
    prior = json.loads(raw) if raw else []
    if not isinstance(prior, list):
        raise RuntimeError("prior release E2E results are invalid")
    for item in prior:
        if (not isinstance(item, dict) or item.get("mode") not in QUALIFICATION_MODES
                or item["mode"] in completed
                or not str(item.get("e2e_run", "")).isdigit()
                or not str(item.get("e2e_attempt", "")).isdigit()
                or not isinstance(item.get("e2e_artifact"), str) or not item["e2e_artifact"]):
            raise RuntimeError("prior release E2E results are invalid")
        completed[item["mode"]] = {key: str(item[key]) for key in
                                   ("mode", "e2e_run", "e2e_attempt", "e2e_artifact")}
    if mode in completed:
        raise RuntimeError(f"qualification mode {mode} was already completed")
    completed[mode] = {
        "mode": mode,
        "e2e_run": str(result["e2eWorkflowRun"]),
        "e2e_attempt": str(result["e2eWorkflowAttempt"]),
        "e2e_artifact": result["e2eArtifactId"],
    }
    index = QUALIFICATION_MODES.index(mode)
    if set(completed) != set(QUALIFICATION_MODES[:index + 1]):
        raise RuntimeError("release qualification must complete vm, container, then kata in order")
    return mode, completed


def dispatch_publication() -> None:
    """Dispatch the next qualification mode, or publication once all three pass."""
    repo = os.environ["GITHUB_REPOSITORY"]
    result_path = os.environ.get(
        "CI_RELEASE_RESULT_PATH", "pattern-e2e-results/release-candidate-result.json")
    with open(result_path, encoding="utf-8") as result_file:
        result = json.load(result_file)
    if result.get("passed") is not True:
        raise RuntimeError("release E2E result is not a pass")
    pr_number = os.environ.get("CI_PR_NUMBER", "").strip()
    if not pr_number.isdigit():
        raise RuntimeError("release E2E result has no PR number")
    pull = api("GET", f"/repos/{repo}/pulls/{pr_number}")
    if pull.get("state") != "closed" or pull.get("merged") is not True:
        print("Release PR is not merged; publication remains pending")
        return
    merge_sha = pull.get("merge_commit_sha")
    if not isinstance(merge_sha, str) or not SHA.fullmatch(merge_sha):
        raise RuntimeError("merged release PR has no final merge SHA")
    candidate_sha = result.get("candidateGitSha")
    if not isinstance(candidate_sha, str) or not SHA.fullmatch(candidate_sha):
        raise RuntimeError("release E2E result has no candidate SHA")
    if candidate_sha not in {pull.get("head", {}).get("sha"), merge_sha}:
        raise RuntimeError("release E2E result does not match the accepted weekly candidate")
    if (candidate_sha != os.environ["CI_HEAD_SHA"]
            or result.get("e2eWorkflowRun") != int(os.environ["GITHUB_RUN_ID"])
            or result.get("e2eWorkflowAttempt") != int(os.environ["GITHUB_RUN_ATTEMPT"])):
        raise RuntimeError("release E2E result does not belong to this run and attempt")
    mode, completed = _qualification_progress(result)
    candidate_inputs = {
        "pr_number": pr_number,
        "candidate_sha": candidate_sha,
        "package_run": str(result["packageWorkflowRun"]),
        "package_attempt": str(result["packageWorkflowAttempt"]),
        "package_artifact": result["packageArtifactId"],
    }
    if mode != QUALIFICATION_MODES[-1]:
        next_mode = QUALIFICATION_MODES[QUALIFICATION_MODES.index(mode) + 1]
        prior = json.dumps([completed[item] for item in QUALIFICATION_MODES[:QUALIFICATION_MODES.index(mode) + 1]])
        inputs = {**candidate_inputs, "release_candidate": "true", "install_mode": next_mode,
                  "prior_e2e_results": prior}
        api("POST", f"/repos/{repo}/actions/workflows/pattern-e2e.yml/dispatches", {
            "ref": os.environ.get("CI_DEFAULT_BRANCH", "main"), "inputs": inputs,
        })
        print(f"Dispatched {next_mode} qualification for the release candidate")
        return
    inputs = {**candidate_inputs, "merge_sha": merge_sha, "e2e_results": json.dumps({
        name: {key: completed[name][key] for key in ("e2e_run", "e2e_attempt", "e2e_artifact")}
        for name in QUALIFICATION_MODES})}
    api("POST", f"/repos/{repo}/actions/workflows/installer-publication.yml/dispatches", {
        "ref": os.environ.get("CI_DEFAULT_BRANCH", "main"), "inputs": inputs,
    })
    print("Dispatched SAW installer publication with immutable artifact identifiers")


def finish() -> None:
    repo = os.environ["GITHUB_REPOSITORY"]
    sha = os.environ.get("CI_HEAD_SHA", "")
    branch = os.environ.get("CI_TARGET_BRANCH", "")
    outcome = os.environ.get("CI_E2E_OUTCOME", "failure")
    result_path = os.environ.get("CI_E2E_RESULTS_PATH", "pattern-e2e-results/results.json")
    cleanup_verified = False
    try:
        with open(result_path, encoding="utf-8") as result_file:
            cleanup_verified = json.load(result_file).get("cleanup_verified") is True
    except FileNotFoundError:
        print("E2E result artifact is missing; retaining the temporary source ref")
    except (OSError, json.JSONDecodeError, AttributeError) as exc:
        print(f"E2E cleanup state is invalid ({type(exc).__name__}); "
              "retaining the temporary source ref")
    state = "failure"
    if SHA.fullmatch(sha):
        state = "success" if outcome == "success" and cleanup_verified else "failure"
    if branch and state == "success":
        if not re.fullmatch(r"ci/pattern-e2e/[0-9]+-[0-9]+", branch):
            raise RuntimeError("temporary branch name is invalid")
        try:
            api("DELETE", f"/repos/{repo}/git/refs/heads/{branch}")
        except RuntimeError as exc:
            # A report-only retry sees the ref already deleted by the attempt
            # that dispatched the next mode. That is success, not a failure.
            if isinstance(exc, ApiError) and exc.status == 404:
                pass
            else:
                if SHA.fullmatch(sha):
                    status(repo, sha, "failure", "Temporary source ref cleanup failed")
                raise
    elif branch:
        print(f"retaining {branch} for recovery")
    if SHA.fullmatch(sha):
        description = ("Cluster test passed" if state == "success" else
                       "Cluster test failed or cleanup is not verified")
        status(repo, sha, state, description)
    if os.environ.get("CI_RELEASE_CANDIDATE") == "true" and state == "success":
        dispatch_publication()


if __name__ == "__main__":
    try:
        {"prepare": prepare, "finish": finish}[sys.argv[1]]()
    except (KeyError, ValueError, RuntimeError, urllib.error.URLError) as error:
        print(f"Pattern E2E control failed: {error}", file=sys.stderr)
        raise SystemExit(1)
