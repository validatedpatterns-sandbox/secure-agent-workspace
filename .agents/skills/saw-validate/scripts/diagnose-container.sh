#!/usr/bin/env bash
# Read-only diagnosis of a container/Kata workspace, for when W4 (the model
# turn) fails or a sandbox won't become Ready. Prints PASS/FAIL/NOTE lines.
#
#   diagnose-container.sh <user>
#
#   D1  credential: the supervisors' recent logs have no "prohibited
#       characters" rejections (a key stored with a newline or space; the
#       agent then reports a provider HTTP 500)
#   D2  credential Secret values in the control namespace have no
#       whitespace (lengths only; values are never printed)
#   D3  reconciler <-> gateway trust, judged with D5: UNKNOWN_CA lines are
#       normal while each reconcile session waits ~1 min for its CA, so they
#       only count when a sandbox is also not Ready (the session-CA race:
#       each reconciler session publishes a CA to <user>-client-ca and waits
#       for the gateway to load it; a runtime image older than db481d73 gives
#       up before the kubelet refreshes the Secret volume, mints a new CA, and
#       never gets an admin session)
#   D4  the reconciler's image is the one pinned in overrides/saw-container.yaml
#   D5  sandboxes Ready / Suspended
#
# Never restart supervisor or sandbox pods while D3 fails: a deleted
# supervisor suspends its sandbox, and only a healthy reconciler resumes it.
set -uo pipefail
user="${1:?usage: $0 <user>}"
ns="saw-$user"
repo="$(cd "$(dirname "$0")/../../../.." && pwd)"
failed=0
pass() { echo "  PASS  $*"; }
fail() { echo "  FAIL  $*"; failed=1; }
note() { echo "  NOTE  $*"; }
echo "=== diagnose $user ==="

ctl="$(oc get ns "$ns" -o jsonpath='{.metadata.labels.saw\.redhat\.com/control-namespace}' 2>/dev/null)"
[ -n "$ctl" ] || ctl="$(oc get externalsecret -A --no-headers 2>/dev/null | awk -v u="$user" '$1 ~ /^saw-ctl-/ {print $1}' | head -1)"

rej=0
for p in $(oc get pods -n "$ns" -o name 2>/dev/null | grep os-supervisor); do
  n="$(oc logs -n "$ns" "$p" --since=30m 2>/dev/null | grep -c 'prohibited characters')"
  rej=$((rej + n))
done
[ "$rej" = 0 ] && pass "D1 no credential rejections in supervisor logs (30m)" \
  || fail "D1 $rej credential rejections ('prohibited characters'): a key has a newline or space. Strip the key file, reload the secrets file the run used, then restart the supervisors (only if D3 passes)"

if [ -n "$ctl" ]; then
  bad="$(oc get secrets -n "$ctl" -o json 2>/dev/null | python3 -c '
import json,sys,base64
out=[]
for s in json.load(sys.stdin)["items"]:
    n=s["metadata"]["name"]
    if not any(w in n for w in ("inference","web-search")): continue
    for k,v in (s.get("data") or {}).items():
        if "key" in k or "token" in k:
            b=base64.b64decode(v)
            if b != b.strip(): out.append(f"{n}/{k}")
print(" ".join(out))')"
  [ -z "$bad" ] && pass "D2 credential Secrets in $ctl have no whitespace" \
    || fail "D2 whitespace in $bad (Vault holds the old value: reload the secrets file with this user's vaultPrefixes)"

  uca="$(oc logs -n "$ctl" deploy/"$user"-reconciler --since=2m 2>/dev/null | grep -c UNKNOWN_CA)"
  run_img="$(oc get deploy "$user"-reconciler -n "$ctl" -o jsonpath='{.spec.template.spec.containers[0].image}' 2>/dev/null)"
  pin="$(grep -E '^\s+image: .*saw-kubernetes-runtime@' "$repo/overrides/saw-container.yaml" | awk '{print $2}' | head -1)"
  if [ -z "$run_img" ]; then note "D4 no reconciler found in $ctl"
  elif [ "$run_img" = "$pin" ]; then pass "D4 reconciler runs the pinned runtime image"
  else fail "D4 reconciler runs ${run_img##*@} but overrides/saw-container.yaml pins ${pin##*@}: re-enroll to pick it up"; fi
else
  note "D2-D4 skipped: control namespace for $user not found"
fi

notready="$(oc get sandboxes.agents.x-k8s.io -n "$ns" -o json 2>/dev/null | python3 -c '
import json, sys
bad = 0
for s in json.load(sys.stdin).get("items", []):
    c = {x["type"]: x for x in s.get("status", {}).get("conditions", [])}
    r = c.get("Ready", {})
    ok = r.get("status") == "True"
    bad += not ok
    print("  %s  D5 sandbox %s: Ready=%s %s" % ("PASS" if ok else "FAIL", s["metadata"]["name"],
                                                 r.get("status"), r.get("reason", "")))
print(bad)')"
sed '$d' <<<"$notready"
notready="$(tail -1 <<<"$notready")"
[ "${notready:-0}" = 0 ] || failed=1

if [ -n "$ctl" ]; then
  if [ "${uca:-0}" = 0 ]; then pass "D3 no UNKNOWN_CA from the reconciler in 2m"
  elif [ "${notready:-0}" = 0 ]; then note "D3 $uca UNKNOWN_CA lines in 2m, sandboxes Ready: sessions waiting for their CA (expected)"
  else fail "D3 $uca UNKNOWN_CA lines in 2m and $notready sandbox(es) not Ready: session-CA race; the reconciler can't start or resume them. Check D4 (the fix needs runtime image >= db481d73), then re-enroll: test-users.py add --generation $user=<N+1>"; fi
fi
exit "$failed"
