---
name: implement-issue
description: Implement one GitHub issue of REPLACE-ME/github-demo end to end - branch, tests first, code, local checks, push, pull request. Use when asked to implement or work on an issue.
---

# Implement an issue

Load the `github-rest` skill first. Work on one issue at a time.

## 1. Understand the issue

```bash
N=<issue number>
gh api repos/REPLACE-ME/github-demo/issues/$N --jq '{title, state, body}'
```

Stop and report if the issue is closed or already has an open pull request
(`gh api "repos/REPLACE-ME/github-demo/pulls?state=open" --jq '.[].body'` and
look for `Closes #$N`). Re-read `docs/PLAN.md` and `AGENTS.md` for constraints.

## 2. Branch

```bash
git fetch origin
git switch -c feat/$N-<short-slug> origin/main
```

## 3. Tests first

- Add unit tests in `tests/` for every acceptance criterion. Use the Flask
  test client (`create_app().test_client()`), like `tests/test_app.py`.
- Add at least one e2e test in `tests/e2e/` that uses `BASE_URL` with
  `requests`, like `tests/e2e/test_smoke.py`.
- Run `pytest -q` and confirm the new tests fail for the right reason.

## 4. Implement

- Storage changes go in `app/store.py` (keep the lock around every access).
- Routes go in `app/__init__.py`; markup in `app/templates/index.html`.
- Validate input on the server and return `{"error": ...}` with `400`.
- Never render user text with `|safe`.
- Keep the existing tests passing; don't add runtime dependencies.

## 5. Check locally

```bash
pytest -q
python wsgi.py &  # then: curl -s 127.0.0.1:8080/healthz ; kill %1
```

## 6. Commit and push

```bash
git add -A
git commit -m "feat: <summary> (#$N)"
git push -u origin HEAD
```

## 7. Open the pull request

```bash
cat > /tmp/pr-$N.md <<'EOF'
## Summary
<what changed, 2-4 bullets>

## Tests
<unit and e2e tests added>

Closes #<N>
EOF
gh api repos/REPLACE-ME/github-demo/pulls \
  -f title="feat: <summary> (#$N)" -f head="$(git branch --show-current)" \
  -f base=main -F body=@/tmp/pr-$N.md --jq '.html_url'
gh api repos/REPLACE-ME/github-demo/issues/$N/comments \
  -f body="Pull request opened: <url>. Waiting for CI."
```

Then run the `check-ci` skill. Do not merge; a human reviews and merges.
