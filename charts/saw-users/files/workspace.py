"""Common workspace projection used by installation and portal adapters.

Inputs are operator configuration, a BOM catalog and an immutable public
installation binding. Callers own authentication, credential storage, reads and
resource application. This module never discovers or changes cluster state.
"""
import hashlib
import ipaddress
import json
import re
import urllib.parse
import urllib.error


class WorkspaceError(ValueError):
    """Invalid workspace configuration or immutable publication."""


SAFE_FAILURE_REASONS = frozenset({
    "ProfileRejected", "InvalidPlan", "PlacementRejected", "IdentityConflict",
    "InvalidIntent", "StaleIntent", "ReconcilerStateRejected", "GatewayMismatch",
    "ProviderProfileMismatch", "ProviderRefreshFailed", "WorkspaceRejected", "ProviderRejected",
    "SandboxRejected", "SandboxStateMismatch", "SandboxDrift", "CoreRejected",
    "CoreFailure", "ReenrollRequired",
})
SAFE_RPC_CODES = frozenset({
    "NOT_FOUND", "ALREADY_EXISTS", "UNAVAILABLE", "DEADLINE_EXCEEDED", "ABORTED",
    "RESOURCE_EXHAUSTED", "PERMISSION_DENIED", "UNAUTHENTICATED", "INVALID_ARGUMENT",
    "FAILED_PRECONDITION", "UNKNOWN",
})


def enabled_catalog_sandboxes(profile):
    for workspace in profile.get("workspaces", []):
        if workspace.get("enabled"):
            for sandbox in workspace.get("sandboxes", []):
                if sandbox.get("enabled"):
                    yield workspace["name"], sandbox


# Sandbox types with the OpenClaw tool gate. Only these can take a model
# change at run time: the gate publishes it (/sandbox/.saw/trusted/model.json)
# without changing the compiled plan. A generic sandbox has no gate, and its
# model is part of its compiled setup command.
GATED_TYPES = ("openclaw", "nemoclaw")


def model_lifecycle_supported(profile):
    """False when an enabled generic sandbox reads a model input: its model is
    fixed for the registration (a change needs a new registration)."""
    return not any(sb.get("modelInput") and sb.get("type") not in GATED_TYPES
                   for _, sb in enabled_catalog_sandboxes(profile))


def validate_model_audit(site, lifecycle, profile):
    """Reject mutable models without a receipt-backed gate before enrollment."""
    if lifecycle and not model_lifecycle_supported(profile):
        raise WorkspaceError("this profile's generic sandbox takes its model at registration: "
                             "omit lifecycleVersion (a model change needs a new registration)")
    if (lifecycle and site.get("auditReceipts") is not True
            and any(sb.get("modelInput") for _, sb in enabled_catalog_sandboxes(profile))):
        raise WorkspaceError("model selection requires auditReceipts=true")


def sandbox_targets(user, registration, profile, *, model_lifecycle=False):
    """Expand the shared BOM catalog into isolated Kubernetes attachments."""
    enabled = list(enabled_catalog_sandboxes(profile))
    targets = {}
    for workspace, sb in enabled:
        key = workspace + "/" + sb["name"]
        suffix = hashlib.sha256((registration+"/"+key).encode()).hexdigest()[:16]
        single = len(enabled)==1
        targets[key] = dict(workspace=workspace, sandbox=sb["name"], ui=bool(sb.get("uiRoute")),
                            image=sb.get("image", ""), base=user if single else user+"-"+suffix[:8],
                            relayID=registration if single else suffix,
                            subjectMap="saw-portal-relay-subject" if single else "saw-portal-relay-"+suffix)
        if model_lifecycle and sb.get("modelInput") and sb.get("type") in GATED_TYPES:
            targets[key]["modelInput"] = sb["modelInput"]
            # The gate Job publishes these settings with the model, so a
            # later change reaches OpenClaw on restart.
            if sb.get("modelSettingInputs"):
                targets[key]["modelSettingInputs"] = sb["modelSettingInputs"]
        if sb.get("type") not in GATED_TYPES:
            # A generic sandbox has no OpenClaw tool hook: it gets no gate
            # binding (its boundary is its providers' network policy).
            targets[key]["toolGate"] = False
    return targets


