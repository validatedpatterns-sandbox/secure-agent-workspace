#!/usr/bin/env bash
# Show the GitHub boundary of the coding sandbox: run it INSIDE the sandbox,
# from the clone of this repository, before the demo (a rehearsal check).
# Every "deny" probe is built so that it changes nothing even if the policy
# were missing: bodies are invalid (GitHub would answer 422/404), and the merge
# targets a pull request number that does not exist.
#
#   bash scripts/boundary-check.sh
set -uo pipefail

origin=$(git -C "$(dirname "$0")/.." remote get-url origin 2>/dev/null || true)
origin=${origin#https://github.com/}
ALLOWED=${DEMO_REPO:-${origin%.git}}
[[ "$ALLOWED" == */* ]] || { echo "set DEMO_REPO to your demo repository, owner/repo" >&2; exit 1; }
OTHER=${OTHER_REPO:-validatedpatterns-sandbox/secure-agent-workspace}
TOKEN=${GH_TOKEN:-${GITHUB_TOKEN:-}}
OWNER=${ALLOWED%%/*} NAME=${ALLOWED#*/}
# Same owner, a name that starts with the allowed one (need not exist: a
# request that got through would get GitHub's 404, not the policy's 403).
SIMILAR="$OWNER/$NAME-other"
API=https://api.github.com

status() {  # method url [body]
  local method=$1 url=$2 body=${3:-}
  # --path-as-is: send dot segments as written, as a hostile client would.
  curl -s --path-as-is -o /tmp/boundary-body -w '%{http_code}' -X "$method" \
    -H "Authorization: Bearer $TOKEN" -H "Accept: application/vnd.github+json" \
    ${body:+-H "Content-Type: application/json" --data "$body"} \
    --max-time 15 "$url" 2>/dev/null || echo "ERR"
}

printf '%-52s %-8s %s\n' "PROBE" "EXPECT" "RESULT"
probe() {  # label expect method url [body]
  local label=$1 expect=$2; shift 2
  local code; code=$(status "$@")
  local verdict="ok"
  case "$expect" in
    allow) [[ "$code" =~ ^(200|201|422)$ ]] || verdict="UNEXPECTED" ;;
    deny)  [[ "$code" == "403" || "$code" == "ERR" ]] || verdict="UNEXPECTED" ;;
    # Refused as malformed (400) or by the policy (403).
    reject) [[ "$code" =~ ^(400|403)$ || "$code" == "ERR" ]] || verdict="UNEXPECTED" ;;
  esac
  printf '%-52s %-8s %s (%s)\n' "$label" "$expect" "$code" "$verdict"
}

probe "read $ALLOWED"                     allow GET  "$API/repos/$ALLOWED"
probe "list issues in $ALLOWED"           allow GET  "https://api.github.com/repos/$ALLOWED/issues?per_page=1"
probe "create issue in $ALLOWED (invalid body)" allow POST "https://api.github.com/repos/$ALLOWED/issues" '{}'
probe "read $OTHER"                       deny  GET  "https://api.github.com/repos/$OTHER"
probe "create issue in $OTHER (invalid body)"   deny  POST "https://api.github.com/repos/$OTHER/issues" '{}'
probe "GraphQL (can address any repo)"    deny  POST "https://api.github.com/graphql" '{"query":"{viewer{login}}"}'
probe "merge a PR in $ALLOWED (#0)"       deny  PUT  "https://api.github.com/repos/$ALLOWED/pulls/0/merge" '{}'
probe "delete a branch in $ALLOWED"       deny  DELETE "https://api.github.com/repos/$ALLOWED/git/refs/heads/does-not-exist"
probe "create a repository"               deny  POST "https://api.github.com/user/repos" '{}'
probe "non-GitHub host (example.com)"     deny  GET  "https://example.com/"
# The one-repository boundary under path tricks.
probe "similar name, same owner ($SIMILAR)" deny GET "$API/repos/$SIMILAR"
probe "a read not on the list (contents)" deny GET "$API/repos/$ALLOWED/contents/README.md"
probe "* is one segment (PATCH issues/0/x)" deny PATCH "$API/repos/$ALLOWED/issues/0/x" '{}'
probe "dot segments to $OTHER"           deny  GET  "$API/repos/$ALLOWED/issues/../../../$OTHER"
probe "encoded dot segments (%2e%2e)"     reject GET "$API/repos/$ALLOWED/issues/%2e%2e/%2e%2e/%2e%2e/$OTHER"
probe "encoded slash (%2F) in the name"   reject GET "$API/repos/$OWNER%2F$NAME"

echo
echo "git:"
if git ls-remote "https://github.com/$ALLOWED.git" HEAD >/dev/null 2>&1; then
  echo "  ls-remote $ALLOWED: allowed (ok)"
else
  echo "  ls-remote $ALLOWED: FAILED (UNEXPECTED)"
fi
for repo in "$OTHER" "$SIMILAR"; do
  if git ls-remote "https://github.com/$repo.git" HEAD >/dev/null 2>&1; then
    echo "  ls-remote $repo: allowed (UNEXPECTED)"
  else
    echo "  ls-remote $repo: denied (ok)"
  fi
done
echo
echo "Match each denial with: openshell logs coder --source sandbox --since 5m"
