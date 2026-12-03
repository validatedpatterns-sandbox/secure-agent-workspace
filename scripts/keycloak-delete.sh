#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$0")/lib/saw-cluster.sh"

namespace="${KEYCLOAK_NS:-saw-keycloak}"
metadata="$(namespace_metadata "${namespace}")"
if [[ "${metadata}" == null ]]; then
  echo "Namespace ${namespace} is already absent."
  exit 0
fi

present="$(release_present openshell-keycloak "${namespace}")"
if [[ "${present}" == true ]]; then
  values="$(helm get values openshell-keycloak -n "${namespace}" -a -o json)"
  existing="$(jq -r '.keycloak.existing // empty' <<<"${values}")"
  helm uninstall openshell-keycloak -n "${namespace}"
  if [[ -z "${existing}" ]]; then
    oc delete pvc keycloak-db -n "${namespace}" --ignore-not-found=true
    oc delete secret keycloak-db-secret -n "${namespace}" --ignore-not-found=true
  fi
else
  echo "Helm release openshell-keycloak is already absent from ${namespace}."
fi
