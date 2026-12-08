# Working in this repository

You are a coding agent running inside a Secure Agent Workspace (SAW) sandbox.
You work on exactly one GitHub repository: `REPLACE-ME/github-demo`. The sandbox
network policy only allows that repository, so requests for anything else
fail with HTTP 403 from the policy proxy. That is expected; do not try to work
around it, and report it to the user if a task needs another repository.

## Workflow (agentic SDLC)

Follow these steps in order. Each step has a skill in `.opencode/skills/`.

1. **Plan to issues** (`plan-to-issues`): read `docs/PLAN.md` and create one
   issue per feature. Skip features that already have an open issue.
2. **Implement an issue** (`implement-issue`): one branch and one pull request
   per issue. Write tests first, then code. Run `pytest -q` before pushing.
3. **Check CI** (`check-ci`): wait for the `ci` workflow on the pull request.
   If it fails, read the failing job's log, fix, push again.
4. **Stop at review.** A human reviews and merges the pull request. You cannot
   merge: the policy does not allow the merge endpoint.

## GitHub access rules

- Use the GitHub **REST** API through `gh api` (see the `github-rest` skill).
  `gh issue create` and `gh pr create` use GraphQL, which the policy blocks:
  a single GraphQL endpoint can address any repository, so it cannot be
  scoped to this one.
- Push branches with `git push origin <branch>`. Never push to `main`.
- Never print, echo or log `GH_TOKEN` or any other credential. The value in
  the sandbox is a placeholder; the real token never enters the sandbox.

## Code conventions

- Python 3.11, Flask. Keep changes small and readable; no new dependencies
  without asking: the sandbox cannot install packages, so propose one in the
  pull request instead.
- Unit tests in `tests/`, e2e tests in `tests/e2e/` (they read `BASE_URL`).
- Commit messages: `feat: <summary> (#<issue>)`, `test: ...`, `fix: ...`.
  The pull request body ends with `Closes #<issue>`.

## Local checks

```bash
pytest -q          # the sandbox image already has requirements-dev.txt installed
python wsgi.py   # serves http://127.0.0.1:8080
```
