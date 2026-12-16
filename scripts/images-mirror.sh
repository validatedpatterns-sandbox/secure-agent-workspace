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

in_cluster() {
  IMAGES="$1" BUILD_NS="${build_ns}" IMAGE_REPO="${repo}" IMAGE_TAG="${version}" \
    "${script_dir}/mirror-images-incluster.sh"
}

# macOS (podman-machine connections drop mid-upload) or SAW_MIRROR_IN_CLUSTER=1:
# skopeo Jobs in the cluster pull from the source registry themselves.
if [[ "$(uname -s)" == Darwin || "${SAW_MIRROR_IN_CLUSTER:-0}" == 1 ]]; then
  echo "Using in-cluster image mirror jobs."
  in_cluster "${images}"
  exit
fi

# Certificate-based kubeconfigs (including VP CI's) can create Jobs through the
# API, but cannot supply the bearer token that `oc registry login` needs. Let the
# Job authenticate to the registry with its own mounted ServiceAccount token.
# Never print the current session's token.
if ! oc whoami --show-token >/dev/null 2>&1; then
  echo "No bearer token in the current session; using in-cluster image mirror jobs."
  in_cluster "${images}"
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
  if [[ ! "${image}" =~ ^[a-z0-9][a-z0-9._-]*$ ]]; then
    echo "Error: invalid image name: ${image}." >&2
    exit 1
  fi
  if ! oc image mirror "${repo}/${image}:${version}" \
    "${registry}/${build_ns}/${image}:${version}" \
    "${REGISTRY_TLS_OPTS[@]}" --registry-config="${auth}" --keep-manifest-list=true >"${log}" 2>&1; then
    cat "${log}" >&2
    # This machine can't reach the source registry over TLS (an intercepting
    # proxy whose CA the pattern's utility container doesn't trust, a missing
    # root CA, a dropped connection). The cluster may well reach it, so let
    # its skopeo Job copy the image instead. A missing tag or a rejected
    # login still fails here: the Job would fail the same way.
    if grep -q -i -E 'x509:|tls:|certificate|connection reset|broken pipe|unexpected EOF|i/o timeout' "${log}"; then
      echo "Copying from this machine failed (above); mirroring ${image} with an in-cluster job instead." >&2
      in_cluster "${image}"
      continue
    fi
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
