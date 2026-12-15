#!/usr/bin/env bash
# Prepare a cluster for SAW before `./pattern.sh make install` or `make saw-create`.
# Safe to run again. After the default StorageClass check (a make prerequisite):
#   - SSH keys and ~/values-secret.yaml (generate-keys.sh; never replaces a key);
#   - whether workspaces will trust the OIDC issuer (check-oidc-ca.sh);
#   - the gateway VM image in the internal registry (images-mirror.sh), when a
#     user is a VM user or no users are listed yet (the portal may create VMs);
#   - for VM workspaces, virtiofs config volumes (virtiofs-check.sh): before
#     OpenShift 4.22 a KubeVirt feature gate; a loud warning and an offer to
#     enable it (unsupported override), never a failure;
#   - the AdminNetworkPolicy API (workspace network isolation, all modes);
#   - for container or Kata users: OVN-Kubernetes,
#     ValidatingAdmissionPolicy and a pullable runtime image; auditReceipts and
#     approved upstream profiles with gate slots also require a ReadWriteMany
#     StorageClass;
#   - StorageClass saw-shared, a copy of the shared-filesystem class: the fixed
#     name the container charts use, so no class name goes into Git.
#
# Env: SAW_USERS_VALUES_FILE (default overrides/saw-users.yaml),
#      SAW_CONTAINER_DEFAULTS_FILE (default overrides/saw-container.yaml),
#      SAW_INIT_NAMESPACE (namespace for the short-lived image check Pod, default),
#      DEPLOYMENT_MODE=container|kata with OPENSHELL_SAW_NAME (quickstart),
#      SAW_INIT_SKIP_MIRROR=1, SAW_INIT_SKIP_IMAGE_CHECK=1,
#      SAW_STORAGE_ASSUME_YES=1 (unattended).
set -euo pipefail

script_dir="$(cd "$(dirname "$0")" && pwd)"
root="$(cd "${script_dir}/.." && pwd)"
users_file="${SAW_USERS_VALUES_FILE:-${root}/overrides/saw-users.yaml}"
defaults_file="${SAW_CONTAINER_DEFAULTS_FILE:-${root}/overrides/saw-container.yaml}"
failed=0

ok() { echo "  ok    $*"; }
warn() { echo "  warn  $*" >&2; }
fail() { echo "  FAIL  $*" >&2; failed=1; }

# Validate opt-in and hardware before key generation, image mirroring, or any
# setup mutation. This helper only reads public configuration and cluster APIs.
if [ -f "${script_dir}/confidential-preflight.py" ]; then
  python3 "${script_dir}/confidential-preflight.py" || exit 1
elif [ "${INSTALL_WITH_TRUSTEE:-false}" = true ]; then
  echo 'Confidential preflight helper is missing' >&2
  exit 1
fi

# Users and the runtime image from the same files the pattern reads.
# SAW_USERS_VALUES_FILE may name either file, so read users and defaults from
# all of them.
read -r container_users vm_needed image receipts upstream_image upstream_users legacy_container upstream_shared_class < <(python3 - "${root}/charts/saw-users/values.yaml" "$users_file" "${root}/overrides/saw-users.yaml" "$defaults_file" <<'EOF'
import sys, yaml

def read_values(path):
    try:
        with open(path) as source:
            return yaml.safe_load(source) or {}
    except FileNotFoundError:
        return {}

def merge_values(base, override):
    result = dict(base)
    for key, value in override.items():
        previous = result.get(key)
        result[key] = merge_values(previous, value) if isinstance(previous, dict) and isinstance(value, dict) else value
    return result

names, image, users, vm, receipts = [], "", 0, False, False
docs = {path: read_values(path) for path in dict.fromkeys(sys.argv[2:])}
for doc in docs.values():
    for u in doc.get("users") or []:
        users += 1
        mode = ((u.get("values") or {}).get("deployment") or {}).get("mode")
        if mode in ("container", "kata"):
            if u.get("name") not in names:
                names.append(u.get("name", "?"))
        else:
            vm = True
    image = image or ((doc.get("containerDefaults") or {}).get("automaticEnrollment") or {}).get("image", "")
    sites = [doc.get("containerDefaults") or {}] + list((doc.get("containerSites") or {}).values())
    receipts = receipts or any(isinstance(s, dict) and s.get("auditReceipts") is True for s in sites)

# The pattern overlays the user values on the Container/Kata site defaults.
upstream = read_values(sys.argv[1]).get("upstreamWorkspaces") or {}
for path in dict.fromkeys(reversed(sys.argv[2:])):
    doc = docs[path]
    if "upstreamWorkspaces" in doc:
        override = doc["upstreamWorkspaces"]
        upstream = merge_values(upstream, override) if override is not None else {}
site = upstream.get("site") or {}
owners = (upstream.get("owners") or {}) if upstream.get("enabled") else {}
legacy = [name for name in names if name not in owners]
selected = {name: approval for name, approval in owners.items()
            if approval and approval.get("mode") in ("container", "kata")
            and approval.get("intake") in ("git", "portal")}
profiles = site.get("profiles") or {}
shared_class = ""
for approval in selected.values():
    profile = profiles.get(approval.get("profile")) or {}
    slots = profile.get("slots") or {}
    # The companion chart enables a gate unless toString(toolGate) is "false".
    if any(slot.get("toolGate") is not False and slot.get("toolGate") != "false" for slot in slots.values()):
        shared_class = (site.get("storage") or {}).get("sharedClass") or "saw-shared"
        break
print(",".join(dict.fromkeys(names + list(selected))) or "-", "yes" if vm or not users else "no",
      image or "-", "yes" if receipts else "no",
      site.get("reconcilerImage") or upstream.get("defaultReconcilerImage") or "-",
      ",".join(selected) or "-", "yes" if legacy else "no", shared_class)
EOF
)

