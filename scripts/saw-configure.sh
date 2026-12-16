#!/usr/bin/env bash
set -euo pipefail

name="${OPENSHELL_SAW_NAME:?OPENSHELL_SAW_NAME is required}"
namespace="${SAW_NS:-saw-${name}}"
keycloak_ns="${KEYCLOAK_NS:-saw-keycloak}"
realm="${KEYCLOAK_REALM:-openshell}"
client_id="${OIDC_CLIENT_ID:-openshell-cli}"
script_dir="$(cd "$(dirname "$0")" && pwd)"

command -v openshell >/dev/null || { echo "Error: openshell CLI is required." >&2; exit 1; }
if oc get virtualmachine "${name}" -n "${namespace}" >/dev/null 2>&1; then
  vm=true
  gateway="${name}-gateway"
else
  vm=false
  gateway="${namespace}-gateway"
fi
host="$(oc get route "${gateway}" -n "${namespace}" -o jsonpath='{.spec.host}' 2>/dev/null || true)"
if [[ -z "${host}" ]]; then
  echo "Error: no gateway Route ${gateway} in ${namespace}." >&2
  if [[ "${vm}" = false ]]; then
    echo "  Enable the workspace gateway Route with openshellWorkspace.gatewayRoute: true." >&2
  fi
  exit 1
fi

issuer="${OIDC_ISSUER:-}"
if [[ -z "${issuer}" ]]; then
  keycloak_host="$("${script_dir}/keycloak-host.sh" "${keycloak_ns}")"
  issuer="https://${keycloak_host}/realms/${realm}"
fi

config_dir="${HOME}/.config/openshell/gateways/${name}"
if [[ "${vm}" = true ]]; then
  NS="${namespace}" VM_NAME="${name}" \
    OUT_FILE="${config_dir}/mtls/ca.crt" "${script_dir}/extract-gateway-ca.sh"
else
  ca_file="$(mktemp)"
  trap 'rm -f -- "${ca_file}"' EXIT
  if ! oc get secret "${gateway}-public-ca" -n "${namespace}" -o jsonpath='{.data.ca\.crt}' 2>/dev/null \
      | base64 --decode > "${ca_file}" 2>/dev/null || [[ ! -s "${ca_file}" ]]; then
    echo "Error: no usable ca.crt in Secret ${gateway}-public-ca in ${namespace}." >&2
    exit 1
  fi
fi

if removal="$(openshell gateway remove "${name}" 2>&1)"; then
  :
elif [[ "${removal}" != *"not found"* && "${removal}" != *"does not exist"* &&
        "${removal}" != *"No gateway metadata found"* ]]; then
  echo "Error: could not replace the existing gateway configuration: ${removal}" >&2
  exit 1
fi
unset removal
if [[ "${vm}" = false ]]; then
  mkdir -p "${config_dir}/mtls"
  mv -- "${ca_file}" "${config_dir}/mtls/ca.crt"
fi
gateway_args=("https://${host}" --name "${name}")
if [[ "${issuer}" != none ]]; then
  gateway_args+=(--oidc-issuer "${issuer}" --oidc-client-id "${client_id}")
fi
openshell gateway add "${gateway_args[@]}"
openshell gateway select "${name}"
echo "Gateway ${name} is configured at https://${host}."
