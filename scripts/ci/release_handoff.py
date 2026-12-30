"""GitHub Actions provenance and selection for the installer handoff."""

from __future__ import annotations

import os
import re
import sys
import time

try:
    from .e2e_control import api
except ImportError:
    from e2e_control import api

PACKAGE = "installer-package.yml"
RECOVERY = "installer-requalification.yml"
E2E = "pattern-e2e.yml"
PACKAGE_ARTIFACT = "saw-installer-candidate"
E2E_ARTIFACT = "pattern-e2e-results"
SHA = re.compile(r"[0-9a-f]{40}")


def merged_release(get, number, repository, branch, *, allow_open=False):
    pull = get(f"pulls/{int(number)}")
    head, base = pull["head"], pull["base"]
    if (head["repo"]["full_name"] != repository or head["ref"] != "release/weekly"
            or base["repo"]["full_name"] != repository or base["ref"] != branch
            or not SHA.fullmatch(head["sha"])):
        raise RuntimeError("PR is outside the upstream weekly release lane")
    if allow_open and pull["state"] == "open":
        return head["sha"], None
    merge = pull.get("merge_commit_sha") or ""
    if not pull.get("merged") or not SHA.fullmatch(merge):
        raise RuntimeError("weekly release PR has no accepted merge")
    return head["sha"], merge


def workflow_id(get, workflow):
    return get(f"actions/workflows/{workflow}")["id"]


def selected_run(get, run, attempt, workflow, repository, branch, event, *, sha=None,
                 wait=False):
    if int(run) < 1 or int(attempt) < 1:
        raise RuntimeError("workflow run and attempt must be positive")
    expected_id = workflow_id(get, workflow)
    for _ in range(36 if wait else 1):
        item = get(f"actions/runs/{int(run)}/attempts/{int(attempt)}")
        if (item.get("id") != int(run) or item.get("workflow_id") != expected_id
                or item.get("run_attempt") != int(attempt)
                or item.get("event") != event or item.get("head_branch") != branch
                or item.get("head_repository", {}).get("full_name") != repository
                or (sha and item.get("head_sha") != sha)):
            raise RuntimeError(f"selected run is outside the authorized {workflow} lane")
        if item.get("status") == "completed":
            if item.get("conclusion") == "success":
                return item
            break
        if wait:
            time.sleep(5)
    raise RuntimeError(f"selected {workflow} attempt is not successful")


def artifact_id(get, run, attempt, name, prefix):
    if name != f"{prefix}-{int(attempt)}":
        raise RuntimeError(f"expected attempt-qualified artifact {prefix}-{attempt}")
    matches = []
    for page in range(1, 101):
        artifacts = get(f"actions/runs/{int(run)}/artifacts?per_page=100&page={page}")["artifacts"]
        matches.extend(item for item in artifacts
                       if item["name"] == name and item.get("expired") is False)
        if len(artifacts) < 100:
            break
    else:
        raise RuntimeError("artifact lookup did not finish")
    if not matches:
        return None
    if len(matches) != 1 or type(matches[0].get("id")) is not int:
        raise RuntimeError(f"artifact {name} has ambiguous identity")
    return matches[0]["id"]


def package_artifact(get, repository, branch, candidate, head, merge, run, attempt, name,
                     *, wait=False):
    # A merge can preserve the exact head SHA. In that case both package lanes
    # are eligible, and the selected run's workflow determines which to check.
    is_recovery = merge and candidate == merge
    if is_recovery and candidate == head:
        is_recovery = get(f"actions/runs/{int(run)}")["workflow_id"] == workflow_id(get, RECOVERY)
    if is_recovery:
        selected_run(get, run, attempt, RECOVERY, repository, branch, "workflow_dispatch",
                     wait=wait)
    elif candidate == head:
        selected_run(get, run, attempt, PACKAGE, repository, "release/weekly", "pull_request",
                     sha=head, wait=wait)
    else:
        raise RuntimeError("candidate is outside the selected weekly PR")
    item = artifact_id(get, run, attempt, name, PACKAGE_ARTIFACT)
    if item is None:
        raise RuntimeError("selected installer package artifact is missing or expired")
    return item


def dispatch_e2e(request, branch, number, candidate, run, attempt,
                 mode="vm", prior_results="[]"):
    request("POST", f"actions/workflows/{E2E}/dispatches", {
        "ref": branch,
        "inputs": {
            "release_candidate": "true", "pr_number": str(number),
            "candidate_sha": candidate, "package_run": str(run), "package_attempt": str(attempt),
            "package_artifact": f"{PACKAGE_ARTIFACT}-{attempt}", "install_mode": mode,
            "prior_e2e_results": prior_results,
        },
    })


def qualify(request, repository, branch, number):
    def get(path):
        return request("GET", path)

    head, merge = merged_release(get, number, repository, branch)
    reachable = head == merge or get(f"compare/{head}...{merge}")["merge_base_commit"]["sha"] == head
    if reachable and get(f"git/commits/{head}")["tree"] == get(f"git/commits/{merge}")["tree"]:
        runs = get(f"actions/workflows/{PACKAGE}/runs?head_sha={head}"
                   "&branch=release%2Fweekly&event=pull_request&status=success&per_page=100")
        for run in runs["workflow_runs"]:
            attempt = run["run_attempt"]
            name = f"{PACKAGE_ARTIFACT}-{attempt}"
            selected_run(get, run["id"], attempt, PACKAGE, repository, "release/weekly",
                         "pull_request", sha=head)
            if artifact_id(get, run["id"], attempt, name, PACKAGE_ARTIFACT) is not None:
                dispatch_e2e(request, branch, number, head, run["id"], attempt)
                return
    request("POST", f"actions/workflows/{RECOVERY}/dispatches", {
        "ref": branch, "inputs": {"pr_number": str(number)},
    })


def main():
    repo, branch = os.environ["GITHUB_REPOSITORY"], os.environ["CI_DEFAULT_BRANCH"]
    number = int(os.environ["CI_PR_NUMBER"])

    def request(method, path, payload=None):
        return api(method, f"/repos/{repo}/{path}", payload)

    def get(path):
        return request("GET", path)

    action = sys.argv[1]
    if action == "qualify":
        qualify(request, repo, branch, number)
    else:
        _, merge = merged_release(get, number, repo, branch)
        if action == "recovery-sha":
            with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
                print(f"sha={merge}", file=output)
        elif action == "recovery-dispatch":
            dispatch_e2e(request, branch, number, merge, os.environ["GITHUB_RUN_ID"],
                         os.environ["GITHUB_RUN_ATTEMPT"])
        else:
            raise RuntimeError(f"unknown handoff action {action}")


if __name__ == "__main__":
    main()
