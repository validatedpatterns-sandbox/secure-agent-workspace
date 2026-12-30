#!/usr/bin/env python3
"""Configure the operator-owned KBS without handling provider material.

Reference and collateral objects are public verification inputs. Provider
resource membership and reload checkpoints remain owned by bridge.py.
"""
import argparse
import base64
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import tomllib

from bridge import API, BridgeError, owned_by, SA_DIR

REQUIRED = {
    "amd-snp": {"snp_launch_measurement", "snp_bootloader", "snp_microcode", "snp_snp_svn", "snp_tee_svn"},
    "intel-tdx": {"mr_td", "rtmr_1", "rtmr_2", "xfam"},
    "azure-peerpods": {"snp_pcr03", "snp_pcr09", "snp_pcr11", "snp_pcr12"},
}
SNP_TCB_REFERENCES = {"snp_bootloader", "snp_microcode", "snp_snp_svn", "snp_tee_svn"}


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def validate_bundle(bundle, config, now=None):
    """Fail closed on partial, expired or registration-mismatched references."""
    now = now or datetime.now(timezone.utc)
    if (bundle.get("schemaVersion") != 1 or bundle.get("hardware") != config["hardware"]
            or not re.fullmatch(r".+@sha256:[a-f0-9]{64}", bundle.get("releaseImage", ""))
            or not re.fullmatch(r"[a-f0-9]{40}", bundle.get("sourceRevision", ""))):
        raise BridgeError("reference provenance is incomplete")
    expiry = datetime.fromisoformat(bundle["expires"].replace("Z", "+00:00"))
    if expiry <= now or expiry > now + timedelta(days=365):
        raise BridgeError("reference approval expired or exceeds one year")
    values = bundle["referenceValues"]
    if not isinstance(values, dict) or not REQUIRED[config["hardware"]] <= values.keys():
        raise BridgeError("required firmware references are missing")
    for key, items in values.items():
        if (not re.fullmatch(r"[a-zA-Z0-9_]+", key) or not isinstance(items, list) or not items
                or len(items) > 32):
            raise BridgeError("invalid firmware reference value")
        # The SNP verifier emits JSON numbers for these u8 fields; RVPS 1.2
        # preserves JSON types. Strings such as "12" cannot match number 12.
        if key in SNP_TCB_REFERENCES:
            valid = all(type(item) is int and 0 <= item <= 255 for item in items)
        else:
            valid = all(isinstance(item, str) and item and len(item) <= 256 for item in items)
        if not valid:
            raise BridgeError("invalid firmware reference value type")
    approved = {r["name"]: r for r in config["resources"] if r["guestRole"] == "supervisor"}
    bindings = bundle["registrations"]
    if not isinstance(bindings, list) or not bindings or len(bindings) > 3:
        raise BridgeError("no approved confidential registration")
    seen, measured = set(), set()
    for binding in bindings:
        resource = approved.get(binding.get("resource"))
        if (resource is None or binding["resource"] in seen
                or binding.get("registrationID") != resource["registrationID"]
                or binding.get("owner") != resource["owner"]
                or resource["purpose"] != "inference"
                or not re.fullmatch(r"[a-f0-9]{64}", binding.get("initdataSHA256", ""))
                or not re.fullmatch(r"[a-f0-9]{64,128}", binding.get("initData", ""))):
            raise BridgeError("reference approval does not match a staged supervisor registration")
        raw_hash = bytes.fromhex(binding["initdataSHA256"])
        # Match the verifier's actual claim width: SNP HOST_DATA is 32 bytes;
        # native TDX MRCONFIGID is 48 bytes, with a zero-padded SHA-256 digest.
        expected = {
            "amd-snp": raw_hash.hex(),
            "intel-tdx": (raw_hash + bytes(16)).hex(),
            "azure-peerpods": hashlib.sha256(bytes(32) + raw_hash).hexdigest(),
        }[config["hardware"]]
        if binding["initData"] != expected:
            raise BridgeError("initdata claim is not derived from the approved measured bytes")
        if binding["initdataSHA256"] in measured:
            raise BridgeError("different registrations must not share measured initdata")
        seen.add(binding["resource"])
        measured.add(binding["initdataSHA256"])
    return values, bindings


