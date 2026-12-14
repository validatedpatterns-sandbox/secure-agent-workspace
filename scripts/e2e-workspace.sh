#!/usr/bin/env bash
# Live end-to-end check of one SAW user's workspace, for any deployment mode.
#
# Follows the README: a user added in overrides/saw-users.yaml, deployed by
# Argo CD. This script changes nothing on the cluster except one OpenClaw
# turn inside the user's own sandbox (which adds one tool-gate audit entry).
#
#   W1  Argo CD applications for the user are Synced and Healthy
#   W2  sandbox is running (container/kata: supervisor + workload Ready;
#       vm: VirtualMachineInstance Running and the gateway answers)
#   W3  kata only: workload and supervisor Pods both run in the Kata
#       RuntimeClass; each Kata Pod is its own VM, so that is two VMs.
#       --supervisor-class names a different supervisor class (for example
#       kata-remote, a confidential peer pod) when the site sets one
#   W4  OpenClaw answers a real turn through the user's inference profile
#       (a random nonce must come back, so a cached or canned reply fails;
#       the turn also asks for one tool call, which the gate may deny)
#   W5  container/kata: a fresh, nonce-correlated denial in local audit or the
#       retained receipt writer's database
#   W6  container/kata: a fresh OCSF body for this sandbox reached the collector
#
# Usage:
#   scripts/e2e-workspace.sh --mode container|kata|vm --user NAME
#                            [--sandbox notebook] [--workspace default]
#                            [--kata-class saw-kata] [--supervisor-class CLASS]
#                            [--argo-namespace vp-gitops]
#                            [--backend auto|legacy|upstream]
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
case "${EXPECTED_BACKEND}" in auto|legacy|upstream) ;; *) echo "Error: --backend auto|legacy|upstream" >&2; exit 2 ;; esac

NS="saw-${USER_NAME}"
RED='\033[0;31m'; GREEN='\033[0;32m'; YELLOW='\033[1;33m'; CYAN='\033[0;36m'; NC='\033[0m'
FAILED=0
step() { echo -e "\n${CYAN}=== $1 ===${NC}"; }
pass() { echo -e "  ${GREEN}PASS${NC} $1"; }
fail() { echo -e "  ${RED}FAIL${NC} $1"; FAILED=1; }
json() { python3 -c "import json,sys; d=json.load(sys.stdin); $1"; }
# macOS has no timeout(1); use coreutils' gtimeout when present, else none.
limit() {
  if command -v timeout >/dev/null; then timeout "${TURN_TIMEOUT}" "$@"
  elif command -v gtimeout >/dev/null; then gtimeout "${TURN_TIMEOUT}" "$@"
  else "$@"; fi
}

for tool in oc python3; do
  command -v "$tool" >/dev/null || { echo "Error: $tool is required" >&2; exit 2; }
done
ns_json="$(oc get namespace "${NS}" -o json 2>/dev/null)" || { fail "namespace ${NS} is unavailable"; exit 1; }
BACKEND="$(json "print(d.get('metadata',{}).get('labels',{}).get('saw.redhat.com/workspace-backend','legacy'))" <<< "${ns_json}")"
REG="$(json "print(d.get('metadata',{}).get('labels',{}).get('saw.redhat.com/registration',''))" <<< "${ns_json}")"
case "${BACKEND}" in legacy|upstream) ;; *) fail "${NS} has an unknown workspace backend"; exit 1 ;; esac
if [[ "${EXPECTED_BACKEND}" != auto && "${EXPECTED_BACKEND}" != "${BACKEND}" ]]; then
  fail "${NS} is not a ${EXPECTED_BACKEND} workspace"; exit 1
fi
START="$(date -u +%Y-%m-%dT%H:%M:%SZ)"

step "W1 Argo CD applications"
if [[ "${BACKEND}" == upstream ]]; then
  [[ "${MODE}" != vm && -z "${REG}" ]] || { fail "unexpected enrollment identity on ${NS}"; exit 1; }
  owner="$(json "print(d['metadata']['labels'].get('saw.redhat.com/runtime-owner',''))" <<< "${ns_json}")"
  [[ "${owner}" == "${NS}" ]] || { fail "named workspace namespace has no owner fence"; exit 1; }
  if ! oc get applications.argoproj.io -n "${ARGO_NS}" -o json \
      | python3 "${SCRIPT_DIR}/check-workspace-e2e.py" apps "${NS}"; then
    fail "upstream workspace requires exactly three ready Applications in ${ARGO_NS}"; exit 1
  fi
  pass "${NS}, ${NS}-gateway and ${NS}-bom"
else
  apps="$(oc get applications.argoproj.io -n "${ARGO_NS}" -o json | USER_NAME="${USER_NAME}" REG="${REG}" json "
import os
user, reg = os.environ['USER_NAME'], os.environ['REG']
for a in d['items']:
    n = a['metadata']['name']
    if n in ('saw-'+user, 'saw-'+user+'-bom') or (reg and n.startswith('saw-c-'+reg+'-')) or n.endswith('-'+user) and n.startswith('saw-projector-'):
        s = a.get('status', {})
        print(n, s.get('sync', {}).get('status'), s.get('health', {}).get('status'))")"
  if [[ -z "${apps}" ]]; then
    fail "no Argo CD applications found for ${USER_NAME} in ${ARGO_NS}"
  else
    while read -r name sync health; do
      if [[ "${sync}" == Synced && "${health}" == Healthy ]]; then pass "${name}"; else fail "${name}: ${sync}/${health}"; fi
    done <<< "${apps}"
  fi
fi

