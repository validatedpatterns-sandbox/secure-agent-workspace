"""Public confidential-runtime configuration and read-only platform checks.

These checks establish prerequisites, not attestation. Only Trustee may
authorize a credential release after verifying evidence from the guest.
"""
from __future__ import annotations

import base64
import gzip
import hashlib
import io
import json
import re
import ssl
import zlib
from urllib.parse import urlsplit


PROFILES = {"amd-snp": "kata-cc", "intel-tdx": "kata-cc", "azure-peerpods": "kata-remote"}
HANDLERS = {"amd-snp": {"kata-cc", "kata-snp"}, "intel-tdx": {"kata-cc", "kata-tdx"},
            "azure-peerpods": {"kata-remote"}}
INSTALLATION_ID = r"[a-f0-9]{8}(-[a-f0-9]{4}){3}-[a-f0-9]{12}"


class ConfidentialError(ValueError):
    pass


def placement_digest(runtime):
    value = {key: runtime.get(key) for key in ("handler", "overhead", "scheduling")}
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def verify_runtime(approval, runtime, hardware):
    """Pin the operator-created class, including scheduling and overhead."""
    if (not isinstance(approval, dict) or set(approval) != {"name", "uid", "sha256"}
            or approval["name"] != PROFILES.get(hardware)
            or not re.fullmatch(r"[a-f0-9]{64}", str(approval["sha256"]))
            or not approval["uid"] or runtime.get("metadata", {}).get("deletionTimestamp")
            or runtime.get("metadata", {}).get("name") != approval["name"]
            or runtime.get("metadata", {}).get("uid") != approval["uid"]
            or runtime.get("handler") not in HANDLERS.get(hardware, ())
            or placement_digest(runtime) != approval["sha256"]):
        raise ConfidentialError("confidential supervisor RuntimeClass approval changed")


def credential_bindings(config):
    """Validate the public PR2 bridge mapping. Never accept an arbitrary URI."""
    conf = config.get("confidential")
    if conf is None:
        return {}
    if (not isinstance(conf, dict) or set(conf) - {"installationID"} != {
            "hardware", "runtimeClass", "ownerIssuer", "registrationID", "initdataSHA256", "bindings"}
            or conf["hardware"] not in PROFILES or config.get("mode") != "kata"
            or conf["runtimeClass"].get("name") != PROFILES[conf["hardware"]]
            or not re.fullmatch(r"https://[^\s]+", str(conf["ownerIssuer"]))
            or not re.fullmatch(r"[a-f0-9]{16}", str(conf["registrationID"]))
            or not re.fullmatch(r"[a-f0-9]{64}", str(conf["initdataSHA256"]))
            or not isinstance(conf["bindings"], list) or len(conf["bindings"]) != 1):
        raise ConfidentialError("invalid confidential registration approval")
    installation = conf.get("installationID", config["ownerID"])
    if "installationID" in conf and not re.fullmatch(INSTALLATION_ID, str(installation)):
        raise ConfidentialError("invalid confidential installation identity")
    result = {}
    for binding in conf["bindings"]:
        if (not isinstance(binding, dict) or set(binding) != {"secret", "key", "type", "uri"}
                or binding["type"] not in {"nvidia", "openai", "custom-inference"}):
            raise ConfidentialError("only an approved static bearer inference binding is supported")
        identity = [installation, conf["ownerIssuer"], config["ownerSubject"],
                    conf["registrationID"], "supervisor", "inference"]
        # Match Go/Helm JSON escaping used by PR2, including HTML characters.
        raw = json.dumps(identity, ensure_ascii=False, separators=(",", ":"))
        raw = raw.replace("&", "\\u0026").replace("<", "\\u003c").replace(">", "\\u003e")
        raw = raw.replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")
        resource = "saw-cc-" + hashlib.sha256(raw.encode()).hexdigest()[:56]
        if binding["uri"] != f"kbs:///default/{resource}/value":
            raise ConfidentialError("credential does not match the owner and registration bridge resource")
        result[(binding["secret"], binding["key"], binding["type"])] = {
            "uri": binding["uri"], "revision": conf["initdataSHA256"]}
    return result


