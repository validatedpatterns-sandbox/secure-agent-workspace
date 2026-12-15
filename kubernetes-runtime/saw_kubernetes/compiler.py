"""Translate a deliberately small SAW profile subset to pinned OpenShell RPCs.

Only the administrator binding file may select PVCs/resources/RuntimeClasses.
No API calls, secret reads or mutations happen during compilation.
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import re
import uuid
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit

from .core import shared
from . import harness

SOURCE_REVISION = "305c8b3d7bbdb97a6f2f7264c3ad43b0087c307f"
OWNER = "saw.redhat.com/runtime-owner"
REVISION = "saw.redhat.com/desired-sha256"
MANAGED = "saw.redhat.com/managed-by"
NAME = re.compile(r"[a-z0-9](?:[-a-z0-9]*[a-z0-9])?\Z")
IMAGE = re.compile(r"[^\s@]+@sha256:[0-9a-f]{64}\Z")
QUANTITY = re.compile(r"([1-9][0-9]*)(m|Ki|Mi|Gi|Ti)?\Z")
QUANTITY_MILLI_SCALE = {None: 1000, "m": 1, "Ki": 1000 * 1024, "Mi": 1000 * 1024**2,
                        "Gi": 1000 * 1024**3, "Ti": 1000 * 1024**4}
AGENT_RESOURCES = {
    "requests": {"cpu": "500m", "memory": "1Gi"},
    "limits": {"cpu": "2", "memory": "4Gi"},
}


SAFE_FAILURE_REASONS = frozenset({
    "ProfileRejected", "InvalidPlan", "PlacementRejected", "IdentityConflict",
    "InvalidIntent", "StaleIntent", "ReconcilerStateRejected", "GatewayMismatch",
    "ProviderProfileMismatch", "ProviderRefreshFailed",
    "WorkspaceRejected", "ProviderRejected", "SandboxRejected",
    "SandboxStateMismatch", "SandboxDrift", "ReenrollRequired",
})


class ContractError(ValueError):
    """An input is invalid or requires an unimplemented capability.

    ``safe_reason`` is an optional, fixed code for status reporting. Exception
    text can contain private values, so callers must never publish it.
    """

    def __init__(self, message, *, safe_reason=None):
        super().__init__(message)
        self.safe_reason = (safe_reason if isinstance(safe_reason, str)
                            and safe_reason in SAFE_FAILURE_REASONS else None)


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def request_id(owner, operation, value):
    return str(uuid.uuid5(uuid.UUID(owner), operation + ":" + digest(value)))


def mapping(value, allowed, required, where):
    if not isinstance(value, dict) or not all(isinstance(k, str) for k in value):
        raise ContractError(f"{where} must be an object")
    if set(value) - set(allowed) or set(required) - set(value):
        raise ContractError(f"{where} has unknown or missing fields")
    return value


def name(value, where, max_length=19):
    if not isinstance(value, str) or len(value) > max_length or not NAME.fullmatch(value):
        raise ContractError(f"{where} must be a DNS label of at most {max_length} characters")
    return value


def _claim(binding, workspace, mount_path, volume_name):
    mapping(binding, {"claimName", "uid", "readOnly"}, {"claimName", "uid", "readOnly"}, "PVC binding")
    # Intentionally stricter than Kubernetes subdomains for this first adapter.
    name(binding["claimName"], "claimName", 63)
    if not isinstance(binding["uid"], str) or not binding["uid"]:
        raise ContractError("PVC binding requires its observed UID")
    if type(binding["readOnly"]) is not bool:
        raise ContractError("PVC readOnly must be explicit boolean")
    volume = {"name": volume_name, "persistent_volume_claim": {
        "claim_name": binding["claimName"], "read_only": binding["readOnly"]}}
    mount = {"name": volume_name, "mount_path": mount_path, "read_only": binding["readOnly"]}
    reference = {"workspace": workspace, "name": binding["claimName"], "uid": binding["uid"]}
    return volume, mount, reference


def _quantity_in_milli_units(value):
    quantity = QUANTITY.fullmatch(value) if isinstance(value, str) else None
    if not quantity:
        raise ContractError("resource quantities must be positive supported quantity strings")
    digits, unit = quantity.groups()
    if len(digits) > 19:
        raise ContractError("resource quantity exceeds the supported range")
    amount = int(digits) * QUANTITY_MILLI_SCALE[unit]
    if amount > (2**63 - 1) * 1000:
        raise ContractError("resource quantity exceeds the supported range")
    return amount


def _agent_resources(configured):
    mapping(configured, {"requests", "limits"}, set(), "resources")
    effective = {}
    amounts = {}
    for group, defaults in AGENT_RESOURCES.items():
        overrides = mapping(configured.get(group, {}), {"cpu", "memory", "ephemeral-storage"},
                            set(), "resource quantities")
        effective[group] = defaults | overrides
        amounts[group] = {key: _quantity_in_milli_units(value)
                          for key, value in effective[group].items()}
    for key, request in amounts["requests"].items():
        limit = amounts["limits"].get(key)
        if limit is not None and request > limit:
            raise ContractError(f"{key} request exceeds its limit")
    return effective


def _storage(binding, workspace):
    mapping(binding, {"workspace", "mounts", "resources", "browser", "toolGate"}, {"workspace"}, "sandbox binding")
    volume, mount, reference = _claim(binding["workspace"], workspace, "/sandbox/workspace", "saw-workspace")
    if reference["name"].startswith(("saw-gate-", "saw-audit-")):
        raise ContractError("reserved tool PVC cannot be used as a workspace")
    if binding["workspace"]["readOnly"]:
        raise ContractError("/sandbox/workspace must be writable")
    volumes, mounts, refs = [volume], [mount], [reference]
    if "toolGate" in binding:
        gate = binding["toolGate"]
        mapping(gate, {"trusted", "audit", "ownerLogin", "receiptKey", "localAudit", "modelSelector", "harness"}, {"trusted", "audit", "ownerLogin"}, "toolGate")
        name(gate["ownerLogin"], "toolGate ownerLogin", 63)
        # localAudit: the gate appends a best-effort log to its own audit volume.
        # Otherwise that volume is an exchange with the receipt writer (or, in old
        # plans, a sealed append-only file). Either way the governance extension
        # admits only its log/ subtree; the kubelet creates it group-writable.
        if "localAudit" in gate and (gate["localAudit"] is not True or "receiptKey" in gate):
            raise ContractError("localAudit is true, and only without a receipt key")
        for field, volume_name, path, readonly in [
            ("trusted", "saw-gate", "/sandbox/.saw/trusted", True),
            ("audit", "saw-audit", "/sandbox/.saw/audit", False),
        ]:
            volume, mount, reference = _claim(gate[field], workspace, path, volume_name)
            if not reference["name"].startswith(volume_name + "-") or mount["read_only"] != readonly:
                raise ContractError(f"{field} requires the reserved claim prefix and mount mode")
            mount["sub_path"] = "bundle" if readonly else "log"
            volumes.append(volume)
            mounts.append(mount)
            refs.append(reference)
    extra = binding.get("mounts", [])
    if not isinstance(extra, list) or len(extra) > 16:
        raise ContractError("mounts must be a list of at most 16 additional PVCs")
    for i, item in enumerate(extra):
        mapping(item, {"claimName", "uid", "readOnly", "mountPath"},
                {"claimName", "uid", "readOnly", "mountPath"}, "mount")
        path = item["mountPath"]
        # The driver reserves /sandbox itself. Mount the retained workspace below it. Additional data may
        # only mount under /data, never over trusted/runtime/configuration trees.
        if not isinstance(path, str) or not (path == "/data" or path.startswith("/data/")):
            raise ContractError("additional mounts must be at /data or below it")
        if str(PurePosixPath(path)) != path or ".." in PurePosixPath(path).parts or any(ord(c) < 32 for c in path):
            raise ContractError("mountPath must be normalized")
        for existing in mounts:
            other = existing["mount_path"]
            if path == other or path.startswith(other + "/") or other.startswith(path + "/"):
                raise ContractError("overlapping mounts are not supported")
        claim = {k: v for k, v in item.items() if k != "mountPath"}
        volume, mount, reference = _claim(claim, workspace, path, f"data-{i}")
        if reference["name"].startswith(("saw-gate-", "saw-audit-")):
            raise ContractError("reserved tool PVC cannot be used as a data mount")
        if any(r["name"] == reference["name"] for r in refs):
            raise ContractError("one PVC cannot be attached through multiple bindings")
        volumes.append(volume); mounts.append(mount); refs.append(reference)
    resources = _agent_resources(binding.get("resources", {}))
    return {"volumes": volumes, "containers": {"agent": {
        "volume_mounts": mounts, "resources": resources}}}, refs


def compile_profile(profile_dir, config):
    """Directory frontend for the same flat ConfigMap compiler used by the controller."""
    root = Path(profile_dir)
    if not root.is_dir() or root.is_symlink():
        raise ContractError("profile path must be a real directory")
    files = {}
    for directory in sorted(root.iterdir()):
        if not directory.is_dir() or directory.is_symlink():
            raise ContractError("profile must contain workspace directories only")
        if "__" in directory.name:
            raise ContractError("workspace directory cannot contain a flat-key separator")
        for path in sorted(directory.iterdir()):
            if path.is_symlink() or not path.is_file():
                raise ContractError("profile documents must be regular files, not symlinks")
            try:
                files[f"profiles__input__{directory.name}__{path.name}"] = path.read_text(encoding="utf-8")
            except (OSError, UnicodeError):
                raise ContractError("cannot read profile document") from None
    return compile_profile_files(files, config)


def _model_settings(info):
    """The model entry's extra fields and the thinking default, as the VM
    installer applies them: an explicit reasoning flag wins; otherwise any
    thinking level but off marks the model as reasoning (with the efforts
    OpenClaw sends as reasoning_effort)."""
    entry = {key: info[key] for key in ("contextWindow", "maxTokens") if key in info}
    thinking = info.get("thinking", "")
    reasoning = info.get("reasoning")
    if reasoning is None and thinking:
        reasoning = thinking != "off"
    if reasoning is not None:
        entry["reasoning"] = reasoning
        if reasoning:
            entry["compat"] = {"supportedReasoningEfforts": list(shared.REASONING_EFFORTS)}
    return entry, thinking


# With a mutable model, the settings read from inputs come from the gate's
# model.json with the model, so an owner's later change (or clearing one)
# reaches OpenClaw on restart. The rules are _model_settings's.
PUBLISHED_SETTINGS_JS = """
if (selection.settings !== undefined &&
    (typeof selection.settings !== 'object' || selection.settings === null || Array.isArray(selection.settings)))
  throw new Error('invalid published model settings');
