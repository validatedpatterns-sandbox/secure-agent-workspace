# github-demo: Kudos Board

A deliberately small Flask app used to demonstrate an agentic software
development lifecycle inside a Secure Agent Workspace (SAW) sandbox:

1. `docs/PLAN.md` describes two features.
2. An opencode agent in a SAW sandbox turns the plan into GitHub issues
   (`.opencode/skills/plan-to-issues`).
3. The agent implements each issue on a branch and opens a pull request
   (`.opencode/skills/implement-issue`).
4. GitHub Actions runs unit tests, deploys the app to a kind cluster and runs
   end-to-end tests (`.github/workflows/ci.yaml`); the agent watches the run
   (`.opencode/skills/check-ci`).
5. A human reviews and merges.

The sandbox can reach this repository and nothing else on GitHub. See
`AGENTS.md` for the rules the agent follows.

## Run locally

```bash
pip install -r requirements-dev.txt
pytest -q
python wsgi.py    # http://127.0.0.1:8080
```

## Deploy to kind by hand

```bash
docker build -f Containerfile -t github-demo:ci .
kind create cluster --name github-demo
kind load docker-image github-demo:ci --name github-demo
kubectl apply -k deploy/k8s
kubectl -n github-demo port-forward service/kudos 8080:80
```

## Preparing and resetting the demo

Run these from the presenter's own machine (not from the sandbox):

- `scripts/create-demo-issues.sh` creates the two feature issues from
  `docs/PLAN.md` (idempotent), so the live demo starts at implementation.
- `scripts/reset-demo.sh --apply` closes the agent's pull requests, deletes
  its `feat/*` branches and reopens the feature issues. The agent never
  touches `main`, so nothing else needs undoing.
