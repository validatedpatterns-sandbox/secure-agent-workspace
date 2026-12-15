#!/usr/bin/env bash
# Check that the expected governance engine is the one actually enforcing.
#
#   verify-governance.sh interceptor|apf [name:mode ...]
#   e.g. verify-governance.sh apf valvm:vm valpod:container
#
#   G1  Argo CD application governance-interceptor is Synced/Healthy
#   G2  Service governance-interceptor has ready endpoints (either engine
#       serves it; APF keeps the name through fullnameOverride)
#   G3  engine objects: interceptor -> its own Deployment and no governance-apf
#       application; apf -> governance-apf Synced/Healthy plus its bundle,
#       trust and pull-secret objects
#   G4  per user: the gateway's last "interceptors initialized" line. One
#       binding per RPC phase, read from the charts (expected-bindings.py):
#       interceptor = VM 5, container 8 today. APF on a VM uses its own
#       declarations (dynamic), so any other count. Container/Kata gateways
#       hard-code binding_policy=allowlist, which APF can't satisfy: under APF
#       their result is reported as a known gap, not a pass.
#       The other engine's count means the gateway has not restarted since
#       the switch.
#   G5  per user with a configured openshell CLI gateway: an approved
#       provider type (nvidia) is accepted and an unapproved one (custom) is
#       denied. Creates and deletes two dummy providers, nothing else.
#
# Env: NS (default openshell-agents), ARGO_NS (default vp-gitops),
#      BINDINGS_VM / BINDINGS_CONTAINER override the interceptor counts
# Exit 0 all pass, 1 any FAIL. NOTE lines are informational.
set -uo pipefail

engine="${1:-}"; shift || true
case "$engine" in interceptor|apf) ;; *) echo "usage: $0 interceptor|apf [name:mode ...]" >&2; exit 2 ;; esac
NS="${NS:-openshell-agents}"
ARGO_NS="${ARGO_NS:-vp-gitops}"
repo="$(cd "$(dirname "$0")/../../../.." && pwd)"
read -r _vm _ct < <(python3 "$(dirname "$0")/expected-bindings.py" | tr ' ' '\n' | cut -d= -f2 | tr '\n' ' ')
BINDINGS_VM="${BINDINGS_VM:-$_vm}" BINDINGS_CONTAINER="${BINDINGS_CONTAINER:-$_ct}"

failed=0
pass() { echo "  PASS  $*"; }
fail() { echo "  FAIL  $*"; failed=1; }
note() { echo "  NOTE  $*"; }

app_state() {  # prints "<sync> <health>" or "missing"
  oc get applications.argoproj.io -n "$ARGO_NS" "$1" \
    -o jsonpath='{.status.sync.status} {.status.health.status}' 2>/dev/null || echo missing
}

echo "=== governance: $engine ==="

s="$(app_state governance-interceptor)"
[ "$s" = "Synced Healthy" ] && pass "G1 application governance-interceptor Synced/Healthy" \
  || fail "G1 application governance-interceptor: ${s:-missing}"

ready="$(oc get endpoints governance-interceptor -n "$NS" -o jsonpath='{.subsets[*].addresses[*].ip}' 2>/dev/null)"
[ -n "$ready" ] && pass "G2 service governance-interceptor has ready endpoints" \
  || fail "G2 service governance-interceptor has no ready endpoints in $NS"

apf_app="$(app_state governance-apf)"
if [ "$engine" = interceptor ]; then
  oc get deployment governance-interceptor -n "$NS" >/dev/null 2>&1 \
    && pass "G3 interceptor Deployment present" || fail "G3 interceptor Deployment missing in $NS"
  [ "$apf_app" = missing ] && pass "G3 no governance-apf application" \
    || fail "G3 governance-apf application still exists ($apf_app); the switch back has not finished"
else
  [ "$apf_app" = "Synced Healthy" ] && pass "G3 application governance-apf Synced/Healthy" \
    || fail "G3 application governance-apf: $apf_app"
  for obj in configmap/governance-apf-bundle configmap/governance-apf-trust secret/ghcr-pull; do
    oc get "$obj" -n "$NS" >/dev/null 2>&1 && pass "G3 $obj" || fail "G3 $obj missing in $NS"
  done
fi

bindings_line() {  # $1 user, $2 mode
  if [ "$2" = vm ]; then
    (cd "$repo" && make -s saw-vm-ssh OPENSHELL_SAW_NAME="$1" \
      CMD='journalctl --user -u openshell-gateway.service --no-pager | grep "interceptors initialized" | tail -1' 2>/dev/null)
  else
    local pod
    for pod in $(oc get pods -n "saw-$1" -o name 2>/dev/null); do
      oc logs -n "saw-$1" "$pod" --all-containers 2>/dev/null | grep 'interceptors initialized' | tail -1
    done | tail -1
  fi
}

for spec in "$@"; do
  user="${spec%%:*}" mode="${spec#*:}"
  echo "--- $user ($mode)"
  line="$(bindings_line "$user" "$mode")"
  got="$(grep -oE 'bindings=[0-9]+' <<<"$line" | tail -1 | cut -d= -f2)"
  base="$BINDINGS_VM"; [ "$mode" = vm ] || base="$BINDINGS_CONTAINER"
  if [ "$mode" = vm ]; then fix="make saw-restart OPENSHELL_SAW_NAME=$user"
  else fix="restart the gateway pod: oc delete pod -n saw-$user $user-gateway-0"; fi
  if [ -z "$got" ]; then
    note "G4 no 'interceptors initialized' line found for $user (log rotated, or gateway not reachable)"
  elif [ "$engine" = interceptor ]; then
    if [ "$got" = "$base" ]; then pass "G4 gateway started with $got bindings (interceptor, allowlist)"
    else fail "G4 gateway started with $got bindings, expected $base for the interceptor ($fix)"; fi
  elif [ "$mode" = vm ]; then
    if [ "$got" != "$base" ]; then pass "G4 gateway started with $got bindings (APF, dynamic)"
    else fail "G4 gateway still has the interceptor's $base bindings under APF ($fix)"; fi
  else
    fail "G4 KNOWN GAP: $mode gateways hard-code binding_policy=allowlist; APF needs dynamic (charts/openshell-saw-kubernetes/templates/gateway-config.yaml). Gateway reports $got bindings"
  fi

  if ! command -v openshell >/dev/null || ! openshell --gateway "$user" provider list-profiles >/dev/null 2>&1; then
    note "G5 skipped: no logged-in openshell CLI gateway named $user (make saw-configure OPENSHELL_SAW_NAME=$user; make login)"
    continue
  fi
  gw() { openshell --gateway "$user" "$@" 2>&1; }
  gw provider delete saw-validate-ok >/dev/null; gw provider delete saw-validate-blocked >/dev/null
  if out="$(gw provider create --name saw-validate-ok --type nvidia --credential NVIDIA_API_KEY=saw-validate-dummy)"; then
    pass "G5 approved provider type nvidia accepted"
  else
    fail "G5 approved provider type nvidia refused: $(tail -1 <<<"$out")"
  fi
  if out="$(gw provider create --name saw-validate-blocked --type custom --credential KEY=saw-validate-dummy)"; then
    fail "G5 unapproved provider type custom was ACCEPTED (governance not enforcing)"
  else
    pass "G5 unapproved provider type custom denied"
  fi
  gw provider delete saw-validate-ok >/dev/null; gw provider delete saw-validate-blocked >/dev/null
done

echo
[ "$failed" = 0 ] && echo "governance $engine: PASS" || echo "governance $engine: FAIL"
exit "$failed"
