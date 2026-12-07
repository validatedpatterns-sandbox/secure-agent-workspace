#!/usr/bin/env bash
set -euo pipefail

if [[ $# != 1 || ( $1 != pre-delete && $1 != delete ) ]]; then
  echo "Usage: ${0##*/} pre-delete|delete" >&2
  exit 2
fi

source "$(dirname "$0")/lib/saw-cluster.sh"

name="${OPENSHELL_SAW_NAME:?OPENSHELL_SAW_NAME is required}"
namespace="${SAW_NS:-saw-${name}}"

if [[ $1 == pre-delete ]]; then
  metadata="$(namespace_metadata "${namespace}")"
  if [[ "${metadata}" == null ]]; then
    echo "Namespace ${namespace} is already absent."
    exit 0
  fi
  echo "Scheduling VM and disk deletion in ${namespace}."
  resources="$(oc api-resources -o name)"
  if grep -q '^virtualmachines.kubevirt.io$' <<<"${resources}"; then
    oc delete vm "${name}" -n "${namespace}" --wait=false --ignore-not-found=true
  fi
  if grep -q '^datavolumes.cdi.kubevirt.io$' <<<"${resources}"; then
    oc delete dv "${name}-root" -n "${namespace}" --wait=false --ignore-not-found=true
  fi
  exit 0
fi

script_dir="$(cd "$(dirname "$0")" && pwd)"

"${script_dir}/helm-uninstall-if-present.sh" "${name}" "${namespace}"
metadata="$(namespace_metadata "${namespace}")"
[[ "${metadata}" != null ]] || exit 0
owned="$(jq -r '.labels["openshell.pattern/saw"] // "false"' <<<"${metadata}")"
if [[ "${owned}" == true ]]; then
  oc delete namespace "${namespace}" --wait=false
else
  echo "Keeping ${namespace}: it does not have the SAW ownership label."
fi
