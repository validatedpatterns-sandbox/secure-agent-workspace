#!/usr/bin/env python3
"""Stage approved resources and request operator-managed reloads; never grant access.

The reconciler reads Secret metadata, not payloads. Vault bootstrap is a separate
administrator command whose token stays outside the cluster workload and argv.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import ssl
import sys
import urllib.error
import urllib.request


MANAGED = "saw.redhat.com/trustee-managed-resources"
REVISION = "saw.redhat.com/trustee-resource-revision"
VERIFIED = "saw.redhat.com/trustee-verified-versions"
MAX_RESOURCES = 3
METADATA = "application/json;as=PartialObjectMetadata;g=meta.k8s.io;v=v1"
SA_DIR = Path("/var/run/secrets/kubernetes.io/serviceaccount")
NAME = re.compile(r"saw-cc-[a-f0-9]{56}")
SEGMENT = re.compile(r"[A-Za-z0-9_-]+")
CREDENTIAL_TEMPLATE = "{{ $nonempty := index .credential 0 }}{{ .credential }}"
SOURCE = "saw.redhat.com/trustee-source"
TLS_REVISION = "saw.redhat.com/trustee-serving-cert-sha256"


class BridgeError(Exception):
    """A safe diagnostic that contains no remote response body or credentials."""


class APIError(BridgeError):
    def __init__(self, status):
        self.status = status
        super().__init__(f"API request failed (HTTP {status})")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise BridgeError("API redirects are not permitted")


class API:
    def __init__(self, server, token_file, ca_file):
        if not re.fullmatch(r"https://(?:[A-Za-z0-9.-]+|\[[a-fA-F0-9:]+\])(?::[0-9]+)?", server):
            raise BridgeError("an HTTPS API server without a path is required")
        self.server = server
        self.token_file = Path(token_file)
        self.opener = urllib.request.build_opener(
            NoRedirect(), urllib.request.HTTPSHandler(context=ssl.create_default_context(cafile=ca_file)))

    def request(self, method, path, body=None, metadata=False, vault=False):
        token = self.token_file.read_text().strip()
        if not token or "\n" in token or "\r" in token:
            raise BridgeError("invalid API token file")
        headers = {"X-Vault-Token": token} if vault else {"Authorization": "Bearer " + token}
        headers["Accept"] = METADATA if metadata else "application/json"
        headers["Content-Type"] = "application/json-patch+json" if method == "PATCH" else "application/json"
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(self.server + path, data=data, headers=headers, method=method)
        try:
            with self.opener.open(req, timeout=3) as response:
                raw = response.read(2 * 1024 * 1024)
            return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as exc:
            raise APIError(exc.code) from None
        except (urllib.error.URLError, TimeoutError, ValueError):
            raise BridgeError("API connection or response failed") from None


def validate_config(config):
    """Also validate externally supplied bootstrap files before forming URLs/ACLs."""
    for key in ("namespace", "trusteeName", "kbsConfigName", "bootstrapPolicyName"):
        if not re.fullmatch(r"[a-z0-9]([-a-z0-9]*[a-z0-9])?", config[key]):
            raise BridgeError("invalid bridge object name")
    vault = config["vault"]
    for key in ("mount", "authMount"):
        if not SEGMENT.fullmatch(vault[key]):
            raise BridgeError("invalid Vault mount")
    if not re.fullmatch(r"[A-Za-z0-9_-]+(/[A-Za-z0-9_-]+)*", vault["prefix"]):
        raise BridgeError("invalid Vault prefix")
    if not re.fullmatch(r"[a-f0-9]{8}(-[a-f0-9]{4}){3}-[a-f0-9]{12}", config["installationID"]):
        raise BridgeError("invalid installation ID")
    if len(config["resources"]) > MAX_RESOURCES:
        raise BridgeError("bridge supports at most 3 staged resources per installation")
    seen = set()
    for resource in config["resources"]:
        name = resource["name"]
        if not NAME.fullmatch(name) or name in seen:
            raise BridgeError("invalid or duplicate resource identity")
        seen.add(name)
        if not re.fullmatch(r"([a-f0-9]{16,64}|[a-f0-9]{8}(-[a-f0-9]{4}){3}-[a-f0-9]{12})",
                            resource["registrationID"]):
            raise BridgeError("invalid registration ID")
        if resource["guestRole"] not in {"supervisor", "notebook"}:
            raise BridgeError("invalid guest role")
        required_role = {"inference": "supervisor", "browser-proof": "notebook"}.get(resource["purpose"])
        if required_role and resource["guestRole"] != required_role:
            raise BridgeError("resource purpose is assigned to the wrong guest role")
        if not re.fullmatch(r"[a-z0-9]([-a-z0-9]*[a-z0-9])?", resource["purpose"]):
            raise BridgeError("invalid resource purpose")
        if not SEGMENT.fullmatch(resource["vaultProperty"]):
            raise BridgeError("invalid Vault property")
        owner = resource["owner"]
        if (not isinstance(owner, dict) or not isinstance(owner.get("subject"), str) or not owner["subject"]
                or not isinstance(owner.get("issuer"), str) or not owner["issuer"].startswith("https://")):
            raise BridgeError("immutable owner issuer and subject are required")
        # Match Helm's Go JSON encoder, including its HTML/U+2028 escaping.
        identity = json.dumps([config["installationID"], owner["issuer"], owner["subject"],
                               resource["registrationID"], resource["guestRole"], resource["purpose"]],
                              ensure_ascii=False, separators=(",", ":"))
        for character, escaped in (("<", "\\u003c"), (">", "\\u003e"), ("&", "\\u0026"),
                                   ("\u2028", "\\u2028"), ("\u2029", "\\u2029")):
            identity = identity.replace(character, escaped)
        if name != "saw-cc-" + hashlib.sha256(identity.encode()).hexdigest()[:56]:
            raise BridgeError("resource name does not match the declared immutable identity")
        expected = "/".join((vault["prefix"], config["installationID"],
                             resource["registrationID"], resource["guestRole"], resource["purpose"], name))
        if resource["vaultPath"] != expected or resource["kbsResource"] != f"default/{name}/value":
            raise BridgeError("resource mapping does not match the registration contract")
        source = json.dumps([vault["server"], vault["mount"], expected, resource["vaultProperty"]], separators=(",", ":"))
        if resource["sourceDigest"] != hashlib.sha256(source.encode()).hexdigest():
            raise BridgeError("resource source marker does not match its Vault mapping")


def owned_by(obj, kind, uid):
    return any(ref.get("kind") == kind and ref.get("uid") == uid and ref.get("controller") is True
               for ref in obj.get("metadata", {}).get("ownerReferences", []))


def patch_object(api, path, obj, annotations, spec=None):
    """One optimistic patch preserves unrelated fields and rejects concurrent edits."""
    metadata = obj["metadata"]
    merged = dict(metadata.get("annotations") or {})
    merged.update(annotations)
    patch = [{"op": "test", "path": "/metadata/resourceVersion", "value": metadata["resourceVersion"]},
             {"op": "add", "path": "/metadata/annotations", "value": merged}]
    for key, value in (spec or {}).items():
        patch.append({"op": "add", "path": "/spec/" + key, "value": value})
    return api.request("PATCH", path, patch)


def certificate_revision(path):
    """Hash public certificate DER without reading the TLS private key."""
    try:
        pem = Path(path).read_bytes()
    except OSError:
        raise BridgeError("internal KBS serving certificate is unavailable") from None
    if not pem or len(pem) > 262144 or b"PRIVATE KEY" in pem:
        raise BridgeError("internal KBS serving certificate is invalid")
    try:
        text = pem.decode("ascii")
        pattern = re.compile(r"-----BEGIN CERTIFICATE-----\s+.*?-----END CERTIFICATE-----", re.DOTALL)
        blocks = pattern.findall(text)
        if not blocks or len(blocks) > 8 or pattern.sub("", text).strip():
            raise ValueError()
        # Parse every X.509 block before accepting a mounted update. Loading the
        # bundle validates its PEM and DER structure; it does not trust it for a
        # TLS connection.
        ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT).load_verify_locations(cadata=text)
        ders = []
        for block in blocks:
            der = ssl.PEM_cert_to_DER_cert(block)
            ders.append(der.encode("ascii") if isinstance(der, str) else der)
    except (UnicodeDecodeError, ValueError, ssl.SSLError):
        raise BridgeError("internal KBS serving certificate is invalid") from None
    return hashlib.sha256(b"\0".join(ders)).hexdigest()


def rotate_certificate(config, api, certificate_path):
    """Request an operator rollout after its selected HTTPS certificate changes."""
    tls = config.get("internalTLS")
    if not isinstance(tls, dict) or tls.get("enabled") is not True:
        return {"status": "disabled", "rolloutRequested": False}
    namespace = config.get("namespace")
    trustee_name = config.get("trusteeName")
    kbs_name = config.get("kbsConfigName")
    secret_name = tls.get("secretName")
    for value in (namespace, trustee_name, kbs_name, secret_name):
        if not isinstance(value, str) or not re.fullmatch(r"[a-z0-9]([-a-z0-9]*[a-z0-9])?", value):
            raise BridgeError("invalid internal TLS object name")
    revision = certificate_revision(certificate_path)
    coco = f"/apis/confidentialcontainers.org/v1alpha1/namespaces/{namespace}"
    core = f"/api/v1/namespaces/{namespace}"
    trustee_path = coco + "/trusteeconfigs/" + trustee_name
    trustee = api.request("GET", trustee_path)
    uid = trustee.get("metadata", {}).get("uid")
    if not uid or trustee.get("spec", {}).get("profileType") != "Restricted":
        raise BridgeError("Restricted Trustee configuration is required")
    if trustee.get("spec", {}).get("httpsSpec", {}).get("tlsSecretName") != secret_name:
        raise BridgeError("Trustee does not select the approved internal TLS Secret")
    reference = trustee.get("status", {}).get("kbsConfigRef", {})
    if reference.get("name") != kbs_name or reference.get("namespace") != namespace:
        raise BridgeError("operator-generated KbsConfig is not available")
    kbs_path = coco + "/kbsconfigs/" + kbs_name
    kbs = api.request("GET", kbs_path)
    if not owned_by(kbs, "TrusteeConfig", uid):
        raise BridgeError("KbsConfig ownership does not match TrusteeConfig")
    config_map_name = kbs.get("spec", {}).get("kbsConfigMapName")
    if config_map_name != kbs_name:
        raise BridgeError("unexpected operator configuration ConfigMap")
    config_map_path = core + "/configmaps/" + config_map_name
    config_map = api.request("GET", config_map_path, metadata=True)
    if not owned_by(config_map, "TrusteeConfig", uid):
        raise BridgeError("configuration ConfigMap ownership does not match TrusteeConfig")
    annotations = config_map.get("metadata", {}).get("annotations") or {}
    if annotations.get(TLS_REVISION) == revision:
        return {"status": "unchanged", "rolloutRequested": False}
    # The Trustee operator watches the generated ConfigMap and tracks its
    # resourceVersion on the KBS Pod template. This metadata-only change uses
    # that supported rollout path. The CronJob never reads the Secret API.
    patch_object(api, config_map_path, config_map, {TLS_REVISION: revision})
    return {"status": "updated", "rolloutRequested": True}


def reconcile(config, api):
    if config.get("enabled") is False:
        return {"status": "disabled"}
    validate_config(config)
    ns = config["namespace"]
    core = f"/api/v1/namespaces/{ns}"
    coco = f"/apis/confidentialcontainers.org/v1alpha1/namespaces/{ns}"
    trustee = api.request("GET", coco + "/trusteeconfigs/" + config["trusteeName"])
    uid = trustee["metadata"]["uid"]
    if trustee["spec"].get("profileType") != "Restricted":
        raise BridgeError("Restricted Trustee profile is required")
    reference = trustee.get("status", {}).get("kbsConfigRef", {})
    if reference.get("name") != config["kbsConfigName"] or reference.get("namespace") != ns:
        raise BridgeError("operator-generated KbsConfig is not available")
    policy = api.request("GET", f"/apis/networking.k8s.io/v1/namespaces/{ns}/networkpolicies/"
                         + config["bootstrapPolicyName"])
    pspec = policy.get("spec", {})
    if (pspec.get("podSelector") != {"matchLabels": {"app": "kbs"}}
            or "Ingress" not in pspec.get("policyTypes", []) or pspec.get("ingress", [])):
        raise BridgeError("closed bootstrap KBS ingress is required for staging")
    path = coco + "/kbsconfigs/" + config["kbsConfigName"]
    kbs = api.request("GET", path)
    if not owned_by(kbs, "TrusteeConfig", uid):
        raise BridgeError("KbsConfig ownership does not match TrusteeConfig")
    if kbs["spec"].get("kbsConfigMapName") != config["kbsConfigName"]:
        raise BridgeError("unexpected operator configuration ConfigMap")
    cm_path = core + "/configmaps/" + config["kbsConfigName"]
    cm = api.request("GET", cm_path, metadata=True)
    if not owned_by(cm, "TrusteeConfig", uid):
        raise BridgeError("configuration ConfigMap ownership does not match TrusteeConfig")
    try:
        previous = json.loads((kbs["metadata"].get("annotations") or {}).get(MANAGED, "[]"))
    except (TypeError, ValueError):
        raise BridgeError("invalid managed resource inventory") from None
    if not isinstance(previous, list) or not all(isinstance(x, str) and NAME.fullmatch(x) for x in previous):
        raise BridgeError("invalid managed resource inventory")
    annotations = kbs["metadata"].get("annotations") or {}
    try:
        verified = json.loads(annotations.get(VERIFIED, "[]"))
        if (not isinstance(verified, list) or any(
                not isinstance(row, list) or len(row) != 3
                or not all(isinstance(value, str) and value for value in row)
                or not NAME.fullmatch(row[0]) for row in verified)
                or len({row[0] for row in verified}) != len(verified)):
            raise ValueError()
    except (TypeError, ValueError):
        raise BridgeError("invalid verified resource inventory") from None
    current = kbs["spec"].get("kbsSecretResources") or []
    active, versions = [], []
    waiting = unsafe = degraded = 0
    vault = config["vault"]
    for resource in config["resources"]:
        name = resource["name"]
        attached = name in current and name in previous
        external = f"/apis/external-secrets.io/v1/namespaces/{ns}"
        try:
            store = api.request("GET", external + "/secretstores/" + name)
            expected_provider = {"vault": {
                "server": vault["server"], "path": vault["mount"], "version": "v2",
                "caProvider": vault["caProvider"],
                "auth": {"kubernetes": {"mountPath": vault["authMount"], "role": name,
                         "serviceAccountRef": {"name": name, "audiences": [vault["audience"]]}}}}}
            if (store.get("metadata", {}).get("deletionTimestamp")
                    or store.get("spec", {}).get("provider") != expected_provider):
                unsafe += 1
                continue
            es = api.request("GET", external + "/externalsecrets/" + name)
            ready = any(c.get("type") == "Ready" and c.get("status") == "True"
                        for c in es.get("status", {}).get("conditions", []))
            es_spec = es.get("spec", {})
            fields = es_spec.get("data") or []
            target = es_spec.get("target") or {}
            template = target.get("template") or {}
            source_matches = (len(fields) == 1 and fields[0].get("secretKey") == "credential"
                              and fields[0].get("remoteRef", {}).get("key") == resource["vaultPath"]
                              and fields[0].get("remoteRef", {}).get("property") == resource["vaultProperty"])
            if (es.get("metadata", {}).get("deletionTimestamp")
                    or target.get("name") != name or target.get("creationPolicy") != "Owner"
                    or template.get("engineVersion") != "v2"
                    or template.get("data") != {"value": CREDENTIAL_TEMPLATE}
                    or es_spec.get("dataFrom")
                    or es_spec.get("secretStoreRef") != {"name": name, "kind": "SecretStore"}
                    or not source_matches):
                unsafe += 1
                continue
            secret = api.request("GET", core + "/secrets/" + name, metadata=True)
            if (not owned_by(secret, "ExternalSecret", es["metadata"]["uid"])
                    or (secret.get("metadata", {}).get("annotations") or {}).get(SOURCE) != resource["sourceDigest"]
                    or secret.get("metadata", {}).get("deletionTimestamp")):
                unsafe += 1
                continue
            version = [name, secret["metadata"]["uid"], secret["metadata"]["resourceVersion"]]
            if not ready:
                if attached and version in verified:
                    degraded += 1  # Keep only the exact previously verified version.
                elif attached:
                    unsafe += 1
                    continue
                else:
                    waiting += 1
                    continue
            active.append(name)
            versions.append(version)
        except APIError as exc:
            if exc.status != 404:
                raise
            if attached:
                unsafe += 1
            else:
                waiting += 1
    desired = sorted(r["name"] for r in config["resources"])
    resources = sorted((set(current) - set(previous) - set(desired)) | set(active))
    inventory = json.dumps(desired, separators=(",", ":"))
    verified_json = json.dumps(sorted(versions), separators=(",", ":"))
    revision = hashlib.sha256(verified_json.encode()).hexdigest()
    membership_changed = resources != current
    refreshed = False
    # Membership changes alter the operator's Secret volumes and already roll
    # KBS. Persist the revision atomically with that change; no second CM bump.
    # For value-only changes, mark the CM first. A failed checkpoint patch can
    # then retry without issuing another reload (the CM already has this hash).
    if not membership_changed and annotations.get(REVISION) != revision:
        if (cm["metadata"].get("annotations") or {}).get(REVISION) != revision:
            patch_object(api, cm_path, cm, {REVISION: revision})
            refreshed = True
    checkpoint = {MANAGED: inventory, VERIFIED: verified_json, REVISION: revision}
    if membership_changed or any(annotations.get(key) != value for key, value in checkpoint.items()):
        patch_object(api, path, kbs, checkpoint,
                     {"kbsSecretResources": resources} if membership_changed else None)
    if unsafe or degraded:
        raise BridgeError(f"{unsafe} unsafe resource(s) detached; {degraded} refresh failure(s) retained")
    return {"registered": len(desired), "ready": len(active), "waiting": waiting,
            "status": "waiting" if waiting else "ready",
            "reloadRequested": membership_changed or refreshed}


def bootstrap(config, api):
    """Exact-path Vault ACLs and per-resource Kubernetes auth; no secret writes."""
    validate_config(config)
    vault = config["vault"]
    for resource in config["resources"]:
        name = resource["name"]
        acl_path = vault["mount"] + "/data/" + resource["vaultPath"]
        policy = ("path " + json.dumps(acl_path) + ' { capabilities = ["read"] }\n'
                  'path "auth/token/lookup-self" { capabilities = ["read"] }\n'
                  'path "auth/token/renew-self" { capabilities = ["update"] }\n')
        api.request("PUT", "/v1/sys/policies/acl/" + name, {"policy": policy}, vault=True)
        api.request("POST", f"/v1/auth/{vault['authMount']}/role/{name}", {
            "bound_service_account_names": [name],
            "bound_service_account_namespaces": [config["namespace"]],
            "audience": vault["audience"], "token_policies": [name],
            "token_no_default_policy": True, "token_ttl": "5m", "token_max_ttl": "10m",
        }, vault=True)
    return {"configuredVaultIdentities": len(config["resources"])}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("command", choices=["reconcile", "bootstrap", "rotate-certificate"])
    parser.add_argument("--config", required=True, help="public config.json from the bridge ConfigMap")
    parser.add_argument("--certificate", help="mounted public TLS certificate for rotation checks")
    parser.add_argument("--token-file", help="administrator Vault token file (bootstrap only)")
    parser.add_argument("--ca-file", help="Vault CA file (bootstrap only)")
    parser.add_argument("--vault-server", help="reachable HTTPS Vault endpoint (bootstrap only)")
    args = parser.parse_args(argv)
    try:
        config = json.loads(Path(args.config).read_text())
        if args.command == "reconcile" and config.get("enabled") is False:
            print(json.dumps({"status": "disabled"}))
            return 0
        if args.command == "rotate-certificate":
            if not args.certificate:
                raise BridgeError("certificate rotation requires --certificate")
            host = os.environ["KUBERNETES_SERVICE_HOST"]
            if ":" in host and not host.startswith("["):
                host = "[" + host + "]"
            server = "https://" + host + ":" + os.environ.get("KUBERNETES_SERVICE_PORT_HTTPS", "443")
            result = rotate_certificate(config, API(server, SA_DIR / "token", SA_DIR / "ca.crt"), args.certificate)
        elif args.command == "bootstrap":
            validate_config(config)
            if not args.token_file or not args.ca_file:
                raise BridgeError("bootstrap requires --token-file and --ca-file")
            result = bootstrap(config, API(args.vault_server or config["vault"]["server"],
                                           args.token_file, args.ca_file))
        else:
            validate_config(config)
            host = os.environ["KUBERNETES_SERVICE_HOST"]
            if ":" in host and not host.startswith("["):
                host = "[" + host + "]"
            server = "https://" + host + ":" + os.environ.get("KUBERNETES_SERVICE_PORT_HTTPS", "443")
            result = reconcile(config, API(server, SA_DIR / "token", SA_DIR / "ca.crt"))
        print(json.dumps(result, sort_keys=True))
        return 0
    except BridgeError as exc:
        print("Trustee bridge: " + str(exc), file=sys.stderr)
    except (OSError, ValueError, KeyError, TypeError):
        print("Trustee bridge: invalid configuration or unavailable local input", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
