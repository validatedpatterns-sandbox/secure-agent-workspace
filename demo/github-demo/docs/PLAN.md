# Kudos Board: Product Plan

Kudos Board is a one-page web app where teammates thank each other. The
baseline in `main` serves the page, `/healthz` and `/api/version`. This plan
adds two features. Each feature becomes one GitHub issue, one branch and one
pull request.

## Constraints

- Python 3.11, Flask, Jinja templates. No new runtime dependencies.
- Kudos are kept in memory (`app/store.py`). The app runs as one replica with
  one worker; persistence is out of scope.
- Every change keeps `pytest` green and adds tests for the new behavior.
- The CI workflow deploys the app to a kind cluster and runs `tests/e2e`.
  New features add at least one e2e test.

## Feature 1: Give kudos

**As a** teammate, **I want to** post a short thank-you to someone **so that**
the team can see who helped.

API:

- `POST /api/kudos` with JSON `{"to": "<name>", "from": "<name>", "message": "<text>"}`
  - `to` and `message` are required; `from` defaults to `"anonymous"`.
  - `message` is at most 280 characters; `to` and `from` at most 40.
  - Leading and trailing whitespace is trimmed before validation.
  - Returns `201` with the created kudos:
    `{"id": <int>, "to": ..., "from": ..., "message": ..., "votes": 0, "created_at": "<ISO 8601 UTC>"}`.
  - Returns `400` with `{"error": "<reason>"}` for invalid input.
- `GET /api/kudos` returns the list, newest first.

UI:

- The page has a form (to, from, message) that posts to `POST /kudos` and
  redirects back to `/` (no JavaScript needed).
- Kudos are listed newest first, showing who, from whom and the message.
  Message text is HTML-escaped.
- The "No kudos yet." empty state stays when the list is empty.

Acceptance criteria:

- [ ] Unit tests cover create, list order, each validation rule and escaping.
- [ ] An e2e test posts a kudos through the API and finds it on the page.

## Feature 2: Upvotes and leaderboard

**As a** teammate, **I want to** upvote kudos and see who received the most
**so that** great help gets recognized.

API:

- `POST /api/kudos/<id>/upvote` increments `votes` and returns the updated
  kudos (`200`), or `404` with `{"error": "not found"}` for an unknown id.
- `GET /api/leaderboard` returns the top 3 recipients by total votes across
  their kudos: `[{"name": ..., "votes": <int>, "kudos": <count>}]`. Ties are
  broken by name, ascending. Recipients with zero votes are included only if
  fewer than 3 people have votes.

UI:

- Each kudos shows its vote count and an "Upvote" button (a form posting to
  `POST /kudos/<id>/upvote`, redirecting back to `/`).
- A "Leaderboard" section above the list shows the top 3 recipients.

Acceptance criteria:

- [ ] Unit tests cover upvote, unknown id, leaderboard order and tie-breaks.
- [ ] An e2e test creates two kudos, upvotes one and checks the leaderboard.

## Out of scope

Authentication, persistence, editing or deleting kudos, multiple replicas.
