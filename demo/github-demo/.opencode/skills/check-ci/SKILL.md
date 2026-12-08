---
name: check-ci
description: Watch the ci workflow (unit tests, deploy to kind, e2e) for a branch of REPLACE-ME/github-demo, and diagnose and fix a failed run. Use after pushing or when asked about CI status.
---

# Check CI

Load the `github-rest` skill first.

## 1. Find the run

```bash
BRANCH=$(git branch --show-current)
gh api "repos/REPLACE-ME/github-demo/actions/runs?branch=$BRANCH&per_page=1" \
  --jq '.workflow_runs[0] | {id, status, conclusion, html_url, head_sha}'
```

Check that `head_sha` equals `git rev-parse HEAD`; a run for an older commit
does not count. A new push can take up to a minute to show a run.

## 2. Wait

Poll every 30 seconds, at most 20 times, until `status` is `completed`.
The `Deploy to kind and run e2e` job takes a few minutes (it creates a kind
cluster, loads the image, deploys and runs `tests/e2e`).

## 3. On success

Comment on the issue with the run URL and stop:

```bash
gh api repos/REPLACE-ME/github-demo/issues/<N>/comments \
  -f body="CI passed: <run url>. Ready for human review."
```

## 4. On failure

```bash
RUN=<run id>
gh api repos/REPLACE-ME/github-demo/actions/runs/$RUN/jobs \
  --jq '.jobs[] | select(.conclusion=="failure") | {id, name, failed: [.steps[] | select(.conclusion=="failure") | .name]}'
gh api repos/REPLACE-ME/github-demo/check-runs/<job id>/annotations --jq '.[] | .title + ": " + .message'
```

CI turns failing tests and deployment diagnostics into annotations, because
raw job logs live on a storage host the sandbox cannot reach.

- Unit failure: reproduce with `pytest -q`, fix, push.
- Deploy failure (rollout timeout): read the "Diagnostics on failure" step
  output; check the Containerfile, probes and that `gunicorn` starts.
- e2e failure: run the app locally (`python wsgi.py`) and the test with
  `BASE_URL=http://127.0.0.1:8080 pytest -q tests/e2e`.

Fix on the same branch, commit (`fix: ...`), push, and go back to step 1.
After three failed attempts, stop and summarize the failure for a human.