def cpu_policy(hardware):
    """Strict subset of trustee-chart 0.10.1, with no degraded fallbacks."""
    checks = {
        "amd-snp": [
            'input.snp.measurement in query_reference_value("snp_launch_measurement")',
            'input.snp.policy_debug_allowed == false', 'input.snp.policy_migrate_ma == false',
            *[f'input.snp.reported_tcb_{claim} in query_reference_value("{reference}")' for claim, reference in (
                ("bootloader", "snp_bootloader"), ("microcode", "snp_microcode"),
                ("snp", "snp_snp_svn"), ("tee", "snp_tee_svn"))]],
        "intel-tdx": [
            *[f'input.tdx.quote.body.{field} in query_reference_value("{field}")'
              for field in ("mr_td", "rtmr_1", "rtmr_2", "xfam")],
            'input.tdx.td_attributes.debug == false', 'input.tdx.tcb_status == "UpToDate"',
            'input.tdx.collateral_expiration_status == "0"',
            'input.tdx.quote.header.tee_type == "81000000"',
            'input.tdx.quote.header.vendor_id == "939a7233f79c4ca9940a0db3957f0607"'],
        "azure-peerpods": [
            *[f'input["az-snp-vtpm"].tpm.pcr{pcr} in query_reference_value("snp_pcr{pcr}")'
              for pcr in ("03", "08", "09", "11", "12")],
            'input["az-snp-vtpm"].tpm.pcr08 == input.init_data',
            'input["az-snp-vtpm"].policy_debug_allowed == false',
            'input["az-snp-vtpm"].policy_migrate_ma == false'],
    }[hardware]
    conditions = '\n  '.join(checks + ['input.init_data in query_reference_value("init_data")'])
    return '''package policy
import rego.v1
default executables := 33
default hardware := 97
default configuration := 36
trust_claims := {"executables": executables, "hardware": hardware, "configuration": configuration,
 "file-system": 0, "instance-identity": 0, "runtime-opaque": 0, "storage-opaque": 0, "sourced-data": 0}
executables := 3 if { approved }
hardware := 2 if { approved }
configuration := 2 if { approved }
approved if {
  ''' + conditions + '\n}\n'


def resource_policy(hardware, bindings, expires):
    evidence = {"amd-snp": "snp", "intel-tdx": "tdx", "azure-peerpods": "az-snp-vtpm"}[hardware]
    # The initdata pins the supervisor image, commands, registration, URI and
    # endpoints. An owner label is never treated as attested identity.
    # Trustee's policy parser limits lines to 1024 columns. Keep even the
    # largest approved registration set multiline; retain only evaluated
    # fields here, with the complete owner binding in the approval/history.
    release_bindings = [{"initData": b["initData"], "resource": b["resource"]} for b in bindings]
    encoded_bindings = json.dumps(release_bindings, sort_keys=True, indent=2)
    return '''package policy
import rego.v1
default allow := false
allow if {
  data.plugin == "resource"
  count(input.submods) == 1
  cpu := input.submods.cpu0
  vector := cpu["ear.trustworthiness-vector"]
  vector.executables == 3
  vector.hardware == 2
  vector.configuration == 2
  evidence := cpu["ear.veraison.annotated-evidence"]
  evidence[''' + json.dumps(evidence) + ''']
  time.now_ns() < time.parse_rfc3339_ns(''' + json.dumps(expires) + ''')
  some binding in ''' + encoded_bindings + '''
  evidence.init_data == binding.initData
  data["resource-path"] == ["default", binding.resource, "value"]
}
'''


def rvps(values, bindings, expires, hardware):
    expiry = datetime.fromisoformat(expires.replace("Z", "+00:00"))
    if expiry.tzinfo is None:
        raise BridgeError("RVPS expiration requires an explicit timezone")
    # Trustee 1.2's ReferenceValue deserializer accepts whole-second UTC Z
    # timestamps only. RFC3339 offsets/fractions in an approved bundle must
    # be normalized here; dropping fractions expires at most one second early.
    rvps_expiry = expiry.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    values = dict(values, init_data=sorted({b["initData"] for b in bindings}))
    if hardware == "azure-peerpods":
        values["snp_pcr08"] = values["init_data"]
    result = {}
    for name, items in values.items():
        entry = {"version": "0.1.0", "name": name, "expiration": rvps_expiry, "value": items}
        result[name] = base64.urlsafe_b64encode(canonical(entry).encode()).decode()
    return canonical(result)


def patch(api, path, obj, field, value):
    if obj.get(field) == value:
        return False
    api.request("PATCH", path, [
        {"op": "test", "path": "/metadata/resourceVersion", "value": obj["metadata"]["resourceVersion"]},
        {"op": "add", "path": "/" + field, "value": value}])
    return True