def _verify_azure_initdata(data, parse_toml):
    files = data["data"]
    if (data.get("version") != "0.1.0" or not isinstance(files, dict)
            or set(files) != {"aa.toml", "cdh.toml", "policy.rego"}
            or any(not isinstance(content, str) or not content.strip() for content in files.values())):
        raise ValueError()
    aa = parse_toml(files["aa.toml"])
    cdh = parse_toml(files["cdh.toml"])
    kbs = aa["token_configs"]["kbs"]
    origin, ca = kbs["url"], kbs["cert"]
    if not isinstance(origin, str) or not isinstance(ca, str):
        raise ValueError()
    url = urlsplit(origin)
    if (url.scheme != "https" or not url.hostname or url.username is not None or url.password is not None
            or url.path not in ("", "/") or url.query or url.fragment or url.port not in (None, 443)
            or aa != {"token_configs": {"coco_as": {"url": origin}, "kbs": {"url": origin, "cert": ca}}}
            or cdh != {"socket": "unix:///run/confidential-containers/cdh.sock", "credentials": [],
                       "kbc": {"name": "cc_kbc", "url": origin, "kbs_cert": ca}}
            or not re.fullmatch(r"\s*(?:-----BEGIN CERTIFICATE-----[^-]+-----END CERTIFICATE-----\s*)+", ca)):
        raise ValueError()
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_verify_locations(cadata=ca)


def verify_launches(conf, launches, targets, owner, *, endpoint=None):
    """Compare the measured launch bytes with the enrollment approval."""
    try:
        import tomllib
    except ImportError:
        raise ConfidentialError("measured launch validation requires Python 3.11 or later") from None
    if not isinstance(launches, dict) or not launches or set(launches) != set(targets):
        raise ConfidentialError("every supervisor slot needs an explicit launch approval")
    envs = {"nvidia": "NVIDIA_API_KEY", "openai": "OPENAI_API_KEY",
            "custom-inference": "CUSTOM_INFERENCE_API_KEY"}
    if not isinstance(conf.get("bindings"), list) or len(conf["bindings"]) != 1:
        raise ConfidentialError("a single confidential binding is required")
    binding, = conf["bindings"]
    for launch in launches.values():
        if (not isinstance(launch, dict) or set(launch) != {"image", "init_data", "bootstrap_json"}
                or not all(isinstance(value, str) for value in launch.values())
                or not re.fullmatch(r"[^\s@]+@sha256:[a-f0-9]{64}", launch["image"])
                or len(launch["init_data"]) > 256 * 1024 or len(launch["bootstrap_json"]) > 64 * 1024):
            raise ConfidentialError("invalid supervisor launch approval")
        try:
            compressed = base64.b64decode(launch["init_data"], validate=True)
            with gzip.GzipFile(fileobj=io.BytesIO(compressed)) as stream:
                raw = stream.read(2 * 1024 * 1024 + 1)
            if len(raw) > 2 * 1024 * 1024 or hashlib.sha256(raw).hexdigest() != conf["initdataSHA256"]:
                raise ValueError()
            data = tomllib.loads(raw.decode())
            if data["algorithm"] != "sha256" or not data["data"]["policy.rego"]:
                raise ValueError()
            if conf["hardware"] == "azure-peerpods":
                _verify_azure_initdata(data, tomllib.loads)
            bootstrap = json.loads(launch["bootstrap_json"])
            native = bootstrap["nativeCredentials"]
            slot = native["bindings"][envs[binding["type"]]]
            if (bootstrap["schemaVersion"] != 2 or native["schemaVersion"] != 2
                    or native["owner"] != owner or native["registration"] != conf["registrationID"]
                    or len(native["bindings"]) != 1 or slot["valueFormat"] != "raw"
                    or slot["resource"] != binding["uri"].removeprefix("kbs:///")
                    or slot["key"] != binding["key"]):
                raise ValueError()
            if endpoint is not None:
                url = urlsplit(endpoint)
                if (url.scheme != "https" or not url.hostname or url.username is not None
                        or url.password is not None or url.query or url.fragment or url.port not in (None, 443)
                        or not slot["endpoints"] or any((item["host"], item["port"]) != (url.hostname, 443)
                                                        for item in slot["endpoints"])):
                    raise ValueError()
        except (ValueError, KeyError, TypeError, AttributeError, OSError, EOFError, zlib.error):
            raise ConfidentialError("supervisor launch bytes do not match the registration approval") from None