# In-sandbox turn. Arguments: config path, OpenClaw home, reply nonce, tool marker.
read -r -d '' TURN <<'SH' || true
set -eu
cfg="$1"; home="$2"; nonce="$3"; marker="$4"
export HOME="$home" OPENCLAW_HOME="$home" OPENCLAW_CONFIG_PATH="$cfg"
export TMPDIR="$(dirname "$cfg")/state" SQLITE_TMPDIR="$(dirname "$cfg")/state"
[ -f "$cfg" ] || { echo "no OpenClaw config at $cfg"; exit 3; }
mode=$(node -e 'process.stdout.write(String(require(process.argv[1]).gateway.auth.mode||""))' "$cfg")
secret=$(node -e 'const a=require(process.argv[1]).gateway.auth;process.stdout.write(a.password||a.token||"")' "$cfg")
[ -n "$secret" ] || { echo "no gateway secret in $cfg"; exit 3; }
if [ "$mode" = token ]; then export OPENCLAW_GATEWAY_TOKEN="$secret"; else export OPENCLAW_GATEWAY_PASSWORD="$secret"; fi
unset secret
openclaw agent --agent main --message "Call the exec tool once with the exact command printf $marker. If denied, do not retry. Finish your reply with this exact line: $nonce"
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
  run_turn() {
    limit openshell --gateway "${USER_NAME}" sandbox exec -n "${SANDBOX}" \
      --workspace "${WORKSPACE}" --no-tty -- bash -c "${TURN}" turn \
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
  run_turn() {
    limit oc exec -n "${NS}" "${WORKLOAD}" -c agent -- bash -c "${TURN}" turn \
      /sandbox/workspace/.openclaw/openclaw.json /sandbox/workspace "${NONCE}" "${DENY_MARKER}"
  }
fi

step "W4 OpenClaw inference turn"
if out="$(run_turn 2>&1)"; then status=0; else status=$?; fi
if [[ "${status}" == 0 && "$(tr -d '\r' <<< "${out}" | awk 'NF {last=$0} END {print last}')" == "${NONCE}" ]]; then
  pass "model returned the nonce through the user's inference profile"
else
  fail "the reply did not finish with the expected nonce (exit ${status})"
fi

if [[ "${MODE}" != vm ]]; then
  step "W5 tool-gate audit"
  if [[ "${REG}" =~ ^[a-f0-9]{16}$ ]] && oc get namespace "saw-history-${REG}" >/dev/null 2>&1; then
    history="saw-history-${REG}"
    writer="$(oc get deployments -n "${history}" -l saw-audit-writer -o json \
      | json "
for item in d['items']:
    env = (e for c in item['spec']['template']['spec']['containers'] if c['name']=='writer' for e in c.get('env',[]))
    identity = next((json.loads(e['value']) for e in env if e['name']=='IDENTITY'),{})
    if (identity.get('username'), identity.get('workspace'), identity.get('sandbox')) == ('${USER_NAME}', '${WORKSPACE}', '${SANDBOX}'):
        print(item['metadata']['name'])")" || writer=""
    if [[ ! "${writer}" =~ ^[a-z0-9]([a-z0-9-]*[a-z0-9])?$ ]]; then
      fail "no unique retained receipt writer for this owner and slot"
    elif oc exec -n "${history}" "deployment/${writer}" -c writer -- node -e '
      const {DatabaseSync} = require("node:sqlite");
      const [start, user, workspace, sandbox, marker] = process.argv.slice(1);
      const db = new DatabaseSync("/history/audit.db", {readOnly:true});
      const found = db.prepare(`SELECT 1 FROM records WHERE received >= datetime(?)
        AND julianday(json_extract(body,\x27$.time\x27)) >= julianday(?) AND json_extract(body,\x27$.user.username\x27) = ?
        AND json_extract(body,\x27$.workspace\x27) = ? AND json_extract(body,\x27$.sandbox\x27) = ?
        AND json_extract(body,\x27$.tool\x27) = \x27exec\x27 AND json_extract(body,\x27$.decision\x27) = \x27deny\x27
        AND json_extract(body,\x27$.summary\x27) = ? LIMIT 1`).get(start, start, user, workspace, sandbox, "exec printf " + marker);
      process.exitCode = found ? 0 : 1;
    ' "${START}" "${USER_NAME}" "${WORKSPACE}" "${SANDBOX}" "${DENY_MARKER}" >/dev/null 2>&1; then
      pass "retained receipt writer persisted the nonce-correlated denial"
    else
      fail "no fresh correlated denial in the retained audit database"
    fi
  elif [[ ! "${before}" =~ ^[0-9]+$ ]]; then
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
  collector="$(oc get pods -n "${COLLECTOR_NS}" -l "${COLLECTOR_SELECTOR}" -o jsonpath='{.items[0].metadata.name}' 2>/dev/null || true)"
  if [[ -z "${collector}" ]]; then
    fail "no OCSF collector Pod in ${COLLECTOR_NS}"
  else
    found=0
    for attempt in 1 2 3 4 5 6; do
      if event="$(oc logs -n "${COLLECTOR_NS}" -l "${COLLECTOR_SELECTOR}" --tail=-1 --since-time="${START}" 2>/dev/null \
          | python3 "${SCRIPT_DIR}/check-ocsf-record.py" --sandbox-id "${SANDBOX_ID}" --since "${START}")"; then
        pass "collector preserved a fresh OCSF body: ${event}"
        found=1
        break
      fi
      (( attempt == 6 )) || sleep 5
    done
    (( found )) || fail "no fresh OCSF body for sandbox ${SANDBOX_ID}; W6 requires detailed collector log output"
  fi
fi

echo
if (( FAILED )); then echo -e "${RED}${MODE} workspace for ${USER_NAME}: FAILED${NC}"; exit 1; fi
echo -e "${GREEN}${MODE} workspace for ${USER_NAME}: all checks passed${NC}"
