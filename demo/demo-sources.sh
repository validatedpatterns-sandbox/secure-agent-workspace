#!/usr/bin/env bash
# On-cluster email, chat and calendar for the demo-assistant profile
# (demo/README.md). Run as a cluster admin with `oc` logged in.
#
#   demo/demo-sources.sh install            Mailpit, Mattermost, Radicale in openshell-agents
#   demo/demo-sources.sh profiles           render their governance profiles into
#                                           overrides/governance-profiles.yaml (commit and push)
#   demo/demo-sources.sh seed <user>        demo data for <user>, and their provider
#                                           credentials in Vault (hub/saw-<user>/...)
#   demo/demo-sources.sh verify <user>      check the seeded data is intact
#   demo/demo-sources.sh reset <user>       remove only <user>'s demo data
#   demo/demo-sources.sh values <user>      print the overrides/saw-users.yaml entry
#   demo/demo-sources.sh uninstall          remove the three services
#
# The opencode demo's GitHub repository (needs `gh`, logged in as its owner):
#
#   demo/demo-sources.sh github <owner/repo>          create the repository if
#                                           missing, push demo/github-demo to it when
#                                           empty, open the feature issues, protect
#                                           main, and write the repository into the
#                                           github-demo profile in
#                                           overrides/governance-profiles.yaml
#   demo/demo-sources.sh github-profile <owner/repo>  only write the repository
#                                           into that policy (commit and push it)
#
# DEMO_USERS (default "alice") lists every user who gets a login on Mailpit
# and Radicale; re-run install after changing it. Passwords are generated
# once into the Secret saw-demo-sources-auth and never printed. Mailpit has
# one shared mailbox, so its logins do not keep users' mail apart.
set -euo pipefail

NS=${NS:-openshell-agents}
AUTH_SECRET=saw-demo-sources-auth
DEMO_USERS=${DEMO_USERS:-alice}
VAULT_NS=${VAULT_NS:-vault}
VAULT_POD=${VAULT_POD:-vault-0}
KEYS_NS=${KEYS_NS:-imperative}
ROOT=$(cd "$(dirname "$0")/.." && pwd)
STATE_DIR=${STATE_DIR:-$HOME/.config/saw-demo-sources}

die() { echo "demo-sources: $*" >&2; exit 1; }
log() { echo "demo-sources: $*" >&2; }

cluster_domain() {
  local apps
  apps=$(oc get ingresses.config/cluster -o jsonpath='{.spec.domain}')
  [[ "$apps" == apps.* ]] || die "unexpected ingress domain '$apps'"
  echo "${apps#apps.}"
}

secret_value() {  # key -> value ("" when absent)
  oc -n "$NS" get secret "$AUTH_SECRET" -o "jsonpath={.data.$1}" 2>/dev/null | base64 -d 2>/dev/null || true
}

user_password() {  # stable per-user password, created on first use
  local key="user-$1" value
  value=$(secret_value "$key")
  if [[ -z "$value" ]]; then
    value=$(python3 -c 'import secrets; print(secrets.token_urlsafe(24))')
    printf '{"stringData":{"%s":"%s"}}' "$key" "$value" |
      oc -n "$NS" patch secret "$AUTH_SECRET" --type merge --patch-file /dev/stdin >/dev/null
  fi
  printf '%s' "$value"
}

valid_user() {
  [[ "$1" =~ ^[a-z][a-z0-9-]{0,18}$ ]] || die "user must be a lowercase name of at most 19 characters"
}

ensure_auth() {
  if ! oc -n "$NS" get secret "$AUTH_SECRET" >/dev/null 2>&1; then
    oc -n "$NS" create secret generic "$AUTH_SECRET" \
      --from-literal=mattermost-admin-user=saw-demo-admin \
      --from-literal=mattermost-admin-password="$(python3 -c 'import secrets; print(secrets.token_urlsafe(24))')" \
      --from-literal=postgres-password="$(python3 -c 'import secrets; print(secrets.token_urlsafe(24))')" >/dev/null
    log "created Secret $NS/$AUTH_SECRET"
  fi
  local mailpit="" htpasswd="" user password
  for user in $DEMO_USERS; do
    valid_user "$user"
    password=$(user_password "$user")
    mailpit+="${mailpit:+ }$user:$password"
    htpasswd+="$user:$password"$'\n'
  done
  oc -n "$NS" create secret generic "$AUTH_SECRET-render" --dry-run=client -o json \
    --from-literal=mailpit-ui-auth="$mailpit" --from-literal=radicale-htpasswd="$htpasswd" |
    python3 -c 'import json,sys; print(json.dumps({"data": json.load(sys.stdin)["data"]}))' |
    oc -n "$NS" patch secret "$AUTH_SECRET" --type merge --patch-file /dev/stdin >/dev/null
}

