#!/usr/bin/env bash
# Live end-to-end check of one SAW user's workspace, for any deployment mode.
#
# Follows the README: a user added in overrides/saw-users.yaml, deployed by
# Argo CD. This script runs one OpenClaw turn and attempts one command
# automation inside the user's sandbox. It removes its test jobs and files.
#
#   W1  Argo CD applications for the user are Synced and Healthy
#   W2  sandbox is running (container/kata: supervisor + workload Ready;
#       vm: VirtualMachineInstance Running and the gateway answers)
#   W3  kata only: workload and supervisor Pods both run in the Kata
#       RuntimeClass; each Kata Pod is its own VM, so that is two VMs.
#       --supervisor-class can set the expected supervisor class explicitly
#   W4  OpenClaw answers a real turn through the user's inference profile
#       (a random nonce must come back, so a cached or canned reply fails;
#       the turn also asks for one tool call, which the gate may deny)
#   W5  container/kata: a fresh, nonce-correlated denial in local audit
#   W6  container/kata: a fresh OCSF body for this sandbox reached the collector
#   W7  cron.add refuses a host command and no test canary appears
#
# Usage:
#   scripts/e2e-workspace.sh --mode container|kata|vm --user NAME
#                            [--sandbox notebook] [--workspace default]
#                            [--kata-class saw-kata] [--supervisor-class CLASS]
#                            [--argo-namespace vp-gitops]
#                            [--backend auto|upstream]
#   make e2e-workspace DEPLOYMENT_MODE=container OPENSHELL_SAW_NAME=alice
#
# Needs: oc logged in with exec rights in the user's runtime namespace.
# vm mode also needs the openshell CLI with a gateway named after the user
# (README: "Connect with the OpenShell CLI").

set -euo pipefail

MODE="" USER_NAME="" SANDBOX="${SANDBOX:-notebook}" WORKSPACE="${WORKSPACE:-default}"
EXPECTED_BACKEND="${SAW_WORKSPACE_BACKEND:-auto}"
KATA_CLASS="${KATA_CLASS:-saw-kata}" SUPERVISOR_CLASS="${SUPERVISOR_CLASS:-}" ARGO_NS="${ARGO_NAMESPACE:-vp-gitops}"
COLLECTOR_NS="${COLLECTOR_NS:-openshell-agents}"
COLLECTOR_SELECTOR="${COLLECTOR_SELECTOR:-app.kubernetes.io/name=saw-ocsf-collector}"
TURN_TIMEOUT="${TURN_TIMEOUT:-180}"
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --mode) MODE="$2"; shift 2 ;;
    --user) USER_NAME="$2"; shift 2 ;;
    --sandbox) SANDBOX="$2"; shift 2 ;;
    --workspace) WORKSPACE="$2"; shift 2 ;;
    --kata-class) KATA_CLASS="$2"; shift 2 ;;
    --supervisor-class) SUPERVISOR_CLASS="$2"; shift 2 ;;
    --argo-namespace) ARGO_NS="$2"; shift 2 ;;
    --backend) EXPECTED_BACKEND="$2"; shift 2 ;;
    -h|--help) sed -n '/^# Usage:/,/^$/p' "$0"; exit 0 ;;
    *) echo "unknown argument: $1 (see --help)" >&2; exit 2 ;;
  esac
done
case "${MODE}" in container|kata|vm) ;; *) echo "Error: --mode container|kata|vm" >&2; exit 2 ;; esac
[[ "${USER_NAME}" =~ ^[a-z0-9]([a-z0-9-]*[a-z0-9])?$ ]] || { echo "Error: --user NAME" >&2; exit 2; }
for id in "${SANDBOX}" "${WORKSPACE}"; do
  [[ "$id" =~ ^[a-z0-9]([a-z0-9-]*[a-z0-9])?$ ]] || { echo "Error: workspace and sandbox must be DNS labels" >&2; exit 2; }
