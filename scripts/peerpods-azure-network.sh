#!/usr/bin/env bash
# Read-only Azure peer-pod network inventory. Cloud network provisioning belongs
# to the platform administrator; never copy cluster-wide Azure credentials.
set -euo pipefail
python3 - <<'PYTHON'
import json, subprocess

def get(resource, *args):
    return json.loads(subprocess.check_output(["oc", "get", resource, *args, "-o", "json"], text=True))
infra = get("infrastructure", "cluster")["status"]["platformStatus"]
if infra.get("type") != "Azure":
    raise SystemExit("Azure platform required")
sets = get("machinesets", "-n", "openshift-machine-api")["items"]
if not sets:
    raise SystemExit("no MachineSet available; ask the platform administrator for the network IDs")
providers = [s["spec"]["template"]["spec"]["providerSpec"]["value"] for s in sets]
networks = {(p.get("vnet"), p.get("subnet")) for p in providers}
if len(networks) != 1:
    raise SystemExit("multiple worker networks; select and review the target subnet explicitly")
vnet, subnet = networks.pop()
print(json.dumps({"resourceGroup": infra["azure"]["resourceGroupName"],
                 "networkResourceGroup": infra["azure"]["networkResourceGroupName"],
                 "vnet": vnet, "subnet": subnet}, indent=2))
print("Ask the Azure administrator to verify NAT, NSG, DNS and the approved confidential VM image before enabling peer pods.")
PYTHON
