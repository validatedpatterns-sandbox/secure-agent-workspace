#!/usr/bin/env python3
"""Render a narrow workload allowance only after approved Trustee rollout.

Uses the current oc context for public GETs. Does not apply the result or read
provider material. Keep the bootstrap deny policy installed throughout.
"""
import argparse
import hashlib
import ipaddress
import json
from pathlib import Path
import re
import subprocess
import sys
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "charts/saw-trustee/files"))
from bridge import BridgeError
from configure import configuration_plan, rollout_ready

sys.path.insert(0, str(ROOT / "kubernetes-runtime"))
from saw_kubernetes.confidential import ConfidentialError, verify_runtime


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


def native_allowance(config, api, registration):
    """Allow a native supervisor cohort before its next Pod IP is allocated.

    Namespace/Pod selectors grant connectivity only. The measured initdata,
    resource policy and attestation still authorize every credential release.
    """
    if (config.get("hardware") not in {"amd-snp", "intel-tdx"}
            or not isinstance(registration, dict) or set(registration) != {
                "namespace", "namespaceUID", "installationID", "registrationID",
                "owner", "gatewayID", "runtimeClass", "initdataSHA256"}):
        raise BridgeError("a reviewed native registration is required")
    ns, owner_id = registration["namespace"], registration["installationID"]
    rid, gateway = registration["registrationID"], registration["gatewayID"]
    for value in (ns, gateway):
        if not isinstance(value, str) or not re.fullmatch(r"[a-z0-9](?:[-a-z0-9]{0,61}[a-z0-9])?", value):
            raise BridgeError("invalid native workload scope")
    for value in (owner_id, registration["namespaceUID"]):
        if not isinstance(value, str) or str(uuid.UUID(value)) != value or uuid.UUID(value).int == 0:
            raise BridgeError("invalid native workload identity")
    if (not re.fullmatch(r"[a-f0-9]{16}", rid)
            or not isinstance(registration["owner"], dict)
            or set(registration["owner"]) != {"issuer", "subject"}):
        raise BridgeError("invalid native registration identity")
    owner = registration["owner"]
    identity = [owner_id, owner["issuer"], owner["subject"], rid, "supervisor", "inference"]
    encoded = json.dumps(identity, ensure_ascii=False, separators=(",", ":"))
    for before, after in (("&", "\\u0026"), ("<", "\\u003c"), (">", "\\u003e"),
                          ("\u2028", "\\u2028"), ("\u2029", "\\u2029")):
        encoded = encoded.replace(before, after)
    resource = "saw-cc-" + hashlib.sha256(encoded.encode()).hexdigest()[:56]
    _, _, bundle = configuration_plan(config, api)
    matches = [b for b in bundle["registrations"] if b["resource"] == resource
               and b["registrationID"] == rid and b["owner"] == owner
               and b["initdataSHA256"] == registration["initdataSHA256"]]
    if len(matches) != 1:
        raise BridgeError("native registration has no matching measured approval")
    namespace = api.request("GET", f"/api/v1/namespaces/{ns}")
    meta = namespace["metadata"]
    labels = {"kubernetes.io/metadata.name": ns, "saw.redhat.com/runtime-owner": owner_id,
              "saw.redhat.com/registration": rid}
    if (meta.get("uid") != registration["namespaceUID"] or meta.get("deletionTimestamp")
            or any(meta.get("labels", {}).get(k) != v for k, v in labels.items())):
        raise BridgeError("native workspace namespace changed")
    runtime = registration["runtimeClass"]
    if (not isinstance(runtime, dict) or set(runtime) != {"name", "uid", "sha256"}
            or runtime["name"] != "kata-cc"):
        raise BridgeError("a native confidential RuntimeClass approval is required")
    verify_runtime(runtime, api.request("GET", "/apis/node.k8s.io/v1/runtimeclasses/" + runtime["name"]),
                   config["hardware"])
    legacy = "saw-ctl-" + rid
    stable = "saw-ctl-" + hashlib.sha256(gateway.encode()).hexdigest()[:20]
    control = meta.get("labels", {}).get("saw.redhat.com/control-namespace", legacy)
    if not isinstance(control, str) or control not in {legacy, stable}:
        raise BridgeError("native control namespace is outside the reviewed workspace")
    control_meta = api.request("GET", f"/api/v1/namespaces/{control}")["metadata"]
    if (control_meta.get("deletionTimestamp") or any(
            control_meta.get("labels", {}).get(key) != value for key, value in {
                "kubernetes.io/metadata.name": control, "saw.redhat.com/runtime-owner": owner_id,
                "saw.redhat.com/registration": rid}.items())):
        raise BridgeError("native control namespace ownership changed")
    enrollment = api.request("GET", f"/api/v1/namespaces/{control}/configmaps/saw-portal-enrollment")
    binding = json.loads(enrollment.get("data", {}).get("binding.json", "{}"))
    enrolled = binding.get("intent", {}).get("bindings", {})
    confidential = enrolled.get("confidential", {})
    if (enrollment.get("immutable") is not True or enrollment["metadata"].get("deletionTimestamp")
            or enrollment["metadata"].get("labels", {}).get("saw.redhat.com/runtime-owner") != owner_id
            or binding.get("registration") != rid
            or any(enrolled.get(k) != v for k, v in {
                "namespace": ns, "namespaceUID": registration["namespaceUID"], "ownerID": owner_id,
                "ownerSubject": owner["subject"]}.items())
            or any(confidential.get(k) != v for k, v in {
                "hardware": config["hardware"], "runtimeClass": runtime, "ownerIssuer": owner["issuer"],
                "registrationID": rid, "initdataSHA256": registration["initdataSHA256"]}.items())):
        raise BridgeError("immutable native enrollment does not match the reviewed registration")
    verify_supervisor_egress(config, api, ns, gateway)
    proof = rollout_ready(config, api)
    return {"apiVersion": "networking.k8s.io/v1", "kind": "NetworkPolicy",
            "metadata": {"name": config["trusteeName"] + "-supervisors-" + rid,
                         "namespace": config["namespace"], "annotations": {
                             "saw.redhat.com/reference-approval": proof["approvalDigest"],
                             "saw.redhat.com/reviewed-source-namespace-uid": registration["namespaceUID"]}},
            "spec": {"podSelector": {"matchLabels": {"app": "kbs"}}, "policyTypes": ["Ingress"],
                     "ingress": [{"from": [{"namespaceSelector": {"matchLabels": labels},
                         "podSelector": {"matchLabels": {"openshell.ai/boundary-role": "supervisor",
                             "openshell.ai/gateway-id": gateway, "openshell.ai/managed-by": "openshell"}}}],
                         "ports": [{"protocol": "TCP", "port": 8080}]}]}}


