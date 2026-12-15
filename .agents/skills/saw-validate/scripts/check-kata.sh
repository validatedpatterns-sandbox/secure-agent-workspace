#!/usr/bin/env bash
# Read-only: can this cluster run Kata workspaces right now?
# Prints KATA=supported or KATA=unsupported, then one KATA_REASON= line per
# problem, and KATA_STAGE:
#   ready          runtime active, workspaces can use it
#   no-operator    sandboxed containers operator not installed (the pattern
#                  installs it; expected before the first pattern install)
#   no-runtime     operator installed, no KataConfig (saw-kata app is off)
#   installing     KataConfig exists, workers not ready yet (rebooting)
#   selector-mismatch  Kata runs on a node, but the saw-kata RuntimeClass
#                  selects a label no node has (single-node clusters: the
#                  operator installs on the master pool, saw-kata expects the
#                  kata-oc worker pool). Fix: kata-enable.py on --single-node
#   incomplete     runtime present but a RuntimeClass/label/node check failed
# Also prints KATA_SINGLE_NODE=yes|no: on a single-node cluster, installing the
# runtime reboots the only node, so the API (and Vault) go down for a while. Exit 0 when supported, 3 when not (a warning, not an error), 2 when
# oc cannot reach the cluster.
#
# Env: KATA_CLASS (default saw-kata), the RuntimeClass workspaces run in.
set -uo pipefail

repo="$(cd "$(dirname "$0")/../../../.." && pwd)"
class="${KATA_CLASS:-saw-kata}"
reasons=()
operator=yes kataconfigs=0 readynodes=0 class_nodes=unknown kata_nodes=0
nodes="$(oc get nodes --no-headers 2>/dev/null | wc -l | tr -d ' ')"
workers="$(oc get nodes -l 'node-role.kubernetes.io/worker,!node-role.kubernetes.io/control-plane' --no-headers 2>/dev/null | wc -l | tr -d ' ')"
[ "$nodes" = 1 ] || [ "$workers" = 0 ] && single=yes || single=no
echo "KATA_SINGLE_NODE=$single"

oc whoami >/dev/null 2>&1 || { echo "KATA=unknown"; echo "KATA_REASON=oc is not logged in"; exit 2; }

# 1. The OSC operator (same gate the enrollment uses)
if ! python3 "$repo/scripts/check-sandboxed-operator.py" >/dev/null 2>&1; then
  reasons+=("OpenShift sandboxed containers operator is not installed or its CSV is not Succeeded (make kata-operator-check)")
  operator=no
fi

# 2. A KataConfig with ready nodes
kc="$(oc get kataconfig -o json 2>/dev/null || true)"
if [ -z "$kc" ]; then
  reasons+=("KataConfig API not found (operator missing)")
else
  read -r count ready < <(python3 -c '
import json,sys
items=json.load(sys.stdin).get("items",[])
ready=0
for k in items:
    n=(k.get("status") or {}).get("kataNodes") or {}
    ready+=int(n.get("readyNodeCount") or len(n.get("installed") or []))
print(len(items), ready)' <<<"$kc")
  kataconfigs="$count" readynodes="$ready"
  if [ "$count" = 0 ]; then
    reasons+=("no KataConfig: the Kata runtime is not installed on any worker (enable the saw-kata application, it reboots workers)")
  elif [ "$ready" = 0 ]; then
    reasons+=("KataConfig exists but reports no ready Kata nodes yet (oc get kataconfig -o yaml; oc get mcp)")
  fi
fi

# 3. The operator's kata class and the attachable copy SAW uses
oc get runtimeclass kata >/dev/null 2>&1 || reasons+=("RuntimeClass kata is missing")
rc="$(oc get runtimeclass "$class" -o json 2>/dev/null || true)"
if [ -z "$rc" ]; then
  reasons+=("RuntimeClass $class is missing (created by the saw-kata application)")
else
  handler="$(python3 -c 'import json,sys; print(json.load(sys.stdin).get("handler",""))' <<<"$rc")"
  attachable="$(python3 -c 'import json,sys; print((json.load(sys.stdin)["metadata"].get("labels") or {}).get("openshell.ai/sandbox-attachable",""))' <<<"$rc")"
  [ "$handler" = kata ] || reasons+=("RuntimeClass $class has handler '$handler', expected kata")
  [ "$attachable" = true ] || reasons+=("RuntimeClass $class lacks label openshell.ai/sandbox-attachable=true")
  # 4. Ready nodes matching the class's node selector
  sel="$(python3 -c '
import json,sys
s=((json.load(sys.stdin).get("scheduling") or {}).get("nodeSelector") or {})
print(",".join(f"{k}={v}" for k,v in s.items()))' <<<"$rc")"
  if [ -n "$sel" ]; then
    nready="$(oc get nodes -l "$sel" -o json 2>/dev/null | python3 -c '
import json,sys
n=0
for i in json.load(sys.stdin).get("items",[]):
    n+=any(c["type"]=="Ready" and c["status"]=="True" for c in i["status"].get("conditions",[]))
print(n)' 2>/dev/null || echo 0)"
    class_nodes="${nready:-0}"
    [ "${nready:-0}" -gt 0 ] || reasons+=("no Ready node matches $class nodeSelector ($sel)")
  fi
fi

# Where does the operator's own kata class schedule?
ksel="$(oc get runtimeclass kata -o json 2>/dev/null | python3 -c '
import json,sys
s=((json.load(sys.stdin).get("scheduling") or {}).get("nodeSelector") or {})
print(",".join(f"{k}={v}" for k,v in s.items()))' 2>/dev/null)"
[ -n "$ksel" ] && kata_nodes="$(oc get nodes -l "$ksel" --no-headers 2>/dev/null | grep -c ' Ready ')"

if [ ${#reasons[@]} -eq 0 ]; then
  echo "KATA=supported"
  echo "KATA_STAGE=ready"
  echo "KATA_CLASS=$class"
  exit 0
fi
echo "KATA=unsupported"
if [ "$operator" = no ]; then stage=no-operator
elif [ "$kataconfigs" = 0 ]; then stage=no-runtime
elif [ "$readynodes" = 0 ]; then stage=installing
elif [ "$class_nodes" = 0 ] && [ "${kata_nodes:-0}" -gt 0 ]; then stage=selector-mismatch
else stage=incomplete; fi
echo "KATA_STAGE=$stage"
for r in "${reasons[@]}"; do echo "KATA_REASON=$r"; done
exit 3
