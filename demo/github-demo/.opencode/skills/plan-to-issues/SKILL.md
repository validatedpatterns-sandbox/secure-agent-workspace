---
name: plan-to-issues
description: Turn docs/PLAN.md into GitHub issues for REPLACE-ME/github-demo, one issue per feature, skipping features that already have an open issue. Use when asked to create issues from the plan.
---

# Plan to issues

Load the `github-rest` skill first; all GitHub calls use `gh api`.

## Steps

1. Read `docs/PLAN.md`. Each `## Feature N: <title>` section is one issue.
   Ignore "Constraints" and "Out of scope" (they inform every issue).
2. Make sure the labels exist (a `422` "already_exists" response is fine):
   ```bash
   gh api repos/REPLACE-ME/github-demo/labels -f name=feature -f color=1d76db || true
   gh api repos/REPLACE-ME/github-demo/labels -f name=agent-created -f color=ededed || true
   ```
3. List open issues and their titles:
   ```bash
   gh api "repos/REPLACE-ME/github-demo/issues?state=open&per_page=100" \
     --jq '.[] | select(.pull_request == null) | "#\(.number) \(.title)"'
   ```
   If an issue titled `Feature N: <title>` is already open, skip that feature.
4. For each remaining feature, write the body to a file and create the issue:
   ```bash
   gh api repos/REPLACE-ME/github-demo/issues \
     -f title="Feature N: <title>" \
     -F body=@/tmp/issue-N.md \
     -f "labels[]=feature" -f "labels[]=agent-created"
   ```

## Issue body template

```markdown
## User story
<the "As a ... I want ... so that ..." line from the plan>

## Scope
<API and UI bullets from the plan, unchanged>

## Acceptance criteria
<the checklist from the plan, unchanged>

## Definition of done
- [ ] Unit tests and at least one e2e test added
- [ ] `pytest -q` passes locally
- [ ] CI (unit + kind deploy + e2e) is green on the pull request

_Source: docs/PLAN.md. Created by the coding agent in a SAW sandbox._
```

## Report

Finish with a short table: feature, issue number, URL, created or skipped.
Do not start implementing; that is the `implement-issue` skill.
