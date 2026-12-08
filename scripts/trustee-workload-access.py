#!/usr/bin/env python3
"""Render a narrow workload allowance only after approved Trustee rollout.

Uses the current oc context for public GETs. Does not apply the result or read
provider material. Keep the bootstrap deny policy installed throughout.
"""
import argparse
import ipaddress
import json
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "charts/saw-trustee/files"))
from bridge import BridgeError
from configure import rollout_ready


class OC:
    def request(self, method, path, body=None):
        if method != "GET" or body is not None:
            raise BridgeError("workload access check is read only")
        # This API can GET the public reference bundle, never provider Secrets.
        result = subprocess.run(["oc", "--request-timeout=15s", "get", "--raw", path],
                                text=True, capture_output=True, timeout=25)
        if result.returncode:
            raise BridgeError("public Trustee readiness query failed")
        return json.loads(result.stdout)


def allowance(config, api, cidrs):
    if not cidrs or len(cidrs) > 32:
        raise BridgeError("select between one and 32 reviewed guest source IPs")
    peers = []
    for cidr in sorted(set(cidrs)):
        network = ipaddress.ip_network(cidr, strict=True)
        if (network.prefixlen != network.max_prefixlen or network.is_multicast
                or network.is_unspecified or network.is_loopback):
            raise BridgeError("allow only explicit guest source /32 or /128 addresses")
        peers.append({"ipBlock": {"cidr": str(network)}})
    proof = rollout_ready(config, api)
    return {"apiVersion": "networking.k8s.io/v1", "kind": "NetworkPolicy",
            "metadata": {"name": config["trusteeName"] + "-attested-guests", "namespace": config["namespace"],
                         "annotations": {"saw.redhat.com/reference-approval": proof["approvalDigest"]}},
            "spec": {"podSelector": {"matchLabels": {"app": "kbs"}}, "policyTypes": ["Ingress"],
                     "ingress": [{"from": peers, "ports": [{"protocol": "TCP", "port": 8080}]}]}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True, help="reviewed public configure config.json")
    parser.add_argument("--cidr", action="append", required=True, help="verified guest traffic source /32 or /128")
    parser.add_argument("--output", type=Path, required=True, help="new JSON manifest for review before oc apply")
    args = parser.parse_args()
    try:
        config = json.loads(args.config.read_text())
        manifest = allowance(config, OC(), args.cidr)
        with args.output.open("x") as output:
            output.write(json.dumps(manifest, indent=2) + "\n")
        print("Reviewed configuration is deployed; inspect the generated workload allowance before applying.")
    except (BridgeError, ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError):
        print("Workload access refused: configuration, rollout or source addresses are not ready", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
