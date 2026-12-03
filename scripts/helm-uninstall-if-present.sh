#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$0")/lib/saw-cluster.sh"

release="${1:?release name is required}"
namespace="${2:?namespace is required}"
metadata="$(namespace_metadata "${namespace}")"
if [[ "${metadata}" == null ]]; then
  echo "Namespace ${namespace} is already absent."
  exit 0
fi
present="$(release_present "${release}" "${namespace}")"
if [[ "${present}" == true ]]; then
  helm uninstall "${release}" -n "${namespace}"
else
  echo "Helm release ${release} is already absent from ${namespace}."
fi