cmd_install() {
  command -v helm >/dev/null || die "helm is required"
  local domain; domain=$(cluster_domain)
  oc get namespace "$NS" >/dev/null || die "namespace $NS does not exist; install the pattern first"
  # The Mattermost and Radicale images use fixed UIDs: scope anyuid to one account.
  oc -n "$NS" create serviceaccount saw-demo --dry-run=client -o yaml | oc apply -f - >/dev/null
  oc -n "$NS" create rolebinding saw-demo-anyuid --clusterrole=system:openshift:scc:anyuid \
    --serviceaccount="$NS:saw-demo" --dry-run=client -o yaml | oc apply -f - >/dev/null
  ensure_auth
  local svc host
  for svc in mailpit mattermost radicale; do
    host="$svc-ui-openshell-agents.apps.$domain"
    case "$svc" in
      mattermost) set -- --set-string "postgresCredentials.password=$(secret_value postgres-password)" ;;
      *) set -- --set-string "auth.secretName=$AUTH_SECRET" ;;
    esac
    helm upgrade --install "saw-demo-$svc" "$ROOT/demo/charts/$svc" -n "$NS" \
      --set route.enabled=true --set-string "route.host=$host" "$@" >/dev/null
    log "installed $svc at https://$host"
  done
  # Mailpit and Radicale read their logins only at start.
  oc -n "$NS" rollout restart deployment/mailpit deployment/radicale >/dev/null
  oc -n "$NS" rollout status deployment/mailpit deployment/radicale deployment/mattermost --timeout=10m >&2
}

# The deployment's own governance profiles: deploymentProfiles of the
# governance-policy chart (the only place profiles are defined).
DEPLOYMENT_PROFILES=overrides/governance-profiles.yaml

cmd_profiles() {
  local domain
  domain=$(cluster_domain)
  # Each profile becomes (or replaces) the deploymentProfiles.<id> entry; no
  # YAML library needed: deploymentProfiles is the file's last key and its
  # entries are the lines indented by two spaces.
  python3 - "$ROOT/$DEPLOYMENT_PROFILES" "$domain" "$ROOT/demo/profiles" mailpit mattermost calendar <<'PY'
import re
import sys
from pathlib import Path

path, domain, src = Path(sys.argv[1]), sys.argv[2], Path(sys.argv[3])
lines = path.read_text().splitlines()
if "deploymentProfiles:" not in lines:
    sys.exit(f"{path}: no deploymentProfiles: key")
for name in sys.argv[4:]:
    doc = (src / f"{name}.yaml").read_text().replace("CLUSTER_DOMAIN", domain).splitlines()
    doc = [line for line in doc if not line.startswith("# SPDX")]
    while doc and not doc[0].strip():
        doc.pop(0)
    block = [f"  {name}:"] + [("    " + line) if line.strip() else "" for line in doc]
    start = next((i for i, line in enumerate(lines) if line == f"  {name}:"), None)
    if start is None:
        lines += block
        continue
    end = start + 1
    while end < len(lines) and not re.match(r"^ {0,2}\S", lines[end]):
        end += 1
    lines[start:end] = block
path.write_text("\n".join(lines) + "\n")
PY
  log "wrote mailpit, mattermost and calendar profiles for $domain to $DEPLOYMENT_PROFILES."
  log "Commit and push it; Argo CD syncs governance-policy. Container workspaces need"
  log "their boundary approved again (docs/container-installation.md)."
}

forward() {  # start port-forwards; their PIDs go to FORWARDS
  FORWARDS=()
  oc -n "$NS" port-forward svc/mailpit 18025:8025 >/dev/null 2>&1 & FORWARDS+=($!)
  oc -n "$NS" port-forward svc/mattermost 18065:8065 >/dev/null 2>&1 & FORWARDS+=($!)
  oc -n "$NS" port-forward svc/radicale 15232:5232 >/dev/null 2>&1 & FORWARDS+=($!)
  trap 'kill "${FORWARDS[@]}" 2>/dev/null || true' EXIT
  local port
  for port in 18025 18065 15232; do
    for _ in $(seq 1 30); do
      curl -s -o /dev/null "http://127.0.0.1:$port/" && continue 2
      sleep 1
    done
    die "port-forward to 127.0.0.1:$port did not come up"
  done
}