def boolean(value, field):
    if type(value) is bool:
        return value
    if value in ("true", "false"):
        return value == "true"
    raise ConfidentialError(f"{field} must be true or false")


def settings(values, environment):
    try:
        conf = ((values or {}).get("global") or {}).get("confidential") or {}
        if not isinstance(conf, dict):
            raise AttributeError()
    except AttributeError:
        raise ConfidentialError("global.confidential must be an object") from None
    enabled = boolean(environment.get("INSTALL_WITH_TRUSTEE") or conf.get("enabled", False),
                      "INSTALL_WITH_TRUSTEE")
    hardware = environment.get("CONFIDENTIAL_HARDWARE") or conf.get("hardware", "")
    airgap = boolean(environment.get("CONFIDENTIAL_AIRGAP") or conf.get("airgap", False),
                     "CONFIDENTIAL_AIRGAP")
    if not isinstance(hardware, str) or hardware and hardware not in PROFILES:
        raise ConfidentialError("CONFIDENTIAL_HARDWARE must be amd-snp, intel-tdx or azure-peerpods")
    if enabled and not hardware:
        raise ConfidentialError("confidential setup requires an explicit hardware selector")
    return {"enabled": enabled, "hardware": hardware, "airgap": airgap}


def platform(config, version, nodes, runtimes=(), *, ready=False):
    if not config["enabled"]:
        return {"enabled": False}
    hardware = config["hardware"]
    match = re.fullmatch(r"(\d+)\.(\d+)\.\d+(?:[-+].*)?", version or "")
    if not match or tuple(map(int, match.groups())) < (4, 22):
        raise ConfidentialError("confidential setup requires OpenShift 4.22 or later; do not upgrade a managed cluster without its owner's approval")
    candidates = []
    for node in nodes:
        meta, spec, state = node.get("metadata", {}), node.get("spec", {}), node.get("status", {})
        if meta.get("deletionTimestamp") or spec.get("unschedulable"):
            continue
        if state.get("nodeInfo", {}).get("architecture") != "amd64":
            continue
        if not any(c.get("type") == "Ready" and c.get("status") == "True"
                   for c in state.get("conditions", [])):
            continue
        labels = meta.get("labels", {})
        if hardware in {"amd-snp", "intel-tdx"}:
            vendor = labels.get("feature.node.kubernetes.io/cpu-model.vendor_id")
            if vendor and vendor != ("AMD" if hardware == "amd-snp" else "Intel"):
                continue
            if ready:
                feature = ("amd.feature.node.kubernetes.io/snp" if hardware == "amd-snp"
                           else "intel.feature.node.kubernetes.io/tdx")
                if labels.get(feature) != "true":
                    continue
        candidates.append(meta["name"])
    if not candidates:
        raise ConfidentialError("no Ready amd64 nodes match the selected confidential CPU profile")
    runtime = PROFILES[hardware]
    if ready:
        selected = [r for r in runtimes if r.get("metadata", {}).get("name") == runtime
                    and not r["metadata"].get("deletionTimestamp")]
        if len(selected) != 1 or selected[0].get("handler") not in HANDLERS[hardware]:
            raise ConfidentialError("the selected confidential RuntimeClass is not available")
    return {"enabled": True, "hardware": hardware, "airgap": config["airgap"],
            "runtimeClass": runtime, "candidateNodes": sorted(candidates),
            "attestationQualified": False}