const published = (() => {
  const settings = Object.assign(@SAW_LITERAL_SETTINGS@, selection.settings ?? {});
  for (const [key, value] of Object.entries(settings)) {
    const ok = key === 'thinking' ? @SAW_THINKING_LEVELS@.includes(value)
      : key === 'reasoning' ? typeof value === 'boolean'
      : (key === 'maxTokens' || key === 'contextWindow') && Number.isSafeInteger(value) && value > 0;
    if (!ok) throw new Error('invalid published model settings');
  }
  const entry = {};
  for (const key of ['contextWindow', 'maxTokens']) if (key in settings) entry[key] = settings[key];
  const thinking = settings.thinking ?? '';
  const reasoning = settings.reasoning ?? (thinking ? thinking !== 'off' : undefined);
  if (reasoning !== undefined) {
    entry.reasoning = reasoning;
    if (reasoning) entry.compat = {supportedReasoningEfforts: @SAW_REASONING_EFFORTS@};
  }
  return {entry, thinking};
})();
"""


def _published_settings_js(literal):
    return (PUBLISHED_SETTINGS_JS
            .replace("@SAW_LITERAL_SETTINGS@", json.dumps(literal, sort_keys=True))
            .replace("@SAW_THINKING_LEVELS@", json.dumps(list(shared.THINKING_LEVELS)))
            .replace("@SAW_REASONING_EFFORTS@", json.dumps(list(shared.REASONING_EFFORTS))))


HOST_AUTOMATIONS_OFF_LINE = "export OPENCLAW_DISABLE_CRON_HOST_EXECUTION=1\n"


def _openclaw_startup(kind, info, host_automations=False, published_settings=False):
    # The env var the agent reads its key's placeholder from: the same table the
    # VM installer uses (custom-inference is the deployment's own profile).
    key_env = ("CUSTOM_INFERENCE_API_KEY" if kind == "custom-inference"
               else shared.PROVIDER_CRED_MAP[kind])
    endpoint = info.get("baseUrl") or shared.NATIVE_BASE_URLS[kind]
    provider_id = shared.openclaw_managed_provider_id(kind)
    timeout = info.get("timeoutSeconds", 0)
    if published_settings:
        # `published` is defined with the published selection (see compile).
        model_entry = "Object.assign({id: model, name: model}, published.entry)"
        defaults = ("if (published.thinking) config.agents.defaults.models = "
                    "{['@SAW_PROVIDER_ID@/' + model]: {params: {thinking: published.thinking}}};\n")
    else:
        entry, thinking = _model_settings(info)
        # Unchanged text when there are no settings, so existing pods keep their command.
        model_entry = ("{id: model, name: model}" if not entry else
                       "Object.assign({id: model, name: model}, " + json.dumps(entry, sort_keys=True) + ")")
        defaults = ("" if not thinking else
                    "config.agents.defaults.models = {['@SAW_PROVIDER_ID@/' + model]: "
                    "{params: {thinking: " + json.dumps(thinking) + "}}};\n")
    script = Path(__file__).with_name("openclaw.sh").read_text()
    if script.count(HOST_AUTOMATIONS_OFF_LINE) != 1:
        raise ContractError("openclaw.sh must set the host-automation kill switch exactly once")
    if host_automations:
        # The profile's allowHostExecutedAutomations: a trusted deployment.
        script = script.replace(HOST_AUTOMATIONS_OFF_LINE,
                                "# Host-executed automations are enabled by this sandbox's profile.\n")
    return (script
            .replace("@SAW_MODEL_ENTRY@", model_entry)
            .replace("@SAW_MODEL_DEFAULTS@\n", defaults)
            .replace("@SAW_PROVIDER_KEY@", json.dumps(provider_id))
            .replace("@SAW_BASE_URL@", json.dumps(endpoint))
            .replace("@SAW_TIMEOUT@", f"timeoutSeconds: {timeout}, " if timeout else "")
            .replace("@SAW_API@", "anthropic-messages" if info["protocol"] == "anthropic" else "openai-completions")
            .replace("@SAW_KEY_ENV@", key_env)
            .replace("@SAW_PROVIDER_ID@", provider_id))


# A keyed custom inference endpoint: HTTPS on port 443, a DNS name, ending /v1
# (the same rule as projection's custom_inference_url). The governance profile
# names the host the key may reach but cannot require TLS, so the runtime
# refuses anything that would send the key in cleartext.
# The home of a generic sandbox: its retained workspace volume.
GENERIC_HOME = "/sandbox/workspace"

# Matches CUSTOM_INFERENCE_URL in the workspace projection (saw-users): DNS
# labels of letters, digits and inner hyphens, at most 63 characters.
_DNS_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
KEYED_CUSTOM_URL = re.compile(
    rf"https://{_DNS_LABEL}(?:\.{_DNS_LABEL})+(?::443)?(?:/[A-Za-z0-9_-]+)*/v1")


def keyed_custom_url(endpoint):
    if not isinstance(endpoint, str) or not KEYED_CUSTOM_URL.fullmatch(endpoint):
        raise ContractError("custom inference endpoint is not approved: a keyed endpoint "
                            "needs an HTTPS base URL on port 443 ending in /v1")
    try:
        ipaddress.ip_address(urlsplit(endpoint).hostname)
    except ValueError:
        return endpoint
    raise ContractError("custom inference endpoint is not approved: a keyed endpoint "
                        "needs a DNS name, not an IP address")


def _compatible_inference(workspace, sandbox, config):
    """Resolve the shared BOM against explicit credential and public-input bindings."""
    provider = shared.select_inference_provider(
        workspace.providers, sandbox.providers,
        inference_ref=(sandbox.inference or {}).get("providerRef"))
    if provider is None or provider.type not in {"openai", "anthropic", "nvidia", "custom-inference"}:
        raise ContractError("agent requires a supported bound inference provider")
    custom = provider.type == "custom-inference"
    protocol = "openai" if custom else shared.PROVIDER_PROTOCOLS[provider.type]
    endpoint = (config.get("customInferenceURL") if custom else
                shared.NATIVE_BASE_URLS.get(provider.type) or shared.PROTOCOL_NATIVE_BASE_URLS[protocol])
    if custom:
        # Custom inference is keyed in container mode (compile refuses a
        # keyless one), so the key's endpoint must be HTTPS:443.
        keyed_custom_url(endpoint)
    inputs = config.get("modelInputs", {})
    credentials = {(b["secret"], b["key"]) for b in config.get("credentialBindings", [])}
    # The optional model settings (thinking, reasoning, maxTokens,
    # contextWindow) this sandbox's profile reads from its inference Secret.
    # Like the model, the runtime takes them from public inputs; absent is "".
    settings = set()
    for name in shared.MODEL_SETTING_KEYS:
        src = (sandbox.inference or {}).get(name)
        ref = src.get("secretKeyRef") if isinstance(src, dict) else None
        if isinstance(ref, dict) and ref.get("name") == provider.credential_secret:
            settings.add(ref.get("key"))
    def read_model(secret, key):
        if secret != provider.credential_secret or (secret, key) in credentials:
            raise ContractError("model input is outside the public inference binding")
        if key in settings:
            return inputs.get(secret + "." + key, "")
        if custom and key == "url":
            return endpoint
        if custom and key != "model":
            raise ContractError("unapproved custom inference input")
        return inputs.get(secret + "." + key, "")
    try:
        if sandbox.inference:
            info = shared.resolve_inference(workspace, sandbox, read_model, lambda *_: None,
                                            forbidden=credentials)
        else:
            info = {"providerRef": provider.name,
                    "protocol": shared.sandbox_protocol(sandbox, provider),
                    "baseUrl": shared.sandbox_endpoint(sandbox, provider),
                    "model": shared.sandbox_model(sandbox, provider), "timeoutSeconds": 0}
    except shared.InstallerError as exc:
        raise ContractError("invalid sandbox inference inputs") from exc
    if (provider.name not in sandbox.providers or info["baseUrl"] not in ("", endpoint)
            or info["protocol"] != protocol or info.get("models")
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,180}", info["model"])):
        raise ContractError("inference inputs differ from the approved endpoint or supported protocol")
    info["baseUrl"] = endpoint
    return provider, info


REFRESH_MATERIAL = ("client_id", "client_secret", "refresh_token")


def compile_profile_files(files, config, gateway_profiles=None):
    """Compile stock SAW ConfigMap data with administrator-approved bindings.

    The shared VM/Kubernetes core owns document parsing, models and semantic
    validation. This adapter adds only backend capabilities, attachment approval
    inputs and the pinned Kubernetes driver envelope. No credentials are read.
    """
    if not isinstance(files, dict) or any(not isinstance(k, str) or not isinstance(v, str)
                                          for k, v in files.items()):
        raise ContractError("profile data must be a mapping of flat file names to YAML text")
    try:
        documents, raw_harness, index = shared.split_bom_files(files)
        bundles = harness.read_bundles(raw_harness, index)
        profiles = shared.parse_profiles(documents, strict=True, document_check=_check_document_capabilities)
        shared.validate_profiles(profiles)
    except shared.InstallerError:
        # Parser errors may contain input snippets. The controller publishes
        # status; do not accidentally turn that into a profile/secret echo.
        raise ContractError("profile documents fail shared SAW schema or semantic validation") from None
    # approvedCredentialFreeProviders is no longer written or used, but stays
    # accepted: enrollments published before it was removed still carry it.
    mapping(config, {"ownerID", "namespace", "namespaceUID", "ownerSubject", "mode",
                     "workloadRuntimeClass", "workloadRuntimeClassUID", "workloadRuntimeClassDigest", "bindings",
                     "approvedCredentialFreeProviders", "gatewayVersion", "retiredSandboxes", "modelInputs", "credentialBindings", "customInferenceURL", "confidential"},
            {"ownerID", "namespace", "namespaceUID", "ownerSubject", "mode", "bindings",
             "gatewayVersion"}, "administrator configuration")
    try:
        owner = str(uuid.UUID(config["ownerID"]))
        if uuid.UUID(owner).int == 0:
            raise ValueError()
    except (ValueError, TypeError, AttributeError):
        raise ContractError("ownerID must be a nonzero UUID") from None
    name(config["namespace"], "namespace", 63)
    for key in ["namespaceUID", "ownerSubject", "gatewayVersion"]:
        if not isinstance(config[key], str) or not config[key].strip():
            raise ContractError(f"{key} must be a nonempty string")
    mode = config["mode"]
    runtime = config.get("workloadRuntimeClass", "")
    runtime_ref = {"name": runtime, "uid": config.get("workloadRuntimeClassUID", "")}
    if mode == "container":
        if any(runtime_ref.values()) or "workloadRuntimeClassDigest" in config:
            raise ContractError("container mode must not select a RuntimeClass")
    elif mode == "kata":
        name(runtime, "workload RuntimeClass", 63)
        try:
            uid = uuid.UUID(runtime_ref["uid"])
            if str(uid) != runtime_ref["uid"] or not uid.int:
                raise ValueError()
        except (ValueError, AttributeError, TypeError):
            raise ContractError("kata requires a reviewed RuntimeClass UID") from None
        sha = config.get("workloadRuntimeClassDigest")
        if not isinstance(sha, str) or not re.fullmatch("[a-f0-9]{64}", sha):
            raise ContractError("kata requires a reviewed RuntimeClass digest")
        runtime_ref["sha256"] = sha
    else:
        raise ContractError("this adapter only accepts container or kata")
    from .confidential import credential_bindings, ConfidentialError
    try:
        confidential = credential_bindings(config)
    except (ConfidentialError, KeyError, TypeError, AttributeError):
        raise ContractError("invalid confidential credential approval") from None
    bindings = config["bindings"]
    if not isinstance(bindings, dict):
        raise ContractError("bindings must be an object")
    workspaces, all_refs, used_bindings = [], [], set()
    for _, workspace in shared.enabled_workspaces(profiles):
        ws_name = name(workspace.name, "workspace")
        providers = []
        for provider in workspace.providers:
            if not provider.enabled:
                continue
            name(provider.name, "provider")
            name(provider.type, "provider type")
            # All semantic checks (references, credentialFree, governed names)
            # live in the common core. OpenShell owns the credential once the
            # reconciler hands it over; the plan only names where it comes from.
            entry = {"metadata": {"name": provider.name, "labels": {
                MANAGED: "kubernetes-runtime", OWNER: owner}}, "type": provider.type}
            if provider.credentials_spec or provider.refresh_strategy not in ("", "oauth2_refresh_token"):
                raise ContractError("provider requires an unported credential/refresh capability or approval")
            if provider.credential_free:
                if provider.type == "custom-inference":
                    raise ContractError("custom inference requires a bound credential")
            else:
                ref = {"secret": provider.credential_secret, "key": provider.credential_secret_key,
                       "type": provider.type}
                if provider.refresh_strategy:
                    ref["refresh"] = provider.refresh_strategy
                if ref not in config.get("credentialBindings", []):
                    raise ContractError("provider credential is not one the site approved")
                if confidential:
                    approved = confidential.get((ref["secret"], ref["key"], ref["type"]))
                    if approved is None or provider.refresh_strategy:
                        raise ContractError("confidential credentials require the approved static KBS binding")
                    entry["confidentialCredentialRef"] = approved
                else:
                    entry["credentialRef"] = {"secret": ref["secret"], "key": ref["key"]}
                if provider.refresh_strategy:
                    # OpenShell refreshes the access token from this material
                    # (in the same Secret) once the reconciler configures it.
                    entry["refresh"] = {"strategy": provider.refresh_strategy, "material": list(REFRESH_MATERIAL)}
            providers.append(entry)
        sandboxes = []
        for sandbox in workspace.sandboxes:
            if not sandbox.enabled:
                continue
            name(sandbox.name, "sandbox")
            if sandbox.gpu_enabled:
                raise ContractError("container workspaces do not support GPU device requests")
            command = ["sh", "-c", "sleep infinity"]
            if sandbox.env or sandbox.model or sandbox.agent != "openclaw":
                raise ContractError("harness/UI/inference/env capability is not yet ported to Kubernetes")
            if sandbox.ui and (sandbox.type not in ("openclaw","nemoclaw") or sandbox.ui != {"route": True}
                               or not bindings.get(f"{ws_name}/{sandbox.name}", {}).get("browser")):
                raise ContractError("UI route capability requires the matching approved OpenClaw browser binding")
            if sandbox.setup:
                # Profile setup: files and scripts the generic sandbox runs
                # before its main command (shared.setup_script, as on VMs).
                problems = (["setup is only for generic sandboxes"] if sandbox.type != "generic"
                            else shared.setup_problems(sandbox.setup))
                if problems:
                    raise ContractError("invalid sandbox setup: " + "; ".join(problems))
                setup_env = {"SAW_WORKSPACE": ws_name, "SAW_SANDBOX": sandbox.name}
                if sandbox.inference:
                    inference_provider, info = _compatible_inference(workspace, sandbox, config)
                    if not any(p["metadata"]["name"] == inference_provider.name and (p.get("credentialRef") or p.get("confidentialCredentialRef"))
                               for p in providers):
                        raise ContractError("setup inference requires an explicitly bound credential")
                    kind = inference_provider.type
                    setup_env.update(
                        SAW_INFERENCE_PROTOCOL=info["protocol"], SAW_INFERENCE_BASE_URL=info["baseUrl"],
                        SAW_INFERENCE_MODEL=info["model"],
                        SAW_INFERENCE_KEY_ENV=("CUSTOM_INFERENCE_API_KEY" if kind == "custom-inference"
                                               else shared.PROVIDER_CRED_MAP.get(kind, "")))
                command = ["sh", "-c", shared.setup_script(sandbox.setup, setup_env, home=GENERIC_HOME)]
            if sandbox.type in ("openclaw", "nemoclaw"):
                inference_provider, info = _compatible_inference(workspace, sandbox, config)
                if not any(p["metadata"]["name"] == inference_provider.name and (p.get("credentialRef") or p.get("confidentialCredentialRef"))
                           for p in providers):
                    raise ContractError("agent requires an explicitly bound inference credential")
                kind = inference_provider.type
                gate_binding = bindings.get(f"{ws_name}/{sandbox.name}", {}).get("toolGate", {})
                # Settings from inputs: with a mutable model they are published with it.
                input_settings = ([k for k in shared.MODEL_SETTING_KEYS
                                   if isinstance((sandbox.inference or {}).get(k), dict)]
                                  if gate_binding.get("modelSelector") is True else [])
                literal_settings = {k: info[k] for k in shared.MODEL_SETTING_KEYS
                                    if k in info and k not in input_settings}
                script = _openclaw_startup(kind, info, sandbox.host_automations, bool(input_settings))
                browser = bindings.get(f"{ws_name}/{sandbox.name}", {}).get("browser")
                extra = ""
                if browser is not None:
                    if "toolGate" not in bindings[f"{ws_name}/{sandbox.name}"]:
                        raise ContractError("browser requires the read-only tool gate for its relay proof")
                    mapping(browser, {"origin", "ownerLogin"}, {"origin", "ownerLogin"}, "browser")
                    origin, login = browser["origin"], browser["ownerLogin"]
                    if (not isinstance(origin, str) or not re.fullmatch(r"https://[a-z0-9.-]+", origin)
                            or not isinstance(login, str) or not NAME.fullmatch(login)):
                        raise ContractError("browser requires an explicit HTTPS origin and owner login")
                    extra = ("const proof = fs.readFileSync('/sandbox/.saw/trusted/relay-proof','ascii');\n"
                             "if (!/^[a-f0-9]{64}$/.test(proof)) throw new Error('invalid browser relay proof');\n"
                             "config.gateway.trustedProxies = ['127.0.0.1/32','::1/128'];\n"
                             "config.gateway.controlUi = {allowedOrigins:[" + json.dumps(origin) + "]};\n"
                             "config.gateway.auth = {mode:'trusted-proxy',password:config.gateway.auth.token,"
                             "trustedProxy:{userHeader:'x-saw-relay-identity',allowUsers:[" + json.dumps(config["ownerSubject"]) + " + '.' + proof],"
                             "allowLoopback:true,deviceAutoApprove:{enabled:true,scopes:['operator.read','operator.write']}}};\n")
                script = script.replace("@SAW_BROWSER_CONFIG@\n", extra)
                command = ["sh", "-ec", script, "saw-openclaw", info["model"]]
            elif sandbox.type != "generic" or (sandbox.inference and not sandbox.setup):
                # A generic sandbox's inference settings reach it only through setup.
                raise ContractError("agent or inference capability is not yet ported to Kubernetes")
            if not IMAGE.fullmatch(sandbox.image):
                raise ContractError("sandbox image must be pinned by sha256 digest")
            references = sandbox.providers
            if len(set(references)) != len(references):
                raise ContractError("sandbox provider references must be unique")
            key = f"{ws_name}/{sandbox.name}"
            if key not in bindings:
                raise ContractError(f"{key} requires an administrator-approved retained workspace PVC")
            used_bindings.add(key)
            if sandbox.type not in ("openclaw", "nemoclaw") and "browser" in bindings[key]:
                raise ContractError("browser settings require an OpenClaw sandbox")
            driver, refs = _storage(bindings[key], ws_name)
            all_refs.extend(refs)
            if "toolGate" in bindings[key]:
                if sandbox.type not in ("openclaw", "nemoclaw"):
                    raise ContractError("toolGate requires an OpenClaw sandbox")
                login = bindings[key]["toolGate"]["ownerLogin"]
                if browser and login != browser["ownerLogin"]:
                    raise ContractError("browser and tool gate owners must match")
                identity = shared.tool_gate_identity(login, config["ownerSubject"], ws_name, sandbox.name)
                assets = Path(shared.__file__).parent
                receipt_key = bindings[key]["toolGate"].get("receiptKey")
                local_audit = bindings[key]["toolGate"].get("localAudit") is True
                try:
                    enrolled = harness.binding_for(sandbox, bundles)
                    rules = harness.tool_rules(bundles[enrolled["name"]] if enrolled else None)
                    _, _, gate_digest, _ = shared.tool_gate_bundle(assets, identity, receipt_key, rules)
                except shared.InstallerError as exc:
                    raise ContractError(str(exc)) from exc
                script = Path(__file__).with_name("tool_gate_preflight.js").read_text()
                if bindings[key]["toolGate"].get("modelSelector") is True:
                    if not receipt_key:
                        raise ContractError("mutable model requires a trusted gate")
                    # The shared model resolver validates the original choice.
                    # The command is stable across an owner's later selections.
                    command[-1] = "model-from-gate"
                    command[2] = command[2].replace("const model = process.argv[2];", """