def public_model_inputs(profile, secrets):
    """Only catalog-declared, noncredential model selectors can enter public intent."""
    values = {}
    confidential = {secrets.get(name, {}).get(field["key"])
                    for name, entry in profile.get("secrets", {}).items()
                    for field in entry["fields"] if field["kind"] == "secret"}
    custom_models = {sb.get("modelInput") for _, sb in enabled_catalog_sandboxes(profile) if sb.get("endpointInput")}
    for key in {sb["modelInput"] for _, sb in enabled_catalog_sandboxes(profile) if sb.get("modelInput")}:
        secret, field = key.split(".",1)
        definition = next((f for f in profile["secrets"][secret]["fields"]
                           if f["key"] == field and f["kind"] == "text"), None)
        if definition is None:
            raise WorkspaceError("invalid public model selector")
        value = secrets.get(secret, {}).get(field)
        if value is None or value == "":
            continue
        if not isinstance(value, str) or value in confidential:
            raise WorkspaceError("invalid public model selector")
        # Official NVIDIA endpoints use nvidia/<model> for native model IDs.
        nvidia_model = ("nvidia" in secret_providers(profile["secrets"][secret])
                        and re.fullmatch(r"nvidia/[A-Za-z0-9][A-Za-z0-9._-]{0,92}", value))
        qualified = key in custom_models or value == definition.get("default")
        spelling = r"[A-Za-z0-9][A-Za-z0-9._/-]{0,99}" if qualified else r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}"
        if not (nvidia_model or re.fullmatch(spelling, value)):
            raise WorkspaceError("invalid public model selector")
        values[key] = value
    # Optional model settings (thinking, reasoning, maxTokens, contextWindow):
    # public, noncredential text fields of the same Secret. The runtime
    # validates them again when it compiles the workspace.
    for _, sb in enabled_catalog_sandboxes(profile):
        for setting, key in (sb.get("modelSettingInputs") or {}).items():
            secret, field = key.split(".", 1)
            definition = next((f for f in profile["secrets"].get(secret, {}).get("fields", [])
                               if f["key"] == field and f["kind"] == "text"), None)
            pattern = MODEL_SETTING_PATTERNS.get(setting)
            if definition is None or pattern is None:
                raise WorkspaceError("invalid model setting input")
            value = secrets.get(secret, {}).get(field)
            if value is None or value == "":
                continue
            if not isinstance(value, str) or value in confidential or not re.fullmatch(pattern, value.strip()):
                raise WorkspaceError(f"invalid {setting} for {key}")
            values[key] = value.strip()
    return values


MODEL_SETTING_PATTERNS = {
    "thinking": r"(?i)off|minimal|low|medium|high",
    "reasoning": r"(?i)true|false",
    "maxTokens": r"[1-9][0-9]{0,8}",
    "contextWindow": r"[1-9][0-9]{0,8}",
}


# A DNS label: letters, digits and inner hyphens, at most 63 characters.
DNS_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
CUSTOM_INFERENCE_URL = re.compile(
    rf"https://{DNS_LABEL}(?:\.{DNS_LABEL})+(?::443)?(?:/[A-Za-z0-9_-]+)*/v1")


def secret_providers(entry):
    """The providers a catalog Secret entry serves, as a list: `providers`
    (a list, or one name), else the single `provider`; null means none."""
    providers = entry.get("providers")
    if providers is None:
        providers = entry.get("provider")
    if providers is None:
        return []
    return [providers] if isinstance(providers, str) else list(providers)


def custom_inference_url(endpoint):
    """The workspace's own OpenAI-compatible base URL: HTTPS, a DNS name, port 443, ending /v1.

    Which host may receive the API key is not decided here: the custom-inference
    governance profile names it, and the gateway injects the key only for that
    profile's endpoints. The runtime applies this same URL rule again.
    """
    if not isinstance(endpoint, str) or not CUSTOM_INFERENCE_URL.fullmatch(endpoint):
        raise WorkspaceError("custom inference needs an HTTPS base URL ending in /v1")
    try:
        ipaddress.ip_address(urllib.parse.urlsplit(endpoint).hostname)
    except ValueError:
        return endpoint
    raise WorkspaceError("custom inference needs an HTTPS base URL ending in /v1, with a DNS name")