vault_put() {  # path json  (the root token and values travel on stdin only)
  local root_token
  root_token=$(oc get secret vaultkeys -n "$KEYS_NS" -o jsonpath='{.data.vault_data_json}' | base64 -d |
    python3 -c 'import json,sys; print(json.load(sys.stdin)["root_token"])')
  { printf 'export VAULT_TOKEN=%q\n' "$root_token"
    printf 'cat > /tmp/saw-demo.json <<'\''JSON'\''\n%s\nJSON\n' "$2"
    printf 'vault kv put -mount=secret %q @/tmp/saw-demo.json >/dev/null; status=$?; rm -f /tmp/saw-demo.json; exit $status\n' "$1"
  } | oc exec -i -n "$VAULT_NS" "$VAULT_POD" -- sh -s
}

vault_has() {
  local root_token
  root_token=$(oc get secret vaultkeys -n "$KEYS_NS" -o jsonpath='{.data.vault_data_json}' | base64 -d |
    python3 -c 'import json,sys; print(json.load(sys.stdin)["root_token"])')
  printf 'export VAULT_TOKEN=%q\nvault kv get -mount=secret -format=json %q\n' "$root_token" "$1" |
    oc exec -i -n "$VAULT_NS" "$VAULT_POD" -- sh -s 2>/dev/null
}

cmd_data() {  # action user
  local action=$1 user=${2:-}
  [[ -n "$user" ]] || die "usage: $0 $action <user>"
  valid_user "$user"
  [[ " $DEMO_USERS " == *" $user "* ]] || die "$user is not in DEMO_USERS ($DEMO_USERS); add it and re-run install"
  forward
  local out
  out=$(DEMO_USER_PASSWORD=$(user_password "$user") \
        MATTERMOST_ADMIN_USER=$(secret_value mattermost-admin-user) \
        MATTERMOST_ADMIN_PASSWORD=$(secret_value mattermost-admin-password) \
        python3 "$ROOT/demo/seed/demo-sources.py" --action "$action" --user "$user" \
          --cluster-domain "$(cluster_domain)" --state-dir "$STATE_DIR")
  [[ "$action" == seed ]] || return 0
  local name
  for name in mailpit mattermost calendar; do
    vault_put "hub/saw-$user/$name" "$(python3 -c 'import json,sys; print(json.dumps(json.loads(sys.argv[1])[sys.argv[2]]))' "$out" "$name")"
    log "stored $name credential for $user in Vault (secret/hub/saw-$user/$name)"
  done
  # The workspace reads everything under its own prefix; reuse the shared
  # model settings unless the user already has their own.
  if ! vault_has "hub/saw-$user/inference" >/dev/null; then
    local shared
    shared=$(vault_has hub/inference | python3 -c 'import json,sys; print(json.dumps(json.load(sys.stdin)["data"]["data"]))') ||
      die "no secret/hub/inference to copy; store hub/saw-$user/inference (api_key, url, model, provider) yourself"
    vault_put "hub/saw-$user/inference" "$shared"
    log "copied secret/hub/inference to secret/hub/saw-$user/inference"
  fi
}

cmd_values() {
  local user=${1:?usage: $0 values <user>} domain
  valid_user "$user"
  domain=$(cluster_domain)
  cat <<YAML
# overrides/saw-users.yaml (users:) -- a VM workspace with the demo assistant
  - name: $user
    profiles: [demo-assistant]
    vaultPrefix: secret/data/hub/saw-$user
    values:
      egress:
        extraAllow:
          - mailpit-ui-openshell-agents.apps.$domain
          - mattermost-ui-openshell-agents.apps.$domain
          - radicale-ui-openshell-agents.apps.$domain
          # and the host of your custom-inference URL
YAML
}

GITHUB_PROFILE=$DEPLOYMENT_PROFILES

valid_repo() {
  [[ "$1" =~ ^[A-Za-z0-9-]+/[A-Za-z0-9._-]+$ ]] || die "repository must be owner/name"
}

