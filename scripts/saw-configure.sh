#!/usr/bin/env bash
set -euo pipefail

name="${OPENSHELL_SAW_NAME:?OPENSHELL_SAW_NAME is required}"
namespace="${SAW_NS:-saw-${name}}"
keycloak_ns="${KEYCLOAK_NS:-saw-keycloak}"
realm="${KEYCLOAK_REALM:-openshell}"
client_id="${OIDC_CLIENT_ID:-openshell-cli}"
script_dir="$(cd "$(dirname "$0")" && pwd)"

command -v openshell >/dev/null || { echo "Error: openshell CLI is required." >&2; exit 1; }
host="$(oc get route "${name}-gateway" -n "${namespace}" -o jsonpath='{.spec.host}' 2>/dev/null || true)"
if [[ -z "${host}" ]]; then
  echo "Error: no gateway Route ${name}-gateway in ${namespace}. For a container or Kata" >&2
  echo "  workspace, turn it on for the site (stack.gateway.values.route.enabled: true)." >&2
  exit 1
fi

issuer="${OIDC_ISSUER:-}"
if [[ -z "${issuer}" ]]; then
  keycloak_host="$("${script_dir}/keycloak-host.sh" "${keycloak_ns}")"
  issuer="https://${keycloak_host}/realms/${realm}"
fi

config_dir="${HOME}/.config/openshell/gateways/${name}"
if oc get virtualmachine "${name}" -n "${namespace}" >/dev/null 2>&1; then
  NS="${namespace}" VM_NAME="${name}" \
    OUT_FILE="${config_dir}/mtls/ca.crt" "${script_dir}/extract-gateway-ca.sh"
else
  # Container or Kata workspace: the gateway CA is published next to its
  # reconciler (saw-ctl-<registration>). Its Route exists only where the site
  # turned it on (stack.gateway.values.route.enabled).
  ca_ns="$(oc get configmap -A --field-selector "metadata.name=${name}-gateway-ca" \
    -o jsonpath='{.items[0].metadata.namespace}')"
  [[ -n "${ca_ns}" ]] || { echo "Error: no ${name}-gateway-ca ConfigMap; is the workspace enrolled?" >&2; exit 1; }
  mkdir -p "${config_dir}/mtls"
  oc get configmap "${name}-gateway-ca" -n "${ca_ns}" -o jsonpath='{.data.ca\.crt}' > "${config_dir}/mtls/ca.crt.tmp"
  [[ -s "${config_dir}/mtls/ca.crt.tmp" ]] || { echo "Error: the gateway CA is empty." >&2; exit 1; }
  mv "${config_dir}/mtls/ca.crt.tmp" "${config_dir}/mtls/ca.crt"
fi

if removal="$(openshell gateway remove "${name}" 2>&1)"; then
  :
elif [[ "${removal}" != *"not found"* && "${removal}" != *"does not exist"* &&
        "${removal}" != *"No gateway metadata found"* ]]; then
  echo "Error: could not replace the existing gateway configuration: ${removal}" >&2
  exit 1
fi
unset removal
gateway_args=("https://${host}" --name "${name}")
if [[ "${issuer}" != none ]]; then
  gateway_args+=(--oidc-issuer "${issuer}" --oidc-client-id "${client_id}")
fi
openshell gateway add "${gateway_args[@]}"
openshell gateway select "${name}"
echo "Gateway ${name} is configured at https://${host}."