# Quickstart (make saw-create) names its one user with DEPLOYMENT_MODE.
case "${DEPLOYMENT_MODE:-}" in
  container|kata)
    if [ "$container_users" = "-" ]; then
      container_users="${OPENSHELL_SAW_NAME:-${DEPLOYMENT_MODE}}"
      legacy_container=yes
      vm_needed=no
    fi ;;
esac

cd "$root"
"${script_dir}/generate-keys.sh" >/dev/null && ok "SSH keys and ~/values-secret.yaml" \
  || fail "could not create the SSH keys (scripts/generate-keys.sh)"

rc=0; oidc="$("${script_dir}/check-oidc-ca.sh" 2>&1)" || rc=$?
case "$rc" in
  0|3) ok "OIDC issuer certificate" ;;
  2) fail "workspaces will not trust the OIDC issuer; add oidc.caBundle:"; echo "$oidc" >&2 ;;
  *) warn "could not check the OIDC issuer certificate (make check-oidc-ca for details)" ;;
esac

if [ "$vm_needed" = no ]; then
  ok "gateway VM image not needed (container/Kata users only)"
elif [ "${SAW_INIT_SKIP_MIRROR:-0}" = 1 ]; then
  warn "gateway VM image mirror skipped (make images-mirror before VM workspaces)"
elif echo "  ...   mirroring the gateway VM image (a few minutes the first time)" && "${script_dir}/images-mirror.sh" >/dev/null; then
  ok "gateway VM image in the internal registry"
else
  fail "could not mirror the gateway VM image (make images-mirror for details)"
fi

# VM workspaces mount their inputs with virtiofs; before OpenShift 4.22 that
# needs a KubeVirt feature gate (scripts/virtiofs-check.sh warns loudly and
# offers to enable it). Never fatal: container and Kata workspaces work anyway.
if [ "$vm_needed" != no ]; then
  "${script_dir}/virtiofs-check.sh" || true
fi

# Every workspace keeps off other pods with an AdminNetworkPolicy (VM and
# container alike), and the workspace projector reaches the API through one.
oc get crd adminnetworkpolicies.policy.networking.k8s.io >/dev/null 2>&1 \
  && ok "AdminNetworkPolicy API" || fail "AdminNetworkPolicy API is missing (OVN-Kubernetes on OpenShift 4.14+)"

if [ "$container_users" = "-" ]; then
  # Ready for container workspaces requested later (the portal), where the
  # cluster can already back them; silent otherwise.
  "${script_dir}/shared-storage.sh" --classes-only || true
  echo
  [ "$failed" = 0 ] || { echo "SAW init: fix the items above, then run make saw-init again." >&2; exit 1; }
  echo "SAW init: ready."
  exit 0
fi
echo "SAW init: container workspaces for ${container_users//,/, }"

network="$(oc get network.config.openshift.io cluster -o jsonpath='{.status.networkType}' 2>/dev/null || true)"
[ "$network" = OVNKubernetes ] && ok "network: OVN-Kubernetes" \
  || fail "network type is '${network:-unknown}'; container mode needs OVN-Kubernetes"

version="$(oc get clusterversion version -o jsonpath='{.status.desired.version}' 2>/dev/null || true)"
if [ -n "$version" ] && printf '4.22\n%s\n' "${version%%-*}" | sort -V -C; then
  ok "OpenShift ${version}"
else
  warn "OpenShift ${version:-unknown}; container mode is qualified on 4.22 and later"
fi

oc api-resources --api-group=admissionregistration.k8s.io -o name 2>/dev/null \
  | grep -q '^validatingadmissionpolicies' \
  && ok "ValidatingAdmissionPolicy API" || fail "ValidatingAdmissionPolicy API is missing"