def configuration_plan(config, api):
    ns, name = config["namespace"], config["trusteeName"]
    core = f"/api/v1/namespaces/{ns}"
    coco = f"/apis/confidentialcontainers.org/v1alpha1/namespaces/{ns}"
    trustee = api.request("GET", coco + "/trusteeconfigs/" + name)
    reference = trustee.get("status", {}).get("kbsConfigRef", {})
    if (trustee.get("spec", {}).get("profileType") != "Restricted"
            or reference.get("name") != name + "-kbs-config" or reference.get("namespace") != ns):
        raise BridgeError("Restricted Trustee is not ready")
    path = coco + "/kbsconfigs/" + name + "-kbs-config"
    kbs = api.request("GET", path)
    cm_path = core + "/configmaps/" + name + "-kbs-config"
    cm = api.request("GET", cm_path)
    if not all(owned_by(o, "TrusteeConfig", trustee["metadata"]["uid"]) for o in (kbs, cm)):
        raise BridgeError("operator-owned configuration identity changed")
    secret = api.request("GET", core + "/secrets/" + config["referenceSecret"])
    bundle = json.loads(base64.b64decode(secret["data"]["bundle.json"], validate=True))
    if hashlib.sha256(canonical(bundle).encode()).hexdigest() != config["referenceSHA256"]:
        raise BridgeError("reference bundle does not match the independent approval")
    values, bindings = validate_bundle(bundle, config)
    data = dict(cm["data"])
    candidates = [key for key, value in data.items() if key.endswith(".toml")
                  and "http_server" in value]
    if len(candidates) != 1:
        raise BridgeError("unsupported operator KBS configuration layout")
    key = candidates[0]
    toml = data[key]
    parsed = tomllib.loads(toml)
    if (parsed.get("http_server", {}).get("insecure_http") is not False
            or parsed["http_server"].get("private_key") != "/etc/https-key/privateKey"
            or parsed["http_server"].get("certificate") != "/etc/https-cert/certificate"
            or parsed.get("admin", {}).get("authorization_mode") != "DenyAll"
            or parsed.get("attestation_token", {}).get("insecure_header_jwk") is not False
            or parsed["attestation_token"].get("attestation_token_type") != "CoCo"
            or parsed["attestation_token"].get("trusted_certs_paths") != ["/etc/attestation-cert/token.crt"]
            or parsed.get("attestation_service", {}).get("type") != "coco_as_builtin"):
        raise BridgeError("operator configuration does not preserve Restricted security")
    # Replace only our verifier section; preserve TLS, resources and broker.
    section = "snp_verifier" if config["hardware"] == "amd-snp" else "dcap_verifier"
    if config["hardware"] != "azure-peerpods":
        pattern = r"(?ms)^\[attestation_service\.verifier_config\." + section + r"\]\n.*?(?=^\[|\Z)"
        toml = re.sub(pattern, "", toml)
        if config["hardware"] == "amd-snp":
            mode = 'vcek_sources = [{ type = "OfflineStore" }]' if config["airgap"] else 'vcek_sources = [{ type = "KDS" }]'
        else:
            url = ("file:///opt/confidential-containers/attestation-service/tdx/platform_collaterals.json"
                   if config["airgap"] else "https://api.trustedservices.intel.com/sgx/certification/v4/")
            mode = 'collateral_service = ' + json.dumps(url) + '\ntcb_update_type = "early"'
        toml = toml.rstrip() + f"\n\n[attestation_service.verifier_config.{section}]\n{mode}\n"
    data[key] = toml
    # Parse before publishing. Updating policies/references rolls KBS through
    # its operator's ConfigMap watches; no Deployment patch permission needed.
    tomllib.loads(toml)
    spec = dict(kbs["spec"])
    expected_maps = {"kbsConfigMapName": name + "-kbs-config",
                     "kbsAttestationPolicyConfigMapName": name + "-attestation-policy-cpu",
                     "kbsResourcePolicyConfigMapName": name + "-resource-policy",
                     "kbsRvpsRefValuesConfigMapName": name + "-rvps-reference-values"}
    if any(spec.get(key) != value for key, value in expected_maps.items()):
        raise BridgeError("operator policy/reference ConfigMap identity changed")
    changes = []
    for suffix, content in (
            ("attestation-policy-cpu", {"default_cpu.rego": cpu_policy(config["hardware"])}),
            ("resource-policy", {"resource-policy.rego": resource_policy(config["hardware"], bindings, bundle["expires"])}),
            ("rvps-reference-values", {"reference_value": rvps(values, bindings, bundle["expires"], config["hardware"])})):
        target = core + "/configmaps/" + name + "-" + suffix
        obj = api.request("GET", target)
        if not owned_by(obj, "TrusteeConfig", trustee["metadata"]["uid"]):
            raise BridgeError("operator policy/reference ConfigMap ownership changed")
        if suffix == "resource-policy":
            # Retired guests must not acquire another registration's identity
            # through a later reuse of the same measured initdata. KBS reads
            # resource-policy.rego only; this JSON file is not a policy module.
            history = json.loads(obj.get("data", {}).get("measured-registration-history.json", "{}"))
            if (not isinstance(history, dict) or len(history) > 1024
                    or any(not re.fullmatch(r"[a-f0-9]{64}", key)
                           or not isinstance(value, str) or not re.fullmatch(r"[a-f0-9]{64}", value)
                           for key, value in history.items())):
                raise BridgeError("invalid measured registration history")
            for binding in bindings:
                identity = hashlib.sha256(canonical([binding["resource"], binding["registrationID"], binding["owner"]]).encode()).hexdigest()
                digest = binding["initdataSHA256"]
                if digest in history and history[digest] != identity:
                    raise BridgeError("measured initdata belonged to a different registration")
                history[digest] = identity
            if len(history) > 1024:
                raise BridgeError("measured registration history needs an explicit retirement review")
            content["measured-registration-history.json"] = canonical(history)
        changes.append((target, obj, "data", dict(obj.get("data", {}), **content)))
    caches = []
    for item in config["snpVcekSecrets"]:
        caches.append({"secretName": item["secretName"], "mountPath":
                       "/opt/confidential-containers/attestation-service/kds-store/vcek/" + item["hwid"]})
    if config["hardware"] == "intel-tdx" and config["airgap"]:
        caches.append({"secretName": config["tdxCollateralSecret"], "mountPath":
                       "/opt/confidential-containers/attestation-service/tdx"})
    if config["hardware"] == "amd-snp" and config["airgap"] and not caches:
        raise BridgeError("offline SNP requires explicit per-chip VCEK caches")
    # Remove stale caches when switching to connected verification. Preserve
    # resource membership and every unrelated field owned by the bridge/operator.
    if caches or "kbsLocalCertCacheSpec" in spec:
        spec["kbsLocalCertCacheSpec"] = {"secrets": caches}
    changes.extend(((cm_path, cm, "data", data), (path, kbs, "spec", spec)))
    return changes, kbs, bundle


