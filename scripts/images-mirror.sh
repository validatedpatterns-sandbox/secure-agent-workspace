#!/usr/bin/env bash
set -euo pipefail

build_ns="${BUILD_NS:-openshell-agents}"
repo="${IMAGE_REPO:-ghcr.io/validatedpatterns-sandbox}"
version="${IMAGE_TAG:-latest}"
images="${MIRROR_IMAGES:-openshell-gateway}"
script_dir="$(cd "$(dirname "$0")" && pwd)"

if [[ "${OPENSHELL_VERSION+x}" == x ]]; then
  echo "Error: OPENSHELL_VERSION no longer selects a mirror tag. Set IMAGE_TAG instead." >&2
  exit 1
fi

oc create namespace "${build_ns}" --dry-run=client -o yaml | oc apply -f -
oc patch configs.imageregistry.operator.openshift.io/cluster \
  --patch '{"spec":{"defaultRoute":true}}' --type=merge >/dev/null

if [[ "$(uname -s)" == Darwin ]]; then
  echo "Using in-cluster image mirror jobs."
  IMAGES="${images}" "${script_dir}/mirror-images-incluster.sh"
  exit
fi

registry=""
for ((i=1; i<=30; i++)); do
  registry="$(oc get routes -n openshift-image-registry -o json |
    jq -r '.items[] | select(.metadata.name == "default-route") | .spec.host')"
  [[ -n "${registry}" ]] && break
  sleep 5
done
if [[ -z "${registry}" ]]; then
  echo "Error: image registry route did not become available." >&2
  exit 1
fi
source "${script_dir}/registry-tls.sh"
saw_registry_tls_init "${registry}"
# A private auth file: the default one lives under $XDG_RUNTIME_DIR (or
# /run/containers), which the pattern's utility container cannot create.
# The source is public, so only the internal registry needs a login.
auth="${REGISTRY_TLS_DIR}/auth.json"
oc registry login --registry="${registry}" --registry-config="${auth}" >/dev/null

log="${REGISTRY_TLS_DIR}/mirror.log"
for image in ${images}; do
  if [[ "${image}" == openshell-gateway-docker ]]; then
    echo "Warning: openshell-gateway-docker is deprecated. Mirror openshell-gateway for SAW VMs." >&2
  fi
  if [[ ! "${image}" =~ ^[a-z0-9][a-z0-9._-]*$ ]]; then
    echo "Error: invalid image name: ${image}." >&2
    exit 1
  fi
  if ! oc image mirror "${repo}/${image}:${version}" \
    "${registry}/${build_ns}/${image}:${version}" \
    "${REGISTRY_TLS_OPTS[@]}" --registry-config="${auth}" --keep-manifest-list=true >"${log}" 2>&1; then
    cat "${log}" >&2
    echo "Error: image mirror failed for ${repo}/${image}:${version}. Check the tag and registry access." >&2
    exit 1
  fi
  if [[ "${version}" != latest ]]; then
    oc tag "${build_ns}/${image}:${version}" "${build_ns}/${image}:latest"
    echo "Mirrored ${image}:${version} as ${image}:${version} and ${image}:latest."
  else
    echo "Mirrored ${image}:${version} as ${image}:${version}."
  fi
done
