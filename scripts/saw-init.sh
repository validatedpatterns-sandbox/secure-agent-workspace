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
#     ValidatingAdmissionPolicy and a pullable runtime image; profiles with gate
#     slots also require a ReadWriteMany StorageClass;
#   - StorageClass saw-shared, a copy of the shared-filesystem class: the fixed
#     name the container charts use, so no class name goes into Git.
#
# Env: SAW_USERS_VALUES_FILE (default overrides/saw-users.yaml),
#      SAW_CONTAINER_DEFAULTS_FILE (default overrides/saw-container.yaml),
#      SAW_INIT_NAMESPACE (namespace for the short-lived image check Pod, default),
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
read -r container_users vm_needed reconciler_image shared_class < <(python3 - \
    "${root}/charts/saw-users/values.yaml" "${root}/charts/saw-container-workspace/values.yaml" \
    "$defaults_file" "${root}/overrides/saw-users.yaml" "$users_file" <<'EOF'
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

chart_file, companion_file, *overrides = sys.argv[1:]
chart = read_values(chart_file)
site = chart.get("openshellWorkspace") or {}
defaults = chart.get("defaults") or {}
users = []
for path in dict.fromkeys(overrides):
    values = read_values(path)
    if "openshellWorkspace" in values:
        site = merge_values(site, values["openshellWorkspace"] or {})
    if "defaults" in values:
        defaults = merge_values(defaults, values["defaults"] or {})
    if "users" in values and values["users"]:
        users = values["users"]

container_users = [u for u in users if ((u.get("values") or {}).get("deployment") or {}).get("mode") in ("container", "kata")]
profile_names = {p for user in container_users for p in user.get("profiles", defaults.get("profiles", []))}
profiles = site.get("profiles") or {}
shared_class = ""
for name in profile_names:
    slots = (profiles.get(name) or {}).get("slots") or {}
    # The companion chart enables a gate unless toString(toolGate) is "false".
    if any(slot.get("toolGate") is not False and slot.get("toolGate") != "false" for slot in slots.values()):
        shared_class = (site.get("storage") or {}).get("sharedClass") or "saw-shared"
        break
print(",".join(u["name"] for u in container_users) or "-", "yes" if not users or len(container_users) != len(users) else "no",
      site.get("reconcilerImage") or read_values(companion_file).get("bootstrapImage") or "-", shared_class)
EOF
)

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
# container alike).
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

# Keycloak only exists after the install, so Git-listed owners have no account
# on a fresh install. Their relays fail until make keycloak-add-users runs.
unresolved="" mismatched=""
for user in ${container_users//,/ }; do
  state="$(oc get configmap saw-owner-subject -n "saw-${user}" \
    -o jsonpath='{.metadata.annotations.saw\.redhat\.com/owner-resolution}' 2>/dev/null || true)"
  case "$state" in
    resolved) ;;
    subject-mismatch) mismatched="${mismatched:+${mismatched}, }${user}" ;;
    *) unresolved="${unresolved:+${unresolved}, }${user}" ;;
  esac
done
[ -n "$unresolved" ] && warn "no Keycloak account yet for ${unresolved}: after install, run make keycloak-add-users, then sync their workspaces"
[ -n "$mismatched" ] && warn "owner subject mismatch for ${mismatched}: the account does not match ownerSubject or the workspace's bound owner"
[ -z "$unresolved$mismatched" ] && ok "Keycloak accounts exist for the workspace owners"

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

if [ -n "$shared_class" ]; then
  "${script_dir}/shared-storage.sh" --require-class "$shared_class" || failed=1
else
  "${script_dir}/shared-storage.sh" --classes-only || true
fi

# Pattern install creates the controller on a fresh cluster.
oc api-resources --api-group=agents.x-k8s.io -o name 2>/dev/null | grep -q '^sandboxes' \
  && ok "Agent Sandbox API" || warn "Agent Sandbox API unavailable; wait for the pattern's Agent Sandbox controller before creating workspaces"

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
    *) fail "could not verify the ${role} image from inside the cluster (${result:-no result})" ;;
  esac
}
check_image 'mounted-certificate reconciler' "$reconciler_image" openshellWorkspace.reconcilerImage

echo
if [ "$failed" != 0 ]; then
  echo "SAW init: fix the items above, then run make saw-init again." >&2
  exit 1
fi
echo "SAW init: ready. After install, see 'Add a user' in the README."
