#!/usr/bin/env bash
# Mark the pattern-owned Pipelines CSV before framework uninstall and clean it up afterward.
set -euo pipefail

namespace=openshift-operators

if [[ $# != 1 || ( $1 != mark && $1 != cleanup ) ]]; then
  echo "Usage: ${0##*/} mark|cleanup" >&2
  exit 2
fi

if [[ $1 == mark ]]; then
  name=openshift-pipelines-operator-rh
  tracking="secure-agent-workspace-prod:operators.coreos.com/Subscription:${namespace}/${name}"
  subscription="$(oc get subscription "${name}" -n "${namespace}" \
    -o json --ignore-not-found)"
  if [[ -z "${subscription}" ]]; then
    echo "Pattern Pipelines subscription is absent."
    exit 0
  fi
  if ! jq -e --arg tracking "${tracking}" \
      '.metadata.annotations["argocd.argoproj.io/tracking-id"] == $tracking' \
      <<<"${subscription}" >/dev/null; then
    echo "Keeping Pipelines CSV: the subscription has no pattern ownership."
    exit 0
  fi

  csv="$(jq -r '.status.installedCSV // .status.currentCSV // empty' \
    <<<"${subscription}")"
  if [[ -z "${csv}" ]]; then
    echo "Pattern Pipelines subscription has no installed CSV."
    exit 0
  fi
  if [[ ! "${csv}" =~ ^openshift-pipelines-operator-rh\.v[0-9] ]]; then
    echo "Error: unexpected Pipelines CSV name: ${csv}" >&2
    exit 1
  fi
  object="$(oc get csv "${csv}" -n "${namespace}" -o json --ignore-not-found)"
  if [[ -z "${object}" ]]; then
    echo "Pipelines CSV ${csv} is already absent."
    exit 0
  fi
  if ! jq -e '.metadata.labels["olm.managed"] == "true" and
      (.metadata.labels | has("operators.coreos.com/openshift-pipelines-operator-rh.openshift-operators"))' \
      <<<"${object}" >/dev/null; then
    echo "Keeping Pipelines CSV ${csv}: it has no matching OLM ownership labels."
    exit 0
  fi
  oc annotate csv "${csv}" -n "${namespace}" \
    openshell.pattern/cleanup-on-uninstall=secure-agent-workspace-prod --overwrite
  exit 0
fi

subscriptions="$(oc get subscriptions.operators.coreos.com -A -o json)"
if jq -e '.items | any(.spec.name == "openshift-pipelines-operator-rh")' \
    <<<"${subscriptions}" >/dev/null; then
  echo "Keeping Pipelines CSV: a Pipelines subscription still exists."
  exit 0
fi

objects="$(oc get csv -n "${namespace}" -o json)"
names="$(jq -r '.items[] | select(
  .metadata.annotations["openshell.pattern/cleanup-on-uninstall"] ==
    "secure-agent-workspace-prod" and
  .metadata.labels["olm.managed"] == "true" and
  (.metadata.labels | has("operators.coreos.com/openshift-pipelines-operator-rh.openshift-operators")) and
  (.metadata.name | test("^openshift-pipelines-operator-rh\\.v[0-9]"))) |
  .metadata.name' <<<"${objects}")"
while IFS= read -r name; do
  [[ -n "${name}" ]] || continue
  echo "Deleting pattern-owned Pipelines CSV ${namespace}/${name}."
  oc delete csv "${name}" -n "${namespace}" --wait=false
done <<<"${names}"
