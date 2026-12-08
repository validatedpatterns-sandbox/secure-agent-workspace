#!/usr/bin/env bash
# Check that OpenShift Virtualization admits virtiofs ConfigMap/Secret volumes,
# which every SAW VM workspace uses for its installer inputs and provider
# metadata (charts/openshell-saw/templates/virtualmachine.yaml).
#
# OpenShift 4.22 (OpenShift Virtualization 4.22) admits them with no extra
# setting. Earlier releases keep them behind the KubeVirt feature gate
# EnableVirtioFsConfigVolumes, and a VM workspace is then rejected at creation:
#   virtiofs is not allowed: virtiofs feature gate is not enabled for config volumes
#
#   virtiofs-check.sh            check; on a terminal, offer to enable the gate
#   virtiofs-check.sh --enable   enable the gate if needed, without asking
#                                (SAW_VIRTIOFS_ASSUME_YES=1 does the same)
#
# The check is a server-side dry run of a small VM (nothing is created), so it
# reflects the cluster's real admission, whatever the version. Without the
# KubeVirt API (OpenShift Virtualization not installed yet, e.g. before the
# first install) it falls back to the OpenShift version and warns.
#
# Enabling uses OpenShift Virtualization's jsonpatch annotation on the
# HyperConverged resource. Red Hat does not support that annotation: it marks
# the HyperConverged resource as using an unsupported override and can block
# OpenShift Virtualization upgrades until it is removed. Remove it after
# upgrading to 4.22 (this script prints the command).
#
# Exit: 0 admitted (or not applicable), 2 not admitted / unknown.
# Uses only oc, so it runs inside the utility container too.
set -euo pipefail

GATE="EnableVirtioFsConfigVolumes"
CNV_NS="${SAW_CNV_NAMESPACE:-openshift-cnv}"
HCO_NAME="${SAW_HCO_NAME:-kubevirt-hyperconverged}"
PROBE_NS="${SAW_INIT_NAMESPACE:-default}"
ANNOTATION="kubevirt.kubevirt.io/jsonpatch"
ENABLE=0
[ "${1:-}" = "--enable" ] && ENABLE=1

ok() { echo "  ok    $*"; }
warn() { echo "  warn  $*" >&2; }
banner() {
  {
    echo
    echo "################################################################################"
    for line in "$@"; do printf '#  %s\n' "$line"; done
    echo "################################################################################"
    echo
  } >&2
}
interactive() { [ -t 0 ] && [ -t 1 ]; }
ask_yes() {
  [ "${SAW_VIRTIOFS_ASSUME_YES:-0}" = 1 ] && return 0
  interactive || return 1
  local reply
  read -r -p "$1 [y/N] " reply
  [[ "$reply" =~ ^[Yy]([Ee][Ss])?$ ]]
}

probe() {
  # admitted | rejected | unavailable
  oc get crd virtualmachines.kubevirt.io >/dev/null 2>&1 || { echo unavailable; return; }
  local out
  out="$(oc apply --dry-run=server -n "$PROBE_NS" -f - 2>&1 <<'EOF'
apiVersion: kubevirt.io/v1
kind: VirtualMachine
metadata:
  name: saw-virtiofs-probe
spec:
  runStrategy: Halted
  template:
    spec:
      domain:
        devices:
          filesystems:
            - name: probe
              virtiofs: {}
        resources:
          requests:
            memory: 128Mi
      volumes:
        - name: probe
          configMap:
            name: kube-root-ca.crt
EOF
)" && { echo admitted; return; }
  case "$out" in
    *virtiofs*) echo rejected ;;
    *) echo unavailable ;;
  esac
}

enable_gate() {
  if ! oc get hyperconverged "$HCO_NAME" -n "$CNV_NS" >/dev/null 2>&1; then
    warn "HyperConverged ${CNV_NS}/${HCO_NAME} not found; install OpenShift Virtualization first, then: make virtiofs-check"
    return 2
  fi
  local current
  current="$(oc get hyperconverged "$HCO_NAME" -n "$CNV_NS" -o jsonpath="{.metadata.annotations['kubevirt\.kubevirt\.io/jsonpatch']}")"
  if [ -n "$current" ] && [[ "$current" != *"$GATE"* ]]; then
    warn "HyperConverged already has a ${ANNOTATION} annotation; add ${GATE} to it by hand:"
    warn "  oc get hyperconverged ${HCO_NAME} -n ${CNV_NS} -o yaml"
    return 2
  fi
  if [ -z "$current" ]; then
    oc annotate hyperconverged "$HCO_NAME" -n "$CNV_NS" --overwrite \
      "${ANNOTATION}=[{\"op\":\"add\",\"path\":\"/spec/configuration/developerConfiguration/featureGates/-\",\"value\":\"${GATE}\"}]" >/dev/null
  fi
  local i
  for i in $(seq 1 30); do
    [ "$(probe)" = admitted ] && {
      ok "virtiofs config volumes enabled (${GATE}, unsupported override)"
      echo "        Remove it after upgrading to OpenShift 4.22:" >&2
      echo "          oc annotate hyperconverged ${HCO_NAME} -n ${CNV_NS} ${ANNOTATION}-" >&2
      return 0
    }
    sleep 5
  done
  warn "the gate is set but virtiofs is still rejected; check: oc get kubevirt -n ${CNV_NS} -o yaml"
  return 2
}

version="$(oc get clusterversion version -o jsonpath='{.status.desired.version}' 2>/dev/null || true)"
at_least_422() { [ -n "$version" ] && printf '4.22\n%s\n' "${version%%-*}" | sort -V -C; }

state="$(probe)"
case "$state" in
  admitted)
    ok "virtiofs config volumes admitted (VM workspaces)"
    exit 0 ;;
  unavailable)
    if at_least_422; then
      ok "OpenShift ${version}: virtiofs config volumes need no feature gate (VM workspaces)"
      exit 0
    fi
    banner "WARNING: VM WORKSPACES WILL NOT START ON OPENSHIFT ${version:-(unknown version)}" \
      "" \
      "SAW VM workspaces mount their inputs with virtiofs. Before OpenShift 4.22," \
      "OpenShift Virtualization rejects virtiofs ConfigMap/Secret volumes unless the" \
      "KubeVirt feature gate ${GATE} is enabled. OpenShift Virtualization" \
      "is not installed yet, so this cannot be checked now." \
      "" \
      "After the install, run:  make virtiofs-check" \
      "(it offers to enable the gate; Red Hat does not support that override)." \
      "Container and Kata workspaces are not affected."
    exit 2 ;;
esac

banner "WARNING: VM WORKSPACES WILL NOT START ON THIS CLUSTER (OpenShift ${version:-unknown})" \
  "" \
  "OpenShift Virtualization rejects virtiofs ConfigMap/Secret volumes:" \
  "  virtiofs is not allowed: virtiofs feature gate is not enabled for config volumes" \
  "Every SAW VM workspace uses them, so VM workspaces fail at creation." \
  "Container and Kata workspaces are not affected." \
  "" \
  "Fix: upgrade to OpenShift 4.22 (no gate needed), or enable the KubeVirt feature" \
  "gate ${GATE} through the HyperConverged jsonpatch annotation." \
  "Red Hat does NOT support that annotation: it marks OpenShift Virtualization as" \
  "using an unsupported override and can block its upgrades until removed."

if [ "$ENABLE" = 1 ] || ask_yes "Enable ${GATE} now (unsupported override)?"; then
  enable_gate
  exit $?
fi
warn "VM workspaces stay unavailable; to enable later: make virtiofs-check ENABLE=1"
exit 2