def approved_endpoint(profile, secrets):
    """The endpoint URL the owner entered (public metadata), if the profile takes one."""
    refs = {sb["endpointInput"] for _, sb in enabled_catalog_sandboxes(profile) if sb.get("endpointInput")}
    if not refs:
        return None
    endpoints = set()
    for ref in refs:
        secret, key = ref.split(".", 1)
        fields = profile["secrets"][secret]["fields"]
        if not any(f["key"] == key and f["kind"] == "url" for f in fields):
            raise WorkspaceError("endpoint input must be public URL metadata")
        endpoints.add(secrets.get(secret, {}).get(key, "").rstrip("/"))
    if len(endpoints) != 1:
        raise WorkspaceError("custom inference endpoint inputs disagree")
    return custom_inference_url(endpoints.pop())


CONTROL_NAMESPACE_LABEL = "saw.redhat.com/control-namespace"


def owner_control_namespace(owner):
    return "saw-ctl-" + hashlib.sha256(owner.encode()).hexdigest()[:20]


def control_namespace(owner, registration, recorded=None):
    legacy = "saw-ctl-" + registration
    if recorded is None:
        return legacy
    if recorded not in (legacy, owner_control_namespace(owner)):
        raise WorkspaceError("invalid control namespace")
    return recorded


def enrolled_site(site, ws, read):
    """Only the trusted bootstrap publishes bindings; images, code and endpoints always come from Git."""
    confidential = site.get("confidential")
    if confidential is not None and (not isinstance(confidential, dict)
                                     or confidential.get("registrationID") != ws["registration"]):
        raise WorkspaceError("confidential approval must match the workspace registration")
    a = site.get("automaticEnrollment")
    if not a or not read:
        return site
    reg, install = ws["registration"], ws["installationID"]
    ns = control_namespace(ws["name"], reg, site.get("controlNamespace"))
    def publication(name):
        obj = read(f"/api/v1/namespaces/{ns}/configmaps/{name}")
        if not obj or not obj.get("data"):
            return {}
        meta=obj["metadata"]
        if obj.get("immutable") is not True or meta.get("deletionTimestamp") or meta.get("labels",{}).get("saw.redhat.com/runtime-owner")!=install:
            raise WorkspaceError("invalid registration publication")
        return obj["data"]
    fresh = {k:v for k,v in site.items() if k!="enrollment"}
    data=publication("saw-portal-enrollment")
    if a.get("enabled") is False:
        if data:
            raise WorkspaceError("cannot disable enrollment of a bound workspace; use desiredState")
        return fresh
    auto = a.get("autoApprove") is True
    for key, kind in ((() if auto else (("reference", dict),)) + (("relay", dict), ("revision", str),
                      ("image", str), ("buildNamespace", str))):
        if not isinstance(a.get(key), kind) or not a[key]:
            raise WorkspaceError(f"container site for {ws['name']} requires automaticEnrollment.{key}")
    if not data:
        return fresh
    bound=json.loads(data["binding.json"])
    if set(bound)!={"registration","intent","approved","gatewayCA"} or bound["registration"]!=reg or (not auto and set(bound["approved"])!=set(a["reference"])):
        raise WorkspaceError("invalid published enrollment")
    intent=bound["intent"]
    if intent["bindings"].get("confidential") != confidential:
        raise WorkspaceError("confidential enrollment must match the registration approval")
    if intent["bindings"]["ownerID"]!=install or intent["bindings"]["namespace"]!="saw-"+ws["name"] or intent["bindings"]["ownerSubject"]!=ws["ownerSubject"] or (not auto and intent["profileRef"]["sha256"]!=site.get("selectedDigest",a.get("profileSHA256"))):
        raise WorkspaceError("published intent does not belong to this workspace")
    subjects = {target["subjectMap"]:publication(target["subjectMap"]).get("subject", "")
                for target in site.get("targets",{}).values() if target["ui"]}
    fresh["subjects"] = subjects
    sub=subjects.get("saw-portal-relay-subject","") if site.get("targets") else publication("saw-portal-relay-subject").get("subject","")
    for subject in (*subjects.values(), sub):
        if subject and (not isinstance(subject, str)
                        or not re.fullmatch(r"[a-f0-9]{8}(-[a-f0-9]{4}){3}-[a-f0-9]{12}", subject)
                        or subject == ws["ownerSubject"]):
            raise WorkspaceError("invalid relay subject")
    relay={**a["relay"],"gatewayCA":bound["gatewayCA"],"subject":sub,"workspaceID":""}
    fresh["enrollment"]={**{k:a[k] for k in ("revision","image","buildNamespace")},"registration":reg,"intent":intent,"approved":bound["approved"],"relay":relay}
    return fresh


