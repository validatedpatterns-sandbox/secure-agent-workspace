# Source from scripts running with set -o pipefail.
saw_gateway_vms() {
  oc get vm -A -l openshell.pattern/role=gateway -o json
}

# Print metadata, or null if the namespace is absent. API errors propagate.
namespace_metadata() {
  oc get namespaces -o json | jq -c --arg ns "$1" '
    first(.items[] | select(.metadata.name == $ns) | .metadata) // null'
}

release_present() {
  helm list -n "$2" -o json | jq -r --arg release "$1" 'any(.name == $release)'
}
