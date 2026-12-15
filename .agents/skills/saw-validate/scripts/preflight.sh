#!/usr/bin/env bash
# Read-only checks before a validation run. Changes nothing.
# Run with KUBECONFIG exported to the test cluster's kubeconfig.
#
#   preflight.sh [--users valpod,valkata]   (container/Kata test users, for
#                                            the per-user vault prefix check)
#
# Prints sections for a person and KEY=value lines for the agent, from
# check-secrets.py and check-kata.sh, plus:
#   TOOLS_MISSING=...     CLUSTER=<api server>  OC_USER=...
#   GIT_BRANCH=...        GIT_PUSHED=yes|no|no-upstream   GIT_DIRTY=yes|no
#   PATTERN_INSTALLED=yes|no   PATTERN_TARGET_REVISION/REPO   APF_BUNDLE=ok|stale|missing   APF_SEED=ok|missing
set -uo pipefail

here="$(cd "$(dirname "$0")" && pwd)"
repo="$(cd "$here/../../../.." && pwd)"
cd "$repo"
users=""
[ "${1:-}" = --users ] && users="${2:-}"

echo "## tools"
missing=()
for t in oc git make python3 podman helm; do command -v "$t" >/dev/null || missing+=("$t"); done
python3 -c 'import yaml' 2>/dev/null || missing+=("python3-pyyaml")
optional=()
for t in virtctl openshell uv; do command -v "$t" >/dev/null || optional+=("$t"); done
echo "TOOLS_MISSING=${missing[*]:-}"
echo "TOOLS_OPTIONAL_MISSING=${optional[*]:-}   # virtctl/openshell: VM checks; uv: make test"

echo "## cluster"
kc="${KUBECONFIG:-$HOME/.kube/config}"
echo "KUBECONFIG_FILE=$kc"
[ -s "${kc%%:*}" ] && echo "KUBECONFIG_EXISTS=yes" || echo "KUBECONFIG_EXISTS=no"
# pattern.sh mounts only $HOME into its container
case "$kc" in "$HOME"/*) echo "KUBECONFIG_IN_HOME=yes" ;; *) echo "KUBECONFIG_IN_HOME=no" ;; esac
if oc whoami >/dev/null 2>&1; then
  echo "CLUSTER=$(oc whoami --show-server)"
  echo "OC_CONTEXT=$(oc config current-context 2>/dev/null)"
  echo "OC_USER=$(oc whoami)"
  if oc get applications.argoproj.io -n vp-gitops saw-users >/dev/null 2>&1; then
    echo "PATTERN_INSTALLED=yes"
    oc get patterns.gitops.hybrid-cloud-patterns.io -A -o json 2>/dev/null | python3 -c '
import json,sys
items=json.load(sys.stdin).get("items",[])
g=(items[0].get("spec",{}).get("gitSpec",{}) if items else {})
print("PATTERN_TARGET_REVISION="+(g.get("targetRevision") or "unknown"))
print("PATTERN_TARGET_REPO="+(g.get("targetRepo") or "unknown"))
p={x.get("name"):str(x.get("value")) for x in ((items[0].get("spec",{}).get("extraParameters") or []) if items else [])}
# set by `make kata-enable` on the cluster, not in Git: a pattern install drops it
print("PATTERN_KATA_PARAM="+p.get("global.kata.enabled","unset"))' || echo "PATTERN_TARGET_REVISION=unknown"
    echo "PATTERN_ENGINE_APF_APP=$(oc get applications.argoproj.io -n vp-gitops governance-apf >/dev/null 2>&1 && echo present || echo absent)"
  else
    echo "PATTERN_INSTALLED=no"
    echo "PATTERN_TARGET_REVISION=none"
  fi
else
  echo "CLUSTER=not-logged-in"
fi

echo "## git (Argo CD deploys from the pushed branch)"
branch="$(git branch --show-current)"
echo "GIT_BRANCH=$branch"
[ -n "$(git status --porcelain --untracked-files=no)" ] && echo "GIT_DIRTY=yes" || echo "GIT_DIRTY=no"
if git rev-parse --abbrev-ref '@{u}' >/dev/null 2>&1; then
  git fetch -q 2>/dev/null || true
  ahead="$(git rev-list --count '@{u}..HEAD' 2>/dev/null || echo ?)"
  echo "GIT_UPSTREAM=$(git rev-parse --abbrev-ref '@{u}')"
  [ "$ahead" = 0 ] && echo "GIT_PUSHED=yes" || echo "GIT_PUSHED=no   # $ahead local commit(s) not on the upstream"
else
  echo "GIT_PUSHED=no-upstream"
fi

echo "## secrets (values are never printed)"
python3 "$here/check-secrets.py" --users "$users"

echo "## kata"
python3 "$here/kata-enable.py" status
if oc whoami >/dev/null 2>&1; then "$here/check-kata.sh"; else echo "KATA=unknown"; fi

echo "## container auto-approve (overrides/saw-container.yaml)"
python3 - <<'PY'
import yaml
try:
    d = yaml.safe_load(open("overrides/saw-container.yaml")) or {}
    e = (d.get("containerDefaults") or {}).get("automaticEnrollment") or {}
    on = e.get("enabled") is True and e.get("autoApprove") is True
    print("CONTAINER_AUTOAPPROVE=" + ("on" if on else "off   # workspaces wait for an operator review"))
except FileNotFoundError:
    print("CONTAINER_AUTOAPPROVE=unknown   # overrides/saw-container.yaml not found")
PY

echo "## apf"
[ -s "${APF_SEED:-$HOME/.apf-keys/apf.seed}" ] && echo "APF_SEED=ok" || echo "APF_SEED=missing   # make apf-keys"
if [ -z "$(ls -A charts/governance-interceptor/files/apf 2>/dev/null)" ]; then
  echo "APF_BUNDLE=missing   # make apf-bundle"
elif python3 scripts/apf-bundle.py verify >/dev/null 2>&1; then
  echo "APF_BUNDLE=ok"
else
  echo "APF_BUNDLE=stale   # make apf-bundle-check for details, then make apf-bundle"
fi