def previous_child(application, appset, owner):
    """Read only the public values of the child controlled by this ApplicationSet."""
    if not application:
        return None
    meta = application["metadata"]
    if (meta.get("deletionTimestamp") or meta.get("labels", {}).get("openshell.pattern/owner") != owner["name"]
            or not any(ref.get("apiVersion") == "argoproj.io/v1alpha1" and ref.get("kind") == "ApplicationSet"
                       and ref.get("name") == appset and ref.get("controller") is True for ref in meta.get("ownerReferences", []))):
        raise WorkspaceError("cannot verify existing workspace Application ownership")
    source = application["spec"]["source"]
    if source.get("path") != "charts/saw-users":
        raise WorkspaceError("unexpected workspace Application source")
    values = json.loads(source["helm"]["values"])
    users = values["users"]
    if len(users) != 1 or any(users[0].get(k) != owner.get(k) for k in ("name", "installationID", "registration", "ownerSubject")):
        raise WorkspaceError("existing Application belongs to a different registration")
    if not isinstance(values, dict) or values["global"]["targetRevision"] != source["targetRevision"]:
        raise WorkspaceError("existing Application revision does not match its values")
    return values


def validate_runtime_placement(mode, site):
    runtime = site.get("kataRuntimeClass")
    if mode == "kata":
        if (not isinstance(runtime, dict) or set(runtime) != {"name", "uid", "sha256"}
                or not re.fullmatch(r"[a-z0-9](?:[-a-z0-9]{0,61}[a-z0-9])?", str(runtime["name"]))
                or not re.fullmatch(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", str(runtime["uid"]))
                or not re.fullmatch(r"[a-f0-9]{64}", str(runtime["sha256"]))):
            raise WorkspaceError("kata requires a reviewed site RuntimeClass")
    elif runtime is not None:
        raise WorkspaceError("container registration cannot use a Kata approval")


def project_workspace(workspace, defaults, site, catalog, read=None, previous=None):
    try:
        values = _project_workspace(workspace, defaults, site, catalog, read)
        name = workspace["name"]
        projected = values.get("containerSites", {}).get(name, {})
        if previous and projected and site.get("automaticEnrollment"):
            subjects = projected.get("subjects", {})
            incomplete = not projected.get("enrollment") or any(
                target.get("ui") and not subjects.get(target["subjectMap"]) for target in projected["targets"].values())
            if incomplete:
                retained = previous(workspace)
                if retained:
                    old = retained["containerSites"][name]
                    if (old.get("enrollment") and not projected.get("enrollment") or
                            any(sub and not subjects.get(key) for key, sub in old.get("subjects", {}).items())):
                        # Returning the exact existing parameters holds only this child;
                        # omitting it could tell the static ApplicationSet to prune it.
                        return retained
        return values
    except WorkspaceError:
        raise
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        # Inputs include operator configuration and immutable API publications.
        # Do not include arbitrary values (especially JSON bodies) in diagnostics.
        detail = f"missing {exc.args[0]}" if isinstance(exc, KeyError) and exc.args[0] in {
            "subject", "registration", "installationID", "reference", "bindings",
            "binding.json", "profileRef", "sha256", "initialModelInputs"} else "invalid site or publication"
        raise WorkspaceError(f"workspace {workspace.get('name', '?')}: {detail}") from None


def _project_workspace(workspace, defaults, site, catalog, read=None):
    """Project an authenticated registration into common saw-users chart values.

    Entry points resolve the owner, choose a registration and load any public
    enrollment objects. They must not manufacture a successful enrollment.
    Neither RHDH nor a particular Kubernetes client is required here.
    """
    ws = {**workspace, "values": {**workspace.get("values", {})}}
    mode = ws["values"].get("deployment", {}).get("mode", "vm")
    if mode not in {"vm", "container", "kata"}:
        raise WorkspaceError("unsupported workspace deployment mode")
    ws["values"]["deployment"] = {"mode": mode}
    # This map belongs to the operator's installation configuration, never the
    # registration or an owner request. Pin only code in the configured repository.
    revisions = defaults.get("workspaceRevisions", {})
    if not isinstance(revisions, dict) or any(
            not isinstance(name, str) or not re.fullmatch(r"[a-z0-9](?:[-a-z0-9]{0,17}[a-z0-9])?", name)
            or not isinstance(revision, str) or not re.fullmatch(r"[a-f0-9]{40}", revision)
            for name, revision in revisions.items()):
        raise WorkspaceError("workspaceRevisions requires owner names and full Git commit SHAs")
    values = {**{k:v for k,v in defaults.items() if k != "workspaceRevisions"}, "users": [ws]}
    if ws.get("name") in revisions:
        values["global"] = {**defaults.get("global", {}), "targetRevision": revisions[ws["name"]]}
    if mode == "vm":
        return values
    if not isinstance(site, dict) or not site:
        raise WorkspaceError(f"container site is missing for {ws['name']}")
    if ws.get("ownerSubject") != site.get("subject"):
        raise WorkspaceError("container site must bind the resolved owner subject")
    validate_runtime_placement(mode, site)
    automatic = site.get("automaticEnrollment", {})
    selected, *extra = ws.get("profiles", []) or [None]
    foundation = automatic.get("enabled") is False or automatic.get("autoApprove") is True
    if extra or selected not in catalog or not foundation and selected not in automatic.get("approvedProfiles", {}):
        raise WorkspaceError("container requires one approved BOM profile")
    if not ws.get("registration") or not ws.get("installationID"):
        raise WorkspaceError("container requires a registration and installation identity")
    # As the portal does at registration: a dedicated-endpoint profile (such as
    # custom-inference) has no web-search credential unless the entry asks for it.
    if "dedicatedEndpointSecrets" in catalog[selected] and "webSearch" not in ws:
        ws["webSearch"] = {"enabled": False}
    # The runtime compiles the model from public inputs, never from the Secret.
    # The portal reads it from the form; a static entry must name it.
    given = ws.get("initialModelInputs") if ws.get("lifecycleVersion") == 1 else ws.get("modelInputs")
    for _, sandbox in enabled_catalog_sandboxes(catalog[selected]):
        key = sandbox.get("modelInput")
        if not key:
            continue
        secret, field = key.split(".", 1)
        definition = next((f for f in catalog[selected]["secrets"][secret]["fields"] if f["key"] == field), {})
        if definition.get("required") and not definition.get("default") and not (given or {}).get(key):
            raise WorkspaceError(f"{ws['name']}: set modelInputs.{key} (the model this profile requires)")
    overrides = (site.get("profileImageOverrides", {}).get(selected, {})
                 or ws.get("imageOverrides", {}))
    if overrides:
        ws["imageOverrides"] = overrides
    managed = ws.get("lifecycleVersion") == 1
    validate_model_audit(site, managed, catalog[selected])
    site = {**site, "controlNamespace": control_namespace(ws["name"], ws["registration"], ws.get("controlNamespace")),
            "targets": sandbox_targets(ws["name"], ws["registration"], catalog[selected],
                                       model_lifecycle=managed),
            "selectedDigest": automatic.get("approvedProfiles", {}).get(selected, ""),
            "modelInputs": ws.get("modelInputs", {})}
    for target in site["targets"].values():
        target["image"] = overrides.get(target["sandbox"], target["image"])
    boundary = site.get("profileBoundaries", {}).get(selected)
    if boundary:
        # autoApprove sites have no operator-reviewed reference to pin.
        reviewed = {"reference": boundary["reference"]} if "reference" in boundary or \
            automatic.get("autoApprove") is not True else {}
        site = {**site, "automaticEnrollment": {**automatic, **reviewed}}
    # A profile with an endpoint input (custom-inference) uses the owner's own
    # URL: the portal form value, or customInferenceURL in a static entry. The
    # custom-inference governance profile approves its host at run time.
    # A custom-inference provider needs the URL even when no sandbox reads it
    # as an endpoint input (a generic sandbox): its Secret carries the URL
    # and the runtime plan records it.
    if any(sb.get("endpointInput") for _, sb in enabled_catalog_sandboxes(catalog[selected])) or any(
            "custom-inference" in secret_providers(entry)
            for entry in catalog[selected].get("secrets", {}).values()):
        if not ws.get("customInferenceURL"):
            raise WorkspaceError(f"{ws['name']}: set customInferenceURL (the inference server's base URL)")
        site["customInferenceURL"] = custom_inference_url(ws["customInferenceURL"])
    elif ws.get("customInferenceURL"):
        raise WorkspaceError("only a profile with an endpoint input or a custom-inference provider takes customInferenceURL")
    if managed:
        site.update(lifecycleVersion=1, modelInputs=ws["initialModelInputs"],
                    requestedModels=ws.get("modelInputs", {}), desiredState=ws["desiredState"],
                    restartGeneration=ws["restartGeneration"])
    values["containerSites"] = {ws["name"]: enrolled_site(site, ws, read)}
    return values


# Preserve the existing lifecycle API stage IDs across entry points.
STAGE_IDS = ("registered", "apps", "vm", "running", "ready")


def sandbox_ui_links(user, profiles, catalog, domain):
    out = []
    for profile in profiles:
        for workspace, sb in enabled_catalog_sandboxes(catalog.get(profile, {})):
            if sb.get("uiRoute"):
                out.append((f"{sb['name']} UI ({workspace})",
                            f"https://{user}-{workspace}-{sb['name']}-ui.apps.{domain}"))
    return out



def container_status(read_resource, entry, site, argo_ns, domain, ping, catalog=None):
    # Reuse the VM pipeline's wire stage IDs so old RHDH tasks can finish.
    # Only observations and their user-facing names differ.
    user = entry["name"]
    ns = f"saw-{user}"
    reg = entry["registration"]
    rev = entry.get("intentGeneration")
    gen = isinstance(rev, int) and not isinstance(rev, bool) and rev > 0
    app = read_resource(f"/apis/argoproj.io/v1alpha1/namespaces/{argo_ns}/applications/saw-{user}") or {}
    meta = app.get("metadata", {})
    app_ok = meta.get("labels", {}).get("openshell.pattern/owner") == user and not meta.get("deletionTimestamp")
    app_status = app.get("status", {})
    def read(name, field):
        cm = read_resource(f"/api/v1/namespaces/{ns}/configmaps/{name}") or {}
        meta = cm.get("metadata", {})
        labels = meta.get("labels", {})
        if (meta.get("deletionTimestamp") or not reg
                or labels.get("saw.redhat.com/runtime-owner") != entry["installationID"]
                or field == "status.json" and labels.get("saw.redhat.com/managed-by") != "kubernetes-runtime-controller"):
            return {}
        try:
            value = json.loads(cm.get("data", {}).get(field, "{}"))
            return value if isinstance(value, dict) else {}
        except (ValueError, TypeError):
            return {}
    intent = read("saw-runtime-intent", "intent.json") if app_ok else {}
    bound = bool(reg and site and gen and intent.get("generation") == rev
                 and intent.get("bindings", {}).get("ownerSubject") == site["subject"]
                 and intent.get("bindings", {}).get("namespace") == ns
                 and intent.get("bindings", {}).get("mode") == entry.get("values", {}).get("deployment", {}).get("mode", "container")
                 and intent.get("bindings", {}).get("ownerID") == entry["installationID"])
    desired = entry.get("desiredState", "Running")
    bound = bound and intent.get("desiredState") == desired
    st = read("saw-runtime-status", "status.json") if bound else {}
    profile = (read_resource(f"/api/v1/namespaces/{ns}/configmaps/saw-bom-profiles") or {}) if bound else {}
    files = profile.get("data", {})
    def digest(value):
        return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    ref = intent.get("profileRef", {})
    current = (bound and not profile.get("metadata", {}).get("deletionTimestamp")
               and ref.get("name") == "saw-bom-profiles" and bool(ref.get("uid"))
               and ref["uid"] == profile.get("metadata", {}).get("uid") and ref.get("sha256") == digest(files)
               and type(st.get("observedGeneration")) is int and st["observedGeneration"] == rev
               and st.get("inputRevision") == digest({"intent": intent, "files": files}))
    running = current and st.get("phase") == "GenericReady" and intent.get("desiredState") == "Running"
    links = sandbox_ui_links(user, entry.get("profiles", []), catalog, domain) if catalog and entry.get("desiredState") != "Stopped" else []
    profiles = entry.get("profiles", [])
    declared = [sb for p in profiles for _, sb in enabled_catalog_sandboxes(catalog[p])] if (
        catalog and all(p in catalog for p in profiles)) else []
    headless = bool(declared) and all(sb.get("uiRoute") is False for sb in declared)
    ready = bool(running and (headless or (links and domain)) and app_status.get("sync", {}).get("status") == "Synced"
                 and app_status.get("health", {}).get("status") == "Healthy" and all(ping(url) for _,url in links))
    observations = [(True, "Registration recorded"), (app_ok, "Argo application for this owner"),
                    (bound, "Intent for this registration and update"),
                    (running, "Profile sandboxes running"), (ready, "Workspace ready" if headless else "Owner chat routes available")]
    stopped = bool(current and desired == "Stopped" and st.get("phase") == "Stopped")
    if desired == "Stopped":
        observations[-2:] = [(stopped, "OpenShell sandboxes stopped"), (stopped, "Storage retained")]
    phase = "none"
    steps = []
    waiting = False
    for stage, (done, title) in zip(STAGE_IDS, observations):
        state = "waiting" if waiting else "done" if done else "active"
        if state == "done":
            phase = stage
        else:
            waiting = True
        steps.append(dict(id=stage, title=title, detail=title, state=state))
    failed = bool(current and st.get("phase") == "Blocked" or app_ok and app_status.get("operationState", {}).get("phase") in ("Error", "Failed"))
    if failed:
        reason = st.get("reason")
        if isinstance(reason, str) and reason in SAFE_FAILURE_REASONS:
            message = f"Container reconciliation failed ({reason})"
        elif (reason == "CoreRpcRejected" and isinstance(st.get("rpcCode"), str)
              and st["rpcCode"] in SAFE_RPC_CODES):
            message = f"Container reconciliation failed (OpenShell {st['rpcCode']})"
        else:
            message = "Container reconciliation failed"
    else:
        message = next((s["title"] for s in steps if s["state"] == "active"), "Workspace ready")
    if stopped and not failed:
        message = "Workspace stopped"
        phase = "stopped"
    return dict(user=user, deploymentMode=entry.get("values", {}).get("deployment", {}).get("mode", "container"), phase="failed" if failed else phase, title=message,
                registration=reg, generation=rev, observedGeneration=st.get("observedGeneration"),
                desiredState=desired, modelInputs=entry.get("modelInputs", {}),
                message=message, text=message, ready=ready and not failed, failed=failed, steps=steps,
                links=[dict(title=title,url=url) for title,url in links] if ready and not failed else [])



def owner_route_available(url, issuer, client, timeout=3):
    """Require an anonymous challenge AND a registered callback at the trusted issuer."""
    origin = url.rstrip("/")
    auth = issuer.rstrip("/") + "/protocol/openid-connect/auth"
    if not issuer.startswith("https://") or not origin.startswith("https://"):
        return False
    location = origin
    for hop in range(3):
        try:
            with client.open(location, timeout=timeout) as res:
                return (location.split("?")[0] == auth and res.status == 200
                        and b'id="kc-form-login"' in res.read(256 * 1024))
        except urllib.error.HTTPError as exc:
            with exc:
                target = urllib.parse.urljoin(location, exc.headers.get("Location", ""))
                if exc.code not in (302, 303, 307):
                    return False
            parts = urllib.parse.urlsplit(target)
            if hop == 0 and target.split("?")[0] == origin + "/oauth2/start":
                location = target
                continue
            params = urllib.parse.parse_qs(parts.query)
            if (target.split("?")[0] != auth or params.get("client_id") != ["openshell-dashboard"]
                    or params.get("redirect_uri") != [origin + "/oauth2/callback"]):
                return False
            location = target
        except (OSError, ValueError):
            return False
    return False
