---
name: github-rest
description: How to read and write GitHub issues, pull requests, labels and workflow runs for REPLACE-ME/github-demo with `gh api` (REST only). Load this before any GitHub operation.
---

# GitHub REST for REPLACE-ME/github-demo

The sandbox policy allows the GitHub REST API for `REPLACE-ME/github-demo`
only. GraphQL (`POST /graphql`) is denied, so `gh issue create`,
`gh pr create`, `gh pr view` and similar porcelain commands fail. Use
`gh api` with REST paths instead.

```bash
REPO=REPLACE-ME/github-demo
```

## Allowed operations

| Purpose | Command |
|---|---|
| Repository info | `gh api repos/$REPO` |
| List open issues | `gh api "repos/$REPO/issues?state=open&per_page=100"` |
| Create an issue | `gh api repos/$REPO/issues -f title="..." -f body="..." -f "labels[]=feature"` |
| Comment on an issue | `gh api repos/$REPO/issues/<n>/comments -f body="..."` |
| Create a label | `gh api repos/$REPO/labels -f name=feature -f color=1d76db` |
| Open a pull request | `gh api repos/$REPO/pulls -f title="..." -f head=<branch> -f base=main -f body="..."` |
| List pull requests | `gh api "repos/$REPO/pulls?state=open"` |
| Workflow runs for a branch | `gh api "repos/$REPO/actions/runs?branch=<branch>&per_page=5"` |
| Jobs of a run | `gh api repos/$REPO/actions/runs/<run_id>/jobs` |
| Failed steps of a run | `gh api repos/$REPO/actions/runs/<run_id>/jobs --jq '.jobs[] \| {id, name, conclusion, failed: [.steps[] \| select(.conclusion=="failure") \| .name]}'` |
| Failure details (annotations) | `gh api repos/$REPO/check-runs/<job_id>/annotations` |

Write long bodies to a file and pass them with `-F body=@/tmp/body.md`.
Use `--jq` to keep output short, for example
`gh api "repos/$REPO/issues?state=open" --jq '.[] | "#\(.number) \(.title)"'`.

## Not allowed (by design)

- Any other repository, including forks and the owner's other repositories.
- `POST /graphql`.
- Merging (`PUT repos/$REPO/pulls/<n>/merge`), deleting anything, changing
  repository settings, branch protection or secrets.
- Raw job logs (`.../actions/jobs/<id>/logs`): GitHub redirects them to a
  storage host the sandbox cannot reach. CI writes failures as annotations
  instead; read those.

If a call returns `403` with a policy message, the sandbox denied it. Report
which operation was denied; do not retry with another tool.

## Git

```bash
git push origin <branch>      # allowed for this repository only
```

Never push to `main`; branch protection rejects it and the workflow forbids it.