# Gates use the class from the upstream site. Legacy audit receipts still
# require saw-shared even when an upstream site names a different class.
if [ -n "$upstream_shared_class" ]; then
  "${script_dir}/shared-storage.sh" --require-class "$upstream_shared_class" || failed=1
fi
if [ "$receipts" = yes ] && [ "$upstream_shared_class" != saw-shared ]; then
  "${script_dir}/shared-storage.sh" || failed=1
elif [ -z "$upstream_shared_class" ]; then
  "${script_dir}/shared-storage.sh" --classes-only || true
fi

if [ "$upstream_users" != - ]; then
  echo "SAW init: upstream gateway pilot for ${upstream_users//,/, }"
  oc get crd certificates.cert-manager.io issuers.cert-manager.io >/dev/null 2>&1 \
    && ok "cert-manager Certificate and Issuer APIs" \
    || fail "upstream workspaces require the ready platform cert-manager installation"
  oc api-resources --api-group=agents.x-k8s.io -o name 2>/dev/null | grep -q '^sandboxes' \
    && ok "Agent Sandbox API" || fail "upstream workspaces require the ready Agent Sandbox controller and API"
fi

check_image() {
  local role="$1" image="$2" value_path="$3" probe result
  if [[ ! "$image" =~ ^[^[:space:]@]+@sha256:[a-f0-9]{64}$ ]]; then
    fail "${value_path} must name an immutable ${role} image in ${defaults_file#${root}/}"
    return
  fi
  if [ "${SAW_INIT_SKIP_IMAGE_CHECK:-0}" = 1 ]; then
    warn "${role} registry check skipped"
    return
  fi
  # Anonymous registry v2 handshake from a short-lived Pod: what the nodes see
  # without a pull secret for that registry.
  probe='img=$1; host=${img%%/*}; rest=${img#*/}; repo=${rest%@*}; ref=${rest#*@}
url="https://$host/v2/$repo/manifests/$ref"
A="Accept: application/vnd.oci.image.index.v1+json, application/vnd.docker.distribution.manifest.list.v2+json, application/vnd.oci.image.manifest.v1+json, application/vnd.docker.distribution.manifest.v2+json"
code=$(curl -s -o /dev/null -w "%{http_code}" -H "$A" "$url")
if [ "$code" = 401 ]; then
  h=$(curl -sI -H "$A" "$url" | tr -d "\r" | grep -i "^www-authenticate:")
  realm=$(echo "$h" | sed -n "s/.*realm=\"\([^\"]*\)\".*/\1/p")
  service=$(echo "$h" | sed -n "s/.*service=\"\([^\"]*\)\".*/\1/p")
  scope=$(echo "$h" | sed -n "s/.*scope=\"\([^\"]*\)\".*/\1/p")
  tok=$(curl -s "$realm?service=$service&scope=$scope" | sed -n "s/.*\"token\":\"\([^\"]*\)\".*/\1/p")
  code=$(curl -s -o /dev/null -w "%{http_code}" -H "$A" -H "Authorization: Bearer $tok" "$url")
fi
echo "image-check:$code"'
  result="$(oc run "saw-init-image-check-$$" -n "${SAW_INIT_NAMESPACE:-default}" --rm -i --restart=Never \
      --image=registry.access.redhat.com/ubi9/ubi-minimal --command -- sh -c "$probe" sh "$image" 2>/dev/null \
    | sed -n 's/^image-check://p' | tail -n1)"
  case "$result" in
    200) ok "${role} image pullable from the cluster" ;;
    401|403) fail "${role} image is not anonymously pullable (HTTP ${result}): make the package public or add a pull secret: ${image}" ;;
    404) fail "${role} image not found: ${image}" ;;
    *) if [ "$role" = 'legacy runtime' ]; then
         warn "could not check the runtime image from inside the cluster (${result:-no result}); set SAW_INIT_SKIP_IMAGE_CHECK=1 to skip"
       else
         fail "could not verify the ${role} image from inside the cluster (${result:-no result})"
       fi ;;
  esac
}
if [ "$legacy_container" = yes ] && [ "${SAW_INIT_SKIP_IMAGE_CHECK:-0}" != 1 ]; then
  check_image 'legacy runtime' "$image" containerDefaults.automaticEnrollment.image
elif [ "$legacy_container" = yes ]; then
  warn 'legacy runtime image check skipped'
fi
if [ "$upstream_users" != - ]; then
  check_image 'mounted-certificate reconciler' "$upstream_image" upstreamWorkspaces.site.reconcilerImage
fi

echo
if [ "$failed" != 0 ]; then
  echo "SAW init: fix the items above, then run make saw-init again." >&2
  exit 1
fi
echo "SAW init: ready. After install, see 'Add a user' in the README."