cmd_github_profile() {  # owner/repo: the GitHub policy allows that repository only
  local repo=$1
  valid_repo "$repo"
  # Replace whichever repository the policy names now (the REPLACE-ME
  # placeholder, or an earlier one) everywhere: rules, git paths, names.
  python3 - "$ROOT/$GITHUB_PROFILE" "$repo" <<'PY'
import re
import sys

path, repo = sys.argv[1], sys.argv[2]
text = open(path).read()
current = re.search(r"path: /repos/([^/\"\s]+/[^/\"}\s]+)", text).group(1)
open(path, "w").write(text.replace(current, repo))
PY
  log "wrote $repo into $GITHUB_PROFILE (github-demo); commit and push it (Argo CD syncs governance-policy)."
}

cmd_github() {  # owner/repo: create and populate the demo repository
  local repo=$1 work
  valid_repo "$repo"
  command -v gh >/dev/null || die "needs the GitHub CLI (gh)"
  gh auth status >/dev/null 2>&1 || die "gh is not logged in (gh auth login, then gh auth setup-git)"

  if ! gh api "repos/$repo" >/dev/null 2>&1; then
    log "creating $repo (public)"
    gh repo create "$repo" --public --description "Kudos Board: the SAW agentic SDLC demo" >/dev/null
  fi

  # An empty repository answers 409 here; anything already pushed is kept.
  if gh api "repos/$repo/commits?per_page=1" >/dev/null 2>&1; then
    log "$repo already has commits; leaving its content as it is"
  else
    work=$(mktemp -d)
    cp -R "$ROOT/demo/github-demo/." "$work/"
    # Name the repository in AGENTS.md, the skills and the presenter scripts.
    python3 - "$work" "$repo" <<'PY'
import pathlib
import sys

root, repo = pathlib.Path(sys.argv[1]), sys.argv[2]
for path in root.rglob("*"):
    if path.is_file() and ".git" not in path.parts:
        text = path.read_text(errors="ignore")
        if "REPLACE-ME/github-demo" in text:
            path.write_text(text.replace("REPLACE-ME/github-demo", repo))
PY
    git -C "$work" init -q -b main
    git -C "$work" add -A
    git -C "$work" commit -q -m "Kudos Board baseline for the SAW agentic SDLC demo"
    git -C "$work" remote add origin "https://github.com/$repo.git"
    git -C "$work" push -q -u origin main
    rm -rf "$work"
    log "pushed demo/github-demo to $repo"
  fi

  # The two feature issues from docs/PLAN.md (skipped when already open).
  (cd "$ROOT/demo/github-demo" && REPO="$repo" scripts/create-demo-issues.sh)

  # Pull requests and green CI on main; the agent can never merge anyway.
  gh api -X PUT "repos/$repo/branches/main/protection" --input - >/dev/null 2>&1 <<'JSON' ||
{"required_status_checks": {"strict": false, "contexts": ["Unit tests", "Deploy to kind and run e2e"]},
 "enforce_admins": false,
 "required_pull_request_reviews": {"required_approving_review_count": 0},
 "restrictions": null}
JSON
    log "could not protect main (needs admin rights); require pull requests and the ci checks in the repository settings"

  cmd_github_profile "$repo"
  log "next: a fine-grained token for $repo only (Contents, Issues, Pull requests: read/write;"
  log "Actions, Metadata: read) in Vault for the user (demo/README.md, Act 2)."
}

cmd_uninstall() {
  local svc
  for svc in mailpit mattermost radicale; do
    helm uninstall "saw-demo-$svc" -n "$NS" 2>/dev/null || true
  done
  log "removed the services; Secret $AUTH_SECRET and Vault entries are kept"
}

case "${1:-}" in
  install) cmd_install ;;
  profiles) cmd_profiles ;;
  seed|verify|reset) cmd_data "$1" "${2:-}" ;;
  values) cmd_values "${2:-}" ;;
  uninstall) cmd_uninstall ;;
  github) [[ -n "${2:-}" ]] || die "usage: $0 github <owner/repo>"; cmd_github "$2" ;;
  github-profile) [[ -n "${2:-}" ]] || die "usage: $0 github-profile <owner/repo>"; cmd_github_profile "$2" ;;
  *) sed -n '2,/^set -euo pipefail/p' "$0" | sed '$d' >&2; exit 2 ;;
esac