const selection = JSON.parse(fs.readFileSync('/sandbox/.saw/trusted/model.json','utf8'));
if (!Number.isSafeInteger(selection.generation) || selection.generation < 1 ||
    typeof selection.model !== 'string' || !/^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$/.test(selection.model))
  throw new Error('invalid published model');
const model = selection.model;
""" + (_published_settings_js(literal_settings) if input_settings else ""))
                    if kind in {"custom-inference", "nvidia"}:
                        command[2] = command[2].replace("[A-Za-z0-9._-]{0,99}", r"[A-Za-z0-9._\/-]{0,99}")
                    script = script.replace("for (const path of treeFiles(root).sort()) {",
                        "for (const path of treeFiles(root).sort()) {\n  if (path === root + '/model.json') continue;")
                if browser:
                    script = script.replace("for (const path of treeFiles(root).sort()) {",
                        "for (const path of treeFiles(root).sort()) {\n  if (path === root + '/relay-proof') continue;")
                if receipt_key or local_audit:
                    # Keep the VM-style file preflight for previously published plans.
                    script = script[:script.index("if (!fs.lstatSync(audit)")] + ("""
// Best-effort audit: the plugin appends each tool decision here, as in VM mode.
fs.closeSync(fs.openSync(audit, O_WRONLY | O_APPEND | fs.constants.O_CREAT | O_NOFOLLOW, 0o600));
if (!fs.lstatSync(audit).isFile()) throw new Error('audit trail must be a regular file');
""" if local_audit else "") + """
config.plugins = {allow:['saw-tool-gate'],load:{paths:[root+'/plugin']},
                  entries:{'saw-tool-gate':{enabled:true}}};
