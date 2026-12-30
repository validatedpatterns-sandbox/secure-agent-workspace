#!/usr/bin/env bash
set -euo pipefail

usage() {
  cat >&2 <<'USAGE'
Usage:
MODE=<vm|container|kata> SITE_VALUES=<path> \
GLOBAL_REPO_URL=<git-url> GLOBAL_TARGET_REVISION=<40-character-git-sha> \
bash files/install.sh
USAGE
}

fail() {
  printf 'install.sh: %s\n' "$1" >&2
  exit 1
}

MODE=${MODE:-}
SITE_VALUES=${SITE_VALUES:-}
GLOBAL_REPO_URL=${GLOBAL_REPO_URL:-}
GLOBAL_TARGET_REVISION=${GLOBAL_TARGET_REVISION:-}
INSTALLER_RUN_ID=${INSTALLER_RUN_ID:-}

[[ -n "$MODE" ]] || { usage; fail "MODE is required"; }
[[ -n "$SITE_VALUES" ]] || { usage; fail "SITE_VALUES is required"; }
[[ -n "$GLOBAL_REPO_URL" ]] || { usage; fail "GLOBAL_REPO_URL is required"; }
[[ -n "$GLOBAL_TARGET_REVISION" ]] || { usage; fail "GLOBAL_TARGET_REVISION is required"; }
case "$MODE" in
  vm|container|kata) ;;
  *) usage; fail "MODE must be vm, container, or kata";;
esac
[[ -f "$SITE_VALUES" && -r "$SITE_VALUES" ]] || fail "SITE_VALUES must be a readable file: $SITE_VALUES"
case "$GLOBAL_REPO_URL" in
  http://*|https://*|ssh://*|git@*) ;;
  *) fail "GLOBAL_REPO_URL must be an HTTP(S), SSH, or git@ repository URL";;
esac
[[ "$GLOBAL_TARGET_REVISION" =~ ^[0-9a-f]{40}$ ]] || fail "GLOBAL_TARGET_REVISION must be the exact 40-character Git SHA"
command -v helm >/dev/null 2>&1 || fail "helm is required"

script_dir=$(CDPATH= cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
chart_root=$(CDPATH= cd -- "$script_dir/.." && pwd)
[[ -f "$chart_root/Chart.yaml" ]] || fail "run this script from the extracted saw-installer chart"
archive_dir="$chart_root/charts"
[[ -d "$archive_dir" ]] || fail "bundled child charts are missing: $archive_dir"

find_chart() {
  local child="$archive_dir/$1"
  [[ -f "$child/Chart.yaml" ]] || fail "bundled child chart is missing: $child"
  printf '%s\n' "$child"
}

install_chart() {
  local chart=$1 release=$2 namespace=$3
  local archive extra=()
  archive=$(find_chart "$chart")

  if [[ "$chart" == "agent-sandbox" || "$chart" == "saw-kata" ]]; then
    extra+=(--set enabled=true)
  fi
  # MODE is the default deployment mode and the infrastructure baseline;
  # explicit user modes can add the infrastructure selected above. The
  # saw-users chart requires Container and Kata users to set
  # values.deployment.mode explicitly, so an omitted mode fails validation.
  if [[ "$chart" == "saw-users" ]]; then
    extra+=(--set "defaults.openshellSaw.deployment.mode=$MODE")
  fi

  local helm_command=(upgrade --install) ownership=(--create-namespace)
  if [[ -n "$INSTALLER_RUN_ID" ]]; then
    helm_command=(install)
    ownership=(--labels "saw.redhat.com/owner-run-id=$INSTALLER_RUN_ID"
      --set-string "global.installerRunID=$INSTALLER_RUN_ID")
    local existing
    existing=$(oc get namespace "$namespace" --ignore-not-found -o name)
    if [[ -z "$existing" ]]; then
      oc create namespace "$namespace" --dry-run=client -o json |
        oc label --local -f - "saw.redhat.com/owner-run-id=$INSTALLER_RUN_ID" -o json |
        oc create -f -
    fi
  fi

  helm "${helm_command[@]}" "$release" "$archive" \
    --wait \
    --namespace "$namespace" \
    --values "$SITE_VALUES" \
    --set-string global.repoURL="$GLOBAL_REPO_URL" \
    --set-string global.targetRevision="$GLOBAL_TARGET_REVISION" \
    "${ownership[@]}" \
    "${extra[@]}"
}

# MODE is the infrastructure baseline, but a user's explicit
# values.deployment.mode can select a backend that needs more infrastructure.
# Render saw-users with the same values and install the union, so an explicit
# Container or Kata user never lacks its charts.
needs_agent_sandbox=false
needs_kata=false
case "$MODE" in
  container) needs_agent_sandbox=true ;;
  kata) needs_agent_sandbox=true; needs_kata=true ;;
esac
template_args=(
  --namespace openshell-agents
  --values "$SITE_VALUES"
  --set-string global.repoURL="$GLOBAL_REPO_URL"
  --set-string global.targetRevision="$GLOBAL_TARGET_REVISION"
  --set "defaults.openshellSaw.deployment.mode=$MODE"
)
if ! workspace_render=$(helm template saw-users "$(find_chart saw-users)" \
  --show-only templates/openshell-workspaces.yaml "${template_args[@]}"); then
  fail "cannot render saw-users with SITE_VALUES"
fi
if grep -qE '^[[:space:]]*saw\.redhat\.com/workspace-mode: kata[[:space:]]*$' <<<"$workspace_render"; then
  needs_agent_sandbox=true
  needs_kata=true
elif grep -qE '^[[:space:]]*saw\.redhat\.com/workspace-mode: container[[:space:]]*$' <<<"$workspace_render"; then
  needs_agent_sandbox=true
fi

install_chart openshell-keycloak openshell-keycloak saw-keycloak
if [[ "$needs_agent_sandbox" == true ]]; then
  install_chart agent-sandbox agent-sandbox agent-sandbox-system
fi
install_chart saw-users saw-users openshell-agents
install_chart openshell-rhdh openshell-rhdh rhdh
if [[ "$needs_kata" == true ]]; then
  install_chart saw-kata saw-kata openshift-sandboxed-containers-operator
fi
install_chart saw-telemetry saw-telemetry openshell-agents
install_chart governance-policy governance-policy openshell-agents
install_chart governance-interceptor governance-interceptor openshell-agents