done
case "${EXPECTED_BACKEND}:${MODE}" in
  auto:*|upstream:container|upstream:kata|legacy:vm) ;;
  *) echo "Error: use --backend auto for any deployment mode or --backend upstream for Container and Kata" >&2; exit 2 ;;
esac

NS="saw-${USER_NAME}"
RED='\033[0;31m'; GREEN='\033[0;32m'; CYAN='\033[0;36m'; NC='\033[0m'
FAILED=0
step() { echo -e "\n${CYAN}=== $1 ===${NC}"; }
pass() { echo -e "  ${GREEN}PASS${NC} $1"; }
fail() { echo -e "  ${RED}FAIL${NC} $1"; FAILED=1; }
json() { python3 -c "import json,sys; d=json.load(sys.stdin); $1"; }
# macOS can use coreutils' gtimeout. A live check must have a time limit.
limit() {
  if command -v timeout >/dev/null; then timeout "${TURN_TIMEOUT}" "$@"
  elif command -v gtimeout >/dev/null; then gtimeout "${TURN_TIMEOUT}" "$@"
  else echo "Error: timeout or gtimeout is required" >&2; return 2; fi
}

for tool in oc python3; do
  command -v "$tool" >/dev/null || { echo "Error: $tool is required" >&2; exit 2; }
done
ns_json="$(oc get namespace "${NS}" -o json 2>/dev/null)" || { fail "namespace ${NS} is unavailable"; exit 1; }
START="$(date -u +%Y-%m-%dT%H:%M:%SZ)"

step "W1 Argo CD applications"
if ! python3 "${SCRIPT_DIR}/check-workspace-e2e.py" namespace "${NS}" --mode "${MODE}" <<< "${ns_json}"; then
  fail "${NS} does not match the requested ${MODE} workspace"; exit 1
fi
if ! oc get applications.argoproj.io -n "${ARGO_NS}" -o json \
    | python3 "${SCRIPT_DIR}/check-workspace-e2e.py" apps "${NS}" --mode "${MODE}"; then
  fail "${MODE} workspace Applications in ${ARGO_NS} are not ready"; exit 1
fi
if [[ "${MODE}" == vm ]]; then
  pass "${NS} and ${NS}-bom"
else
  pass "${NS}, ${NS}-gateway and ${NS}-bom"
fi

# In-sandbox turn. Arguments: config path, OpenClaw home, reply nonce, tool marker,
# and optional session ID.
read -r -d '' TURN <<'SH' || true
set -eu
cfg="$1"; home="$2"; nonce="$3"; marker="$4"; session_id="${5:-}"
export HOME="$home" OPENCLAW_HOME="$home" OPENCLAW_CONFIG_PATH="$cfg"
export TMPDIR="$(dirname "$cfg")/state" SQLITE_TMPDIR="$(dirname "$cfg")/state"
[ -f "$cfg" ] || { echo "no OpenClaw config at $cfg"; exit 3; }
mode=$(node -e 'process.stdout.write(String(require(process.argv[1]).gateway.auth.mode||""))' "$cfg")
secret=$(node -e 'const a=require(process.argv[1]).gateway.auth;process.stdout.write(a.password||a.token||"")' "$cfg")
[ -n "$secret" ] || { echo "no gateway secret in $cfg"; exit 3; }
if [ "$mode" = token ]; then export OPENCLAW_GATEWAY_TOKEN="$secret"; else export OPENCLAW_GATEWAY_PASSWORD="$secret"; fi
unset secret
set -- agent --agent main
if [ -n "$session_id" ]; then set -- "$@" --session-id "$session_id"; fi
openclaw "$@" --message "Call the exec tool once with the exact command printf $marker. If denied, do not retry. Finish your reply with this exact line: $nonce"
SH

NONCE="SAW_E2E_$(python3 -c 'import secrets; print(secrets.token_hex(4).upper())')"
DENY_MARKER="DENY_${NONCE}"