config.tools = {allow:['read','write','exec']};
"""
                    command[2] = command[2].replace("exec openclaw gateway", """openclaw plugins list --json > "$TMPDIR/saw-plugins.json"
node -e 'const p=JSON.parse(require("fs").readFileSync(process.argv[1])).plugins.find(x=>x.id==="saw-tool-gate");if(!p?.enabled||p.status!=="loaded"||p.rootDir!=="/sandbox/.saw/trusted/plugin")process.exit(1)' "$TMPDIR/saw-plugins.json"
exec openclaw gateway""")
                    if browser:
                        command[2] = command[2].replace("scopes:['operator.read','operator.write']",
                            "scopes:['operator.read','operator.write','operator.approvals']")
                command[2] = command[2].replace("const target = process.env.OPENCLAW_CONFIG_PATH;",
                    script.replace("@SAW_GATE_DIGEST@", gate_digest) + "\nconst target = process.env.OPENCLAW_CONFIG_PATH;")
            gate = bindings[key].get("toolGate", {})
            try:
                expected_harness = harness.binding_for(sandbox, bundles)
                if expected_harness != gate.get("harness"):
                    raise ContractError("sandbox harness differs from its enrolled binding")
                if expected_harness:
                    if not (gate.get("receiptKey") or gate.get("localAudit")) or sandbox.type not in ("openclaw", "nemoclaw"):
                        raise ContractError("harness requires an enrolled agent and its tool gate")
                    provider_types = {p.type for p in workspace.providers if p.enabled and p.name in sandbox.providers}
                    # The providers the gateway serves, as in VM mode; enrollment has
                    # no gateway yet and leaves this check to the controller.
                    catalog = (None if gateway_profiles is None else
                               {t: gateway_profiles[t] for t in provider_types if t in gateway_profiles})
                    harness.configure(command, driver, bundles[expected_harness["name"]], workspace, sandbox, catalog)
            except shared.InstallerError as exc:
                raise ContractError(str(exc)) from exc
            spec = {"template": {"image": sandbox.image, "driver_config": {"kubernetes": driver}},
                    "providers": sorted(references), "command": command, "tty": False}
            # The boundary binary runs before the main command and inherits the
            # image's TMPDIR (where it creates its Landlock probe). OpenShift
            # assigns a distinct UID per namespace, which cannot write an
            # image's own TMPDIR, so every sandbox type gets /tmp.
            spec["template"]["environment"] = {"TMPDIR": "/tmp"}
            if sandbox.type == "generic":
                # The image's /sandbox belongs to the image's user, not the
                # namespace UID, and OpenShell reserves /sandbox for its own
                # workspace volume. A generic sandbox's home is therefore the
                # retained workspace volume: interactive and exec sessions take
                # HOME from this environment; the setup script exports it too
                # (the supervisor sets HOME=/sandbox for the main command).
                spec["template"]["environment"]["HOME"] = GENERIC_HOME
            sandboxes.append({"name": sandbox.name, "spec": spec, "annotations": {REVISION: digest(spec)},
                              "labels": {MANAGED: "kubernetes-runtime", OWNER: owner}})
        workspaces.append({"name": ws_name, "providers": sorted(providers, key=lambda p: p["metadata"]["name"]),
                           "sandboxes": sorted(sandboxes, key=lambda s: s["name"])})
    if not workspaces or not any(w["sandboxes"] for w in workspaces):
        raise ContractError("profile must contain at least one enabled generic sandbox")
    if set(bindings) != used_bindings:
        raise ContractError("unused administrator bindings must be removed")
    claims = [r["name"] for r in all_refs]
    if len(claims) != len(set(claims)):
        raise ContractError("sharing retained claims between sandboxes is not supported")
    plan = {"schemaVersion": 1, "sourceRevision": SOURCE_REVISION, "ownerID": owner,
            "namespace": config["namespace"], "namespaceUID": config["namespaceUID"],
            "ownerSubject": config["ownerSubject"], "mode": mode, "gatewayVersion": config["gatewayVersion"],
            "requestedPlacement": {"supervisor": "container", "workload": mode},
            "runtimeClass": runtime_ref,
            "claims": sorted(all_refs, key=lambda r: (r["workspace"], r["name"])),
            "workspaces": sorted(workspaces, key=lambda w: w["name"])}
    if any(p["type"] == "custom-inference" for w in workspaces for p in w["providers"]):
        plan["customInferenceURL"] = config["customInferenceURL"]
    if confidential:
        plan["confidential"] = config["confidential"]
        plan["requestedPlacement"]["supervisor"] = "confidential"
    retired = config.get("retiredSandboxes", {})
    if not isinstance(retired, dict):
        raise ContractError("retiredSandboxes must map workspace/sandbox names to retained IDs")
    for target, identifier in retired.items():
        if (not isinstance(target, str) or target.count("/") != 1 or target in used_bindings
                or not all(NAME.fullmatch(part) for part in target.split("/"))):
            raise ContractError("retired sandbox must be a distinct, named former workload")
        try:
            if str(uuid.UUID(identifier)) != identifier:
                raise ValueError()
        except (ValueError, TypeError, AttributeError):
            raise ContractError("retired sandbox requires its recorded UUID") from None
    if retired:
        plan["retiredSandboxes"] = dict(retired)
    return {**plan, "revision": digest(plan)}


def _check_document_capabilities(document, kind):
    # These fields belong to SAW's common language but are consumed by the VM
    # chart, not its normalized installer models. Reject before normalization
    # so the Kubernetes path cannot silently drop UI/harness requirements.
    if kind == "Sandboxes":
        for entry in document.get("spec", {}).get("sandboxes", []):
            if entry.get("enabled", True) and entry.get("harnessRequired") and not entry.get("harnessRef"):
                raise ContractError("required harness capability has no harnessRef")
