#!/usr/bin/env bash
# Restart the SAW VMs whose spec changed while they were running.
#
# KubeVirt does not restart a running VM when its template changes (a new
# gateway.toml after switching global.governance.engine, a BOM change without
# vm.liveInputs): the guest keeps its old config until the next boot. KubeVirt
# sets RestartRequired for some changes but not for the chart's
# openshell.pattern/*-checksum annotations, so a VM is also pending when its
# template's checksums differ from the running instance's. This lists those
# VMs and, with CONFIRM=yes, restarts them. Users' running sandboxes stop with
# the VM.
set -euo pipefail
source "$(dirname "$0")/lib/saw-cluster.sh"
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"

vms="$(saw_gateway_vms)"
vmis="$(oc get vmi -A -l openshell.pattern/role=gateway -o json)"
# The VMI list goes in through a file, not argv: with tens of VMs it exceeds
# the per-argument limit (Argument list too long).
pending="$(jq -r --slurpfile vmis <(printf '%s' "${vmis}") '
  def checksums: (.metadata.annotations // {})
    | with_entries(select(.key | startswith("openshell.pattern/") and endswith("-checksum")));
  ($vmis[0].items | map({key: "\(.metadata.namespace)/\(.metadata.name)", value: checksums})
    | from_entries) as $running
  | .items[]
  | $running["\(.metadata.namespace)/\(.metadata.name)"] as $booted
  | ((.spec.template // {}) | checksums) as $wanted
  | select(any(.status.conditions[]?; .type == "RestartRequired" and .status == "True")
      or ($booted != null and $wanted != {} and $wanted != $booted))
  | [.metadata.namespace, .metadata.name] | @tsv' <<<"${vms}")"

if [[ -z "${pending}" ]]; then
  echo "No SAW VM is waiting for a restart."
  exit 0
fi

echo "SAW VMs waiting for a restart:"
while IFS=$'\t' read -r ns name; do
  printf '  %-20s %s\n' "${name}" "${ns}"
done <<<"${pending}"

if [[ "${CONFIRM:-}" != "yes" ]]; then
  echo "Run again with CONFIRM=yes to restart them (their sandboxes stop while the VM reboots)."
  exit 0
fi

while IFS=$'\t' read -r ns name; do
  SAW_NS="${ns}" VM_NAME="${name}" "${SCRIPT_DIR}/openshell-saw-restart.sh"
done <<<"${pending}"
