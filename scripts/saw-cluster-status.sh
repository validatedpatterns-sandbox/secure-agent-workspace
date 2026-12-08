#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$0")/lib/saw-cluster.sh"

namespace="${NS:-openshell-agents}"
echo '=== SAW namespaces ==='
oc get ns -l openshell.pattern/saw=true
echo '=== Helm releases ==='
helm list -A
echo '=== Gateway VMs ==='
oc get vm,vmi -A -l openshell.pattern/role=gateway
echo '=== Prepare Jobs ==='
oc get jobs -A -l app.kubernetes.io/part-of=openshell-cnv-fedora
echo "=== Images and builds (${namespace}) ==="
metadata="$(namespace_metadata "${namespace}")"
if [[ "${metadata}" != null ]]; then
  oc get is,builds -n "${namespace}"
fi
