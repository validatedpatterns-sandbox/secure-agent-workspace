#!/usr/bin/env bash
# Pre-create the two feature issues from docs/PLAN.md before a demo, so the
# live demo starts at "implement an issue". Idempotent: an open issue with the
# same title is left alone. Run from the presenter's machine with gh logged in.
# (The agent can do the same with the plan-to-issues skill.)
set -euo pipefail

REPO=${REPO:-REPLACE-ME/github-demo}
cd "$(dirname "$0")/.."

gh api "repos/$REPO/labels" -f name=feature -f color=1d76db --silent 2>/dev/null || true

existing=$(gh api "repos/$REPO/issues?state=open&per_page=100" \
  --jq '.[] | select(.pull_request == null) | .title')

# Split docs/PLAN.md on "## Feature N: <title>" headings; each section is a body.
python3 - "$REPO" <<'PY' > /tmp/github-demo-issues.tsv
import json, re, sys
text = open("docs/PLAN.md", encoding="utf-8").read()
parts = re.split(r"^## (Feature \d+: .+)$", text, flags=re.M)
for i in range(1, len(parts), 2):
    body = parts[i + 1].split("\n## ")[0].strip()
    body += "\n\n_Source: docs/PLAN.md_"
    print(parts[i].strip() + "\t" + json.dumps(body))
PY

while IFS=$'\t' read -r title body_json; do
  if grep -Fxq "$title" <<<"$existing"; then
    echo "exists:  $title"
    continue
  fi
  python3 -c 'import json,sys; print(json.loads(sys.argv[1]))' "$body_json" > /tmp/github-demo-issue-body.md
  url=$(gh api "repos/$REPO/issues" -f title="$title" -F body=@/tmp/github-demo-issue-body.md \
    -f "labels[]=feature" --jq .html_url)
  echo "created: $title -> $url"
done < /tmp/github-demo-issues.tsv