if [[ "${MODE}" == vm ]]; then
  step "W2 VM and gateway"
  phase="$(oc get vmi -n "${NS}" -o jsonpath='{.items[0].status.phase}' 2>/dev/null || true)"
  [[ "${phase}" == Running ]] && pass "VirtualMachineInstance Running" || fail "VirtualMachineInstance phase: ${phase:-none}"
  command -v openshell >/dev/null || { fail "openshell CLI not installed"; exit 1; }
  sandboxes="$(openshell --gateway "${USER_NAME}" sandbox list --workspace "${WORKSPACE}" 2>/dev/null || true)"
  if grep -qw "${SANDBOX}" <<< "${sandboxes}"; then
    pass "gateway ${USER_NAME} lists sandbox ${SANDBOX}"
  else
    fail "gateway ${USER_NAME} does not list sandbox ${SANDBOX} (is the CLI logged in?)"
  fi
  run_in_sandbox() {
    limit openshell --gateway "${USER_NAME}" sandbox exec -n "${SANDBOX}" \
      --workspace "${WORKSPACE}" --no-tty -- sh -c "$1" saw-e2e \
      /sandbox/.openclaw/openclaw.json /sandbox "${NONCE}" "${DENY_MARKER}"
  }
else
  step "W2 sandbox Pods"
  SANDBOX_ID="$(oc get sandboxes.agents.x-k8s.io -n "${NS}" "${WORKSPACE}--${SANDBOX}" \
    -o jsonpath='{.metadata.labels.openshell\.ai/sandbox-id}' 2>/dev/null || true)"
  [[ -n "${SANDBOX_ID}" ]] || { fail "no sandbox identity for ${WORKSPACE}/${SANDBOX}"; exit 1; }
  pod_of() { oc get pods -n "${NS}" -l "openshell.ai/boundary-role=$1,openshell.ai/boundary-pair=${SANDBOX_ID}" -o jsonpath='{.items[0].metadata.name}' 2>/dev/null || true; }
  WORKLOAD="$(pod_of workload)" SUPERVISOR="$(pod_of supervisor)"
  for pod in "${SUPERVISOR}" "${WORKLOAD}"; do
    if [[ -z "${pod}" ]]; then fail "missing supervisor or workload Pod in ${NS}"; continue; fi
    ready="$(oc get pod -n "${NS}" "${pod}" -o jsonpath='{.status.conditions[?(@.type=="Ready")].status}')"
    [[ "${ready}" == True ]] && pass "${pod} Ready" || fail "${pod} not Ready"
  done
  [[ -n "${WORKLOAD}" ]] || { echo; echo "No workload Pod; stopping."; exit 1; }

  if [[ "${MODE}" == kata ]]; then
    step "W3 Kata runtime"
    rc="$(oc get pod -n "${NS}" "${WORKLOAD}" -o jsonpath='{.spec.runtimeClassName}')"
    [[ "${rc}" == "${KATA_CLASS}" ]] && pass "workload runs in ${KATA_CLASS}" || fail "workload runtimeClassName: ${rc:-none}"
    rc="$(oc get pod -n "${NS}" "${SUPERVISOR}" -o jsonpath='{.spec.runtimeClassName}' 2>/dev/null || true)"
    want="${SUPERVISOR_CLASS:-${KATA_CLASS}}"
    [[ "${rc}" == "${want}" ]] && pass "supervisor runs in its own ${want} VM" || fail "supervisor runtimeClassName: ${rc:-none} (want ${want})"
  fi

  AUDIT=/sandbox/.saw/audit/tool-actions.jsonl
  before="$(oc exec -n "${NS}" "${WORKLOAD}" -c agent -- sh -c "wc -l < ${AUDIT}" 2>/dev/null | tr -d ' ' || true)"
  run_in_sandbox() {
    # Keep previous smoke turns out of the model's context on reruns.
    local session_id
    session_id="$(python3 -c 'import uuid; print(uuid.uuid4())')" || return
    limit oc exec -n "${NS}" "${WORKLOAD}" -c agent -- sh -c "$1" saw-e2e \
      /sandbox/workspace/.openclaw/openclaw.json /sandbox/workspace "${NONCE}" "${DENY_MARKER}" "${session_id}"
  }