def rollout_ready(config, api):
    """Read-only proof that the approved public configuration is deployed."""
    changes, kbs, bundle = configuration_plan(config, api)
    if any(obj.get(field) != value for _, obj, field, value in changes):
        raise BridgeError("approved Trustee configuration has not converged")
    path = f'/apis/apps/v1/namespaces/{config["namespace"]}/deployments/trustee-deployment'
    deployment = api.request("GET", path)
    status = deployment.get("status", {})
    count = deployment.get("spec", {}).get("replicas", 1)
    if (not owned_by(deployment, "KbsConfig", kbs["metadata"]["uid"])
            or kbs.get("status", {}).get("isReady") is not True
            or count < 1 or status.get("observedGeneration") != deployment["metadata"]["generation"]
            or any(status.get(key, 0) != count for key in
                   ("updatedReplicas", "availableReplicas", "readyReplicas", "replicas"))
            or status.get("terminatingReplicas", 0)):
        raise BridgeError("approved KBS rollout is not ready")
    annotation = deployment["spec"]["template"].get("metadata", {}).get("annotations", {}).get(
        "kbs.confidentialcontainers.org/configmap-versions", "")
    versions = dict(item.split(":", 1) for item in annotation.split(",") if ":" in item)
    for _, obj, field, _ in changes:
        if field == "data" and versions.get(obj["metadata"]["name"]) != obj["metadata"]["resourceVersion"]:
            raise BridgeError("KBS has not rolled out the approved ConfigMap versions")
    return {"status": "ready", "approvalDigest": hashlib.sha256(canonical(bundle).encode()).hexdigest()}


def reconcile(config, api):
    # Validate and read every object before the first mutation. Partial input,
    # changed ownership or an unsupported operator layout cannot publish policy.
    changes, _, bundle = configuration_plan(config, api)
    changed = False
    for path, obj, field, value in changes:
        changed = patch(api, path, obj, field, value) or changed
    return {"status": "configured" if changed else "unchanged",
            "approvalDigest": hashlib.sha256(canonical(bundle).encode()).hexdigest()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True)
    args = parser.parse_args()
    try:
        config = json.loads(Path(args.config).read_text())
        host = os.environ["KUBERNETES_SERVICE_HOST"]
        if ":" in host:
            host = "[" + host.strip("[]") + "]"
        api = API("https://" + host + ":" + os.environ.get("KUBERNETES_SERVICE_PORT_HTTPS", "443"),
                  SA_DIR / "token", SA_DIR / "ca.crt")
        print(canonical(reconcile(config, api)))
    except (BridgeError, ValueError, KeyError, TypeError, OSError):
        print("Trustee configuration rejected or not ready", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
