#!/usr/bin/env bash
# Run inside NVIDIA APF's e2e/with-kind-stack.sh environment.
set -euo pipefail

name=apf-cli-readiness
logs=${APF_E2E_LOG_DIR:?Run this check with the NVIDIA kind stack}
cli=${APF_E2E_OPENSHELL_CLI:?Missing OpenShell CLI}
version=${APF_E2E_OPENSHELL_VERSION:?Missing OpenShell version}
gateway=("$cli" --gateway-endpoint "$APF_E2E_GATEWAY_URL" --gateway-insecure)
kube=(kubectl --context "kind-${KIND_CLUSTER:?Missing kind cluster}" -n "${OPENSHELL_NS:?Missing OpenShell namespace}")

mkdir -p "$logs"
umask 077

collect_failure() {
  local status=$?
  if (( status != 0 )); then
    if ! "${kube[@]}" logs "statefulset/${OPENSHELL_RELEASE:?Missing gateway release}" -c openshell-gateway > "$logs/gateway-readiness.log" 2>&1; then
      printf '%s\n' 'Could not read the gateway log.' >&2
    fi
    if ! "${kube[@]}" logs -l openshell.ai/boundary-role=supervisor --tail=100 > "$logs/supervisor-readiness.log" 2>&1; then
      printf '%s\n' 'Could not read the supervisor log.' >&2
    fi
    if ! "${kube[@]}" get pods -o wide > "$logs/pods-readiness.log" 2>&1; then
      printf '%s\n' 'Could not read the OpenShell pod status.' >&2
    fi
    if ! timeout 20s "${gateway[@]}" sandbox get "$name" -o json 2> "$logs/cli-status.log" |
        jq '{phase, conditions: [.conditions[]? | {type, status, reason}]}' > "$logs/cli-phase.json"; then
      printf '%s\n' 'Could not read the sandbox phase from OpenShell.' >&2
    fi
    printf 'APF kind readiness check failed. Diagnostics are in %s\n' "$logs" >&2
  fi
  exit "$status"
}
trap collect_failure EXIT

bash "$(dirname "${BASH_SOURCE[0]}")/check-portal-apf-policy.sh" "kind-${KIND_CLUSTER}"
test "$("$cli" --version)" = "openshell $version"
timeout 20s "${gateway[@]}" gateway info > "$logs/cli-gateway-info.log" 2>&1
test "$(awk '$1 == "Version:" {print $2}' "$logs/cli-gateway-info.log")" = "$version"
timeout 330s "${gateway[@]}" sandbox create --name "$name" --detach -- sleep 3600 > "$logs/cli-create.log" 2>&1
timeout 20s "${gateway[@]}" sandbox get "$name" -o json 2> "$logs/cli-status.log" |
  jq -e '{phase, hasBundle: ((.annotations // {}) | has("apf.nvidia.com/bundle-id")),
                hasProvenance: ((.annotations // {}) | has("apf.nvidia.com/provenance-token"))}
          | select(.phase == "Ready" and .hasBundle and .hasProvenance)' > "$logs/cli-phase.json"
printf '%s\n' 'OpenShell CLI reported Ready and APF provenance.'