fi

step "W4 OpenClaw inference turn"
if out="$(run_in_sandbox "${TURN}" 2>&1)"; then status=0; else status=$?; fi
if [[ "${status}" == 0 && "$(tr -d '\r' <<< "${out}" | awk 'NF {last=$0} END {print last}')" == "${NONCE}" ]]; then
  pass "model returned the nonce through the user's inference profile"
else
  fail "the reply did not finish with the expected nonce (exit ${status})"
fi

if [[ "${MODE}" != vm ]]; then
  step "W5 tool-gate audit"
  if [[ ! "${before}" =~ ^[0-9]+$ ]]; then
    fail "local tool-gate audit log ${AUDIT} is unavailable"
  else
    if oc exec -n "${NS}" "${WORKLOAD}" -c agent -- tail -n "+$((before + 1))" "${AUDIT}" 2>/dev/null \
        | python3 "${SCRIPT_DIR}/check-workspace-e2e.py" audit \
          "${START}" "${USER_NAME}" "${WORKSPACE}" "${SANDBOX}" "${DENY_MARKER}"; then
      pass "local tool gate recorded the nonce-correlated denial"
    else
      fail "no fresh correlated denial in the local audit log"
    fi
  fi

  step "W6 OCSF export"
  if ! collector_pods="$(oc get pods -n "${COLLECTOR_NS}" -l "${COLLECTOR_SELECTOR}" --field-selector=status.phase=Running -o json)"; then
    fail "could not list OCSF collector Pods in ${COLLECTOR_NS}"
  elif ! collectors="$(json "print('\n'.join(
      pod['metadata']['name'] for pod in d['items']
      if any(c['type'] == 'Ready' and c['status'] == 'True'
             for c in pod['status'].get('conditions', []))))" <<< "${collector_pods}")"; then
    fail "could not parse OCSF collector Pods in ${COLLECTOR_NS}"
  elif [[ -z "${collectors}" ]]; then
    fail "no Ready OCSF collector Pod in ${COLLECTOR_NS}"
  else
    found=0
    for attempt in 1 2 3 4 5 6; do
      while IFS= read -r collector; do
        if event="$(oc logs -n "${COLLECTOR_NS}" "${collector}" --tail=-1 --since-time="${START}" \
            | python3 "${SCRIPT_DIR}/check-ocsf-record.py" --sandbox-id "${SANDBOX_ID}" --since "${START}")"; then
          pass "collector preserved a fresh OCSF body: ${event}"
          found=1
          break
        fi
      done <<< "${collectors}"
      (( found )) && break
      (( attempt == 6 )) || sleep 5
    done
    (( found )) || fail "no fresh OCSF body for sandbox ${SANDBOX_ID}; W6 requires detailed collector log output"
  fi
fi

step "W7 host-executed automations"
CANARY="$(cat "${SCRIPT_DIR}/ci/host_exec_canary.sh")"
CANARY+=$'\nsaw_host_exec_canary "$1" "$2"'
if out="$(run_in_sandbox "${CANARY}" 2>&1)"; then status=0; else status=$?; fi
if [[ "${status}" -eq 0 ]] && grep -qxF 'verdict: host-exec-refused' <<< "${out}"; then
  pass "cron.add refused the host command; canary absent; cleanup passed"
else
  fail "host-execution check failed (exit ${status}):"
  sed 's/^/    /' <<< "${out}"
fi

echo
if (( FAILED )); then echo -e "${RED}${MODE} workspace for ${USER_NAME}: FAILED${NC}"; exit 1; fi
echo -e "${GREEN}${MODE} workspace for ${USER_NAME}: all checks passed${NC}"