def verify_supervisor_egress(config, api, namespace, gateway):
    """Require the live managed KBS destination before rendering native ingress.

    The Service is HTTPS 443; OVN applies the pod peer at backend TCP 8080.
    This verifies the declared path, not connectivity or every cluster policy.
    """
    name = f"saw-{namespace}-runtime-egress"
    policy = api.request("GET", "/apis/policy.networking.k8s.io/v1alpha1/adminnetworkpolicies/" + name)
    spec = policy.get("spec", {})
    subject = {"pods": {
        "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": namespace}},
        "podSelector": {"matchLabels": {"openshell.ai/boundary-role": "supervisor",
                                       "openshell.ai/gateway-id": gateway}}}}
    if policy.get("metadata", {}).get("deletionTimestamp") or spec.get("subject") != subject:
        raise BridgeError("supervisor KBS egress source does not match the registration")
    expected = {"name": "trustee-kbs", "action": "Pass", "to": [{"pods": {
        "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": config["namespace"]}},
        "podSelector": {"matchLabels": {"app": "kbs"}}}}],
        "ports": [{"portNumber": {"protocol": "TCP", "port": 8080}}]}
    for rule in spec.get("egress", []):
        if rule.get("action") == "Deny":
            break
        candidate = dict(rule)
        candidate["name"] = expected["name"]
        backend = expected["ports"][0]
        service = {"portNumber": {"protocol": "TCP", "port": 443}}
        # Existing reviewed registrations may explicitly name both the
        # Service and backend ports. Checking them must not invalidate their
        # immutable boundary solely because the rule has a different name.
        if candidate.get("ports") in ([backend], [service, backend], [backend, service]):
            candidate["ports"] = [backend]
        if candidate == expected:
            return
    raise BridgeError("supervisor KBS egress requires the reviewed destination before any deny")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True, help="reviewed public configure config.json")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--cidr", action="append", help="verified guest traffic source /32 or /128")
    source.add_argument("--native-registration", type=Path, help="reviewed public native registration JSON")
    parser.add_argument("--output", type=Path, required=True, help="new JSON manifest for review before oc apply")
    args = parser.parse_args()
    try:
        config = json.loads(args.config.read_text())
        manifest = (native_allowance(config, OC(), json.loads(args.native_registration.read_text()))
                    if args.native_registration else allowance(config, OC(), args.cidr))
        with args.output.open("x") as output:
            output.write(json.dumps(manifest, indent=2) + "\n")
        print("Reviewed configuration is deployed; inspect the generated workload allowance before applying. "
              "Live guest connectivity must still be verified with all workspace policies enabled.")
    except (BridgeError, ConfidentialError, ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError):
        print("Workload access refused: configuration, rollout or source addresses are not ready", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
