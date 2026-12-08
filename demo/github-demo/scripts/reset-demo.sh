#!/usr/bin/env bash
# Reset REPLACE-ME/github-demo after a demo run. Run from the presenter's own
# machine with an authenticated gh, never from the sandbox (the sandbox
# cannot close pull requests or delete branches, by design).
#
# The agent only ever adds a branch, a pull request and comments; main is
# untouched until a human merges. So resetting means: close the agent's pull
# requests, delete its feat/* branches, and reopen the pre-created issues.
#
#   scripts/reset-demo.sh                    show what would be done
#   scripts/reset-demo.sh --apply            do it
#   scripts/reset-demo.sh --apply --issues   also close agent-created issues
set -euo pipefail

REPO=${REPO:-REPLACE-ME/github-demo}
APPLY=false
ISSUES=false
for arg in "$@"; do
  case "$arg" in
    --apply) APPLY=true ;;
    --issues) ISSUES=true ;;
    *) echo "unknown option: $arg" >&2; exit 2 ;;
  esac
done

run() {
  if $APPLY; then "$@"; else echo "    would run: $*"; fi
}

echo "Open pull requests from feat/* branches:"
gh api "repos/$REPO/pulls?state=open&per_page=100" \
  --jq '.[] | select(.head.ref | startswith("feat/")) | "\(.number) \(.head.ref)"' |
while read -r number ref; do
  echo "  #$number ($ref)"
  run gh api -X PATCH "repos/$REPO/pulls/$number" -f state=closed --silent
done

echo "feat/* branches:"
gh api "repos/$REPO/git/matching-refs/heads/feat/" --jq '.[].ref' |
while read -r ref; do
  echo "  $ref"
  run gh api -X DELETE "repos/$REPO/git/$ref" --silent
done

echo "Closed feature issues to reopen:"
gh api "repos/$REPO/issues?state=closed&labels=feature&per_page=100" \
  --jq '.[] | select(.pull_request == null) | .number' |
while read -r number; do
  echo "  #$number"
  run gh api -X PATCH "repos/$REPO/issues/$number" -f state=open --silent
done

if $ISSUES; then
  echo "Open issues labelled agent-created:"
  gh api "repos/$REPO/issues?state=open&labels=agent-created&per_page=100" \
    --jq '.[] | select(.pull_request == null) | .number' |
  while read -r number; do
    echo "  #$number"
    run gh api -X PATCH "repos/$REPO/issues/$number" -f state=closed -f state_reason=not_planned --silent
  done
fi

$APPLY || echo "Nothing changed. Re-run with --apply."
