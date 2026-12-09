#!/usr/bin/env python3
"""Generate the SAW-BOM profile catalog from charts/saw-bom/profiles.

The catalog says, for each profile, which workspaces and sandboxes it
creates (and which sandboxes ask for a UI route), and which Secrets its
providers read, with the fields each one needs. Two charts read it, since a
Helm chart can only read its own files:

  charts/saw-users/files/profile-catalog.json      UI routes and the Secrets
                                                   to sync, per user
  charts/openshell-rhdh/files/profile-catalog.json the portal pipelines
  charts/openshell-rhdh/files/create-workspace.yaml the RHDH template: the
                                                   profiles to pick from, and
                                                   the fields each one needs
  charts/openshell-rhdh/files/delete-workspace.yaml the delete template (the
                                                   same pipeline steps)

It also mirrors the shipped governance profiles for the credential proxy:

  charts/openshell-saw/files/provider-profiles/*.yaml  exact copies of
                                                   charts/governance-policy/profiles/*.yaml
                                                   (the hosts the namespace
                                                   credential proxy binds each
                                                   key to, at render time; Helm
                                                   cannot read another chart's
                                                   files. A file no longer
                                                   shipped is removed.)

Canonical workspace projection and Keycloak bootstrap helpers are mirrored
into the independently installable RHDH chart by the same generation/check.

    scripts/saw-profile-catalog.py            write both files
    scripts/saw-profile-catalog.py --check    fail when they are stale (CI)
    scripts/saw-profile-catalog.py --list     print the files it owns (writes, or removes)

`make catalog` runs it. Adding a profile needs nothing else: the pre-commit
hook (`make git-hooks`) and the Profile catalog workflow regenerate these
files when charts/saw-bom/profiles changes.
"""
import argparse
import json
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
PROFILES = ROOT / "charts" / "saw-bom" / "profiles"
GOVERNANCE_PROFILES = ROOT / "charts" / "governance-policy" / "profiles"
INSTALLER_PROFILES = ROOT / "charts" / "openshell-saw" / "files" / "provider-profiles"
CATALOG_OUTPUTS = [ROOT / "charts" / "saw-users" / "files" / "profile-catalog.json",
                   ROOT / "charts" / "openshell-rhdh" / "files" / "profile-catalog.json"]
TEMPLATE_OUTPUT = ROOT / "charts" / "openshell-rhdh" / "files" / "create-workspace.yaml"
DELETE_TEMPLATE = ROOT / "charts" / "openshell-rhdh" / "files" / "delete-workspace.yaml"
ADMIN_TEMPLATE_OUTPUT = ROOT / "charts" / "openshell-rhdh" / "files" / "create-workspace-for-user.yaml"
ADMIN_DELETE_TEMPLATE = ROOT / "charts" / "openshell-rhdh" / "files" / "delete-workspace-for-user.yaml"


def load(path):
    if not path.is_file():
        return {}
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


def input_field(src, kind, fallback_title):
    """A form field for a typed input ({secretKeyRef: {name, key}, default?,
    required?, title?}), as the installer resolves it (resolve_input): the
    field is required when it has no default, unless `required` says
    otherwise; a default is kept even when empty, so the form and the
    installer agree on what an absent value means."""
    field = {"key": src["secretKeyRef"]["key"], "kind": kind,
             "required": bool(src.get("required", "default" not in src)),
             "title": src.get("title") or fallback_title}
    if "default" in src and src["default"] is not None:
        field["default"] = str(src["default"])
    return field


def required_string(obj, key, source):
    value = obj.get(key) if isinstance(obj, dict) else None
    if not isinstance(value, str) or not value:
        raise ValueError(f"{source}: {key} must be a non-empty string")
    return value


def refresh_spec(provider, source="provider"):
    strategy = (provider.get("refresh") or {}).get("strategy")
    if not strategy:
        return None
    profile = load(GOVERNANCE_PROFILES / f"{provider['type']}.yaml")
    key = provider.get("credentialSecretKey", "api_key")
    credential = next((c for c in profile.get("credentials", []) if c.get("name") == key), {})
    spec = credential.get("refresh") or {}
    if strategy != "oauth2_refresh_token" or spec.get("strategy") != strategy:
        raise ValueError(f"{source}: refresh strategy does not match shipped provider profile")
    if not spec.get("material"):
        raise ValueError(f"{source}: refresh material is required")
    return spec


def secret_fields(provider, source="provider"):
    """The fields a provider reads from its Secret, as the installer does
    (resolve_credentials): the credential(s), and optionally a base URL and
    a model (the older provider-level fields)."""
    refresh = refresh_spec(provider, source)
    creds = provider.get("credentials")
    if refresh:
        fields = [{"key": m["name"], "kind": "secret", "refreshMaterial": True,
                   "required": bool(m.get("required")), "title": m.get("description") or m["name"]}
                  for m in refresh["material"]]
    elif isinstance(creds, dict) and creds:
        fields = []
        for i, (cname, entry) in enumerate(creds.items()):
            fields.append({"key": required_string(entry, "secretKey", f"{source}: credential {cname}"),
                           "kind": "secret", "required": True,
                           "title": entry.get("title") or ("API key" if i == 0 else
                                                          f"Credential ({cname})")})
    else:
        fields = [{"key": provider.get("credentialSecretKey", "api_key"), "kind": "secret",
                   "required": True, "title": "API key"}]
    if provider.get("baseUrlSecretKey"):
        fields.append({"key": provider["baseUrlSecretKey"], "kind": "url", "required": True,
                       "title": "Endpoint base URL (OpenAI-compatible, ending in /v1)"})
    if provider.get("modelSecretKey"):
        field = {"key": provider["modelSecretKey"], "kind": "text", "required": True,
                 "title": "Model"}
        if provider.get("model"):
            field["default"] = provider["model"]
        fields.append(field)
    return fields


def secret_ref(src):
    """(Secret name, key) of a {secretKeyRef: {name, key}} input, or None."""
    ref = src.get("secretKeyRef") if isinstance(src, dict) else None
    if isinstance(ref, dict) and ref.get("name") and ref.get("key"):
        return ref["name"], ref["key"]
    return None


def sandbox_fields(sandbox, providers=None):
    """(secret, field) for each input a sandbox reads from a Secret, as the
    installer does: its `inference:` settings (baseUrl: a URL field; model,
    timeoutSeconds and the model settings: text). `env:` entries are literals fixed by the profile
    (a Secret value belongs on a provider) and are not asked for."""
    inference = sandbox.get("inference") or {}
    for key, kind, title in (("baseUrl", "url", "Endpoint base URL"),
                             ("model", "text", "Model"),
                             ("timeoutSeconds", "text", "Request timeout (seconds)"),
                             ("thinking", "text", "Default thinking level"),
                             ("reasoning", "text", "Reasoning model (true or false)"),
                             ("maxTokens", "text", "Maximum output tokens"),
                             ("contextWindow", "text", "Context window (tokens)")):
        src = inference.get(key)
        if secret_ref(src):
            yield secret_ref(src)[0], input_field(src, kind, f"{title} ({sandbox['name']})")
    models = inference.get("models", {})
    if not isinstance(models, dict):
        raise ValueError("inference models must be a mapping")
    for name, src in models.items():
        if providers is not None:
            if name not in providers:
                raise ValueError(f"inference models names unknown provider '{name}'")
            if providers[name].get("type") not in ("openai", "anthropic"):
                raise ValueError(f"inference models '{name}' needs a native OpenAI or Anthropic provider")
        if src == "" or (isinstance(src, dict) and not src.get("default")
                         and not src.get("required", "default" not in src)):
            raise ValueError(f"inference models '{name}' must be non-empty")
        if providers is not None and (not providers[name].get("enabled", True)
                                      or name not in sandbox.get("providers", [])):
            continue
        if secret_ref(src):
            yield secret_ref(src)[0], input_field(src, "text", f"Model ({sandbox['name']}, {name})")


def catalog():
    out = {}
    for pdir in sorted(p for p in PROFILES.iterdir() if p.is_dir()):
        workspaces, secrets, descriptions = [], {}, []
        endpoint_secrets = set()
        # The default workspace first: its description is the profile's.
        for wdir in sorted((w for w in pdir.iterdir() if w.is_dir()),
                           key=lambda w: (w.name != "default", w.name)):
            ws = load(wdir / "workspace.yaml")
            meta, spec = ws.get("metadata") or {}, ws.get("spec") or {}
            name = meta.get("name", wdir.name)
            description = meta.get("description", "")
            if description:
                descriptions.append(description)
            enabled = spec.get("enabled", True)
            sandboxes = []
            for sb in (load(wdir / "sandbox.yaml").get("spec") or {}).get("sandboxes") or []:
                required_string(sb, "name", (wdir / "sandbox.yaml").relative_to(ROOT))
                ui = sb.get("ui") or {}
                sandboxes.append({"name": sb["name"], "type": sb.get("type", "generic"),
                                  "enabled": sb.get("enabled", True), "image": sb.get("image", ""),
                                  "uiRoute": bool(ui.get("route", False)),
                                  "harnessRequired": bool(sb.get("harnessRef") and sb.get("harnessRequired"))})
                model_ref = secret_ref((sb.get("inference") or {}).get("model"))
                endpoint_ref = secret_ref((sb.get("inference") or {}).get("baseUrl"))
                if endpoint_ref and sb["inference"].get("providerRef") == "custom-inference":
                    sandboxes[-1]["endpointInput"] = ".".join(endpoint_ref)
                if model_ref:
                    sandboxes[-1]["modelInput"] = ".".join(model_ref)
                # Optional model settings read from the same Secret: public,
                # like the model, so a container runtime gets them as inputs.
                settings = {key: ".".join(secret_ref(sb["inference"][key]))
                            for key in ("thinking", "reasoning", "maxTokens", "contextWindow")
                            if secret_ref((sb.get("inference") or {}).get(key))}
                if settings:
                    sandboxes[-1]["modelSettingInputs"] = settings
            workspaces.append({"name": name, "description": description, "enabled": enabled,
                               "sandboxes": sandboxes})
            if not enabled:
                continue
            providers = (load(wdir / "providers.yaml").get("spec") or {}).get("providers") or []
            for prov in providers:
                if not prov.get("enabled", True) or not prov.get("credentialSecret"):
                    continue
                entry = secrets.setdefault(prov["credentialSecret"],
                                           {"providers": [], "fields": []})
                if refresh_spec(prov, wdir / "providers.yaml"):
                    refresh = {"strategy": "oauth2_refresh_token",
                               "credentialKey": prov.get("credentialSecretKey", "api_key")}
                    if entry.get("refresh", refresh) != refresh:
                        raise ValueError("conflicting refresh credentials in one Secret")
                    entry["refresh"] = refresh
                entry["providers"] = sorted(set(entry["providers"]) | {prov.get("type", "")})
                for f in secret_fields(prov, (wdir / "providers.yaml").relative_to(ROOT)):
                    if f["key"] not in {x["key"] for x in entry["fields"]}:
                        entry["fields"].append(f)
            # The inputs a sandbox reads from a Secret (inference, env).
            for sb in (load(wdir / "sandbox.yaml").get("spec") or {}).get("sandboxes") or []:
                if not sb.get("enabled", True):
                    continue
                inference = sb.get("inference") or {}
                model = inference.get("model")
                if model == "" or (isinstance(model, dict) and not model.get("default")
                                   and not model.get("required", "default" not in model)):
                    raise ValueError(f"{(wdir / 'sandbox.yaml').relative_to(ROOT)}: inference model "
                                     "must be non-empty: use a non-empty default or required: true")
                try:
                    fields = list(sandbox_fields(sb, {p["name"]: p for p in providers}))
                except ValueError as exc:
                    raise ValueError(f"{(wdir / 'sandbox.yaml').relative_to(ROOT)}: {exc}") from None
                if secret_ref(inference.get("baseUrl")) and inference.get("providerRef") == "custom-inference":
                    provider = next((p for p in providers if p["name"] == inference["providerRef"]
                                     and p.get("enabled", True)), None)
                    if not provider or not provider.get("credentialSecret"):
                        raise ValueError("dedicated endpoint requires a configured inference credential")
                    endpoint_secrets.add(provider["credentialSecret"])
                    endpoint_secrets.update(secret for secret, _ in fields)
                for secret, f in fields:
                    entry = secrets.setdefault(secret, {"providers": [], "fields": []})
                    if f["key"] not in {x["key"] for x in entry["fields"]}:
                        entry["fields"].append(f)
        for entry in secrets.values():
            # The Secret's optional `provider` key lets the installer refuse
            # a key for another service; only set when it is unambiguous.
            entry["provider"] = entry["providers"][0] if len(entry["providers"]) == 1 else ""
        out[pdir.name] = {"description": "; ".join(dict.fromkeys(descriptions)),
                          "workspaces": workspaces, "secrets": secrets,
                          "harnessRequired": any(sb["enabled"] and sb["harnessRequired"]
                                                 for ws in workspaces if ws["enabled"]
                                                 for sb in ws["sandboxes"])}
        if endpoint_secrets:
            out[pdir.name]["dedicatedEndpointSecrets"] = sorted(endpoint_secrets)
    return {"profiles": out}


def render():
    return json.dumps(catalog(), indent=2, sort_keys=True) + "\n"


# The signed-in user's name: user.entity is empty for users who are not in
# the catalog (they sign in without one), user.ref is always set.
USER_NAME = "${{ user.ref | parseEntityRef | pick('name') }}"


def form_name(secret, key):
    """Form property for a Secret field: letters, digits and _ only, so it
    can be read as ${{ secrets.<name> }} / ${{ parameters.<name> }}."""
    return f"{secret}__{key}".replace("-", "_").replace(".", "_")


# The user's Backstage token, for the generator's /status (through the RHDH
# proxy endpoint /saw-status): it answers only about that user.
STATUS_HEADERS = {"X-Saw-Token": "${{ secrets.backstageToken }}"}
RUN_NAME = "${{ steps.run.output.body.metadata.name }}"
# Seconds one status call may wait. The scaffolder reaches RHDH's proxy
# through RHDH's route, and the OpenShift router drops a request that is
# quiet for 30 s (its default timeout): stay well below.
WAIT = 20


def status_get(step_id, name, query, each=None, wait=False, check=False):
    """A GET on /proxy/saw-status/<query>. A waiting step is repeated
    (`each`): each call returns as soon as its stage is reached or failed,
    else after at most WAIT seconds. A check step fails (422) when the stage
    failed or was not reached."""
    step = {"id": step_id, "name": name, "action": "http:backstage:request",
            "input": {"method": "GET", "path": "/proxy/saw-status/" + query,
                      "headers": dict(STATUS_HEADERS), "timeout": 90000}}
    if wait:
        step["input"]["continueOnBadResponse"] = True
    if each:
        step["each"] = list(range(1, each + 1))
    return step


def log_step(step_id, name, source):
    return {"id": step_id, "name": name, "action": "debug:log",
            "input": {"message": "${{ steps['" + source + "'].output.body.text }}"}}


# The pipelines' tasks, as the run page's steps: (task, step name, minutes
# the page follows it; the pipeline task's own timeout is a little longer).
# Each task is one stage (charts/openshell-rhdh portal-pipelines).
CREATE_TASKS = [
    ("register", "Verify the request, store the keys, register the workspace", 5),
    ("argo-cd-apps", "Argo CD creates the workspace's applications", 12),
    ("vm", "Provision the workspace runtime", 12),
    ("vm-running", "Start the workspace runtime", 17),
    ("sandboxes", "Wait for OpenShell sandboxes and workspace access", 32),
]
DELETE_TASKS = [
    ("unregister", "Verify the request, delete the Argo CD application", 5),
    ("argo-cd-removes", "Wait for Argo CD to remove the workspace runtime", 22),
    ("finish", "Remove the registry entry and the keys", 5),
]


def pipeline_steps(tasks):
    """One step per pipeline task (it waits for that task to end), then the
    run's log, then a check that fails the run if the pipeline failed."""
    steps = [status_get(f"task-{task}", name, f"run/{RUN_NAME}?task={task}&wait={WAIT}",
                        each=minutes * 60 // WAIT, wait=True)
             for task, name, minutes in tasks]
    return steps + [
        status_get("pipeline", "Pipeline result", f"run/{RUN_NAME}"),
        log_step("pipeline-log", "Pipeline log", "pipeline"),
        status_get("pipeline-check", "Check the pipeline", f"run/{RUN_NAME}?assert=1", check=True),
    ]


def pipeline_run(action, workspace="saw-" + USER_NAME):
    """The PipelineRun the template starts. The label puts it on the
    workspace's Tekton tab (the register task refuses another user's)."""
    return {"apiVersion": "tekton.dev/v1", "kind": "PipelineRun",
            "metadata": {"generateName": f"saw-{action}-",
                         "labels": {"saw.redhat.com/request": "true",
                                    "backstage.io/kubernetes-id": workspace}},
            "spec": {"pipelineRef": {"name": f"saw-workspace-{action}"},
                     "timeouts": {"pipeline": "1h30m"},
                     "taskRunTemplate": {"serviceAccountName": "__PROVISIONER_SA__"},
                     "params": [{"name": "request", "value":
                                 "${{ steps.request.output.body.metadata.name }}"}]}}


# The admin templates: a workspace for another user, one at a time. The
# pipeline refuses them for anyone not in portal.admins.
FOR_USER = "${{ parameters.forUser }}"
FOR_USER_FIELD = {"title": "User", "type": "string", "pattern": "^[a-z0-9]([a-z0-9-]*[a-z0-9])?$",
                  "maxLength": 19, "ui:autofocus": True,
                  "description": "The Keycloak user name the workspace is for (namespace saw-<user>). "
                                 "Administrators only; your own name for your workspace. The user signs in with "
                                 "their own password."}


def render_template(cat, for_user=False):
    """The RHDH scaffolder template for a new workspace.

    Step 1 picks a profile; step 2 asks only for the fields that profile's
    Secrets need (JSON Schema dependencies). API keys use the Secret field,
    so they reach the request as ${{ secrets.* }} and are not stored with
    the task. The steps create the request Secret (with the user's Backstage
    token, which the pipeline verifies) and start saw-workspace-create, then
    follow it on the run page, one step per pipeline task (each a stage of
    the workspace, until its sandbox UIs answer), then the pipeline's log."""
    profiles = cat["profiles"]
    one_of, string_data = [], {"action": "create", "token": "${{ secrets.backstageToken }}",
                               "profile": "${{ parameters.profile }}",
                               "deploymentMode": "${{ parameters.deploymentMode }}"}
    if for_user:
        string_data["forUser"] = FOR_USER
    who = FOR_USER if for_user else USER_NAME
    for pname, prof in sorted(profiles.items()):
        props, required = {"profile": {"const": pname}}, []
        routes = [f"{sb['name']} ({ws['name']})" for ws in prof["workspaces"] if ws["enabled"]
                  for sb in ws["sandboxes"] if sb["enabled"] and sb["uiRoute"]]
        if routes:
            props["uiRoutes"] = {"title": "Sandbox web UIs", "type": "null",
                                 "description": "Published on their own route, signed in with "
                                                "Keycloak, for you only: " + ", ".join(routes)}
        for sname, spec in sorted(prof["secrets"].items()):
            for field in spec["fields"]:
                name = form_name(sname, field["key"])
                prop = {"title": f"{sname}: {field['title']}", "type": "string"}
                if field["kind"] == "secret":
                    prop["ui:field"] = "Secret"
                    prop["description"] = (f"Stored in Vault for your workspace only "
                                           f"(provider {spec['provider'] or '/'.join(spec['providers'])})")
                    string_data[f"{sname}.{field['key']}"] = "${{ secrets." + name + " }}"
                else:
                    if "default" in field:
                        prop["default"] = field["default"]
                    if field["kind"] == "url":
                        # An optional URL may be left blank.
                        prop["pattern"] = "^https?://" if field.get("required") else "^(https?://.*)?$"
                    string_data[f"{sname}.{field['key']}"] = "${{ parameters." + name + " }}"
                props[name] = prop
                if field.get("required"):
                    required.append(name)
        case = {"properties": props, "required": required}
        if "dedicatedEndpointSecrets" in prof:
            excluded = {form_name(sname, field["key"]) for sname, item in prof["secrets"].items()
                        if sname not in prof["dedicatedEndpointSecrets"] for field in item["fields"]}
            if excluded:
                vm_fields = {key: props.pop(key) for key in sorted(excluded)}
                case["required"] = [key for key in required if key not in excluded]
                case["allOf"] = [{"if": {"properties":{"deploymentMode":{"const":"vm"}}},
                                  "then": {"properties":vm_fields, "required":[key for key in required if key in excluded]}}]
        one_of.append(case)
    names = sorted(profiles)
    template = {
        "apiVersion": "scaffolder.backstage.io/v1beta3",
        "kind": "Template",
        "metadata": {
            "name": "create-saw-workspace-for-user" if for_user else "create-saw-workspace",
            "title": ("Create or update an agent workspace for a user" if for_user
                      else "Create or update my agent workspace"),
            "description": ("Administrators: a Secure Agent Workspace for a user, yourself included, with "
                            "the keys you enter for them; for a user who has one, it changes its profile "
                            "or keys. Keys go to Vault, not to Git." if for_user else
                            "Your own Secure Agent Workspace with OpenShell and the OpenClaw / "
                            "NemoClaw sandboxes of a SAW-BOM profile. If you have one, this changes its "
                            "profile or keys. Keys go to Vault, not to Git."),
            "tags": ["openshell", "openclaw", "nemoclaw", "secure-agent-workspace"]
                    + (["admin"] if for_user else []),
            # RBAC shows this template to administrators only; the user's to
            # every user (create or update), but not to administrators.
            **({"labels": {"saw.redhat.com/admin": "true"}} if for_user else {}),
        },
        "spec": {
            "owner": "user:default/admin",
            "type": "agent-workspace",
            "parameters": ([{"title": "User", "required": ["forUser"],
                             "properties": {"forUser": FOR_USER_FIELD}}] if for_user else []) + [{
                "title": "Workspace profile",
                "description": ("The workspace is named after the user (namespace saw-<user>)." if for_user
                                else "The workspace is named after you (namespace saw-<your user name>)."),
                "required": ["profile", "deploymentMode"],
                "properties": {"deploymentMode": {
                    "title": "Deployment", "type": "string", "enum": ["vm"],
                    "enumNames": ["Virtual machine"], "default": "vm",
                    "description": "Available deployment options are set by your administrator. "
                                   "An existing workspace keeps its deployment type."},
                    "profile": {
                    "title": "Profile", "type": "string", "enum": names,
                    "enumNames": [f"{n}: {profiles[n]['description']}" if profiles[n]["description"]
                                  else n for n in names],
                    "default": "data-science" if "data-science" in names else names[0]}},
                "dependencies": {"profile": {"oneOf": one_of}},
            }],
            "steps": [
                {"id": "request", "name": "Submit the request", "action": "http:backstage:request",
                 "input": {"method": "POST", "path": "/proxy/saw-requests",
                           "headers": {"Content-Type": "application/json"},
                           "body": {"apiVersion": "v1", "kind": "Secret",
                                    "metadata": {"generateName": "saw-req-",
                                                 "labels": {"saw.redhat.com/request": "true"}},
                                    "type": "Opaque", "stringData": string_data}}},
                {"id": "run", "name": "Start the pipeline", "action": "http:backstage:request",
                 "input": {"method": "POST", "path": "/proxy/saw-pipelineruns",
                           "headers": {"Content-Type": "application/json"},
                           "body": pipeline_run("create", "saw-" + who)}},
                *pipeline_steps(CREATE_TASKS),
                status_get("status", "Workspace status", "workspace?user=" + who if for_user else "workspace"),
                log_step("status-log", "Workspace status report", "status"),
            ],
            "output": {
                "links": [{"title": "The workspace in the catalog" if for_user else "Your workspace in the catalog",
                           "entityRef": "component:default/saw-" + who}],
                "text": [{"title": "Workspace status",
                          "content": "${{ steps.status.output.body.text }}"}]},
        },
    }
    return ("# Generated by scripts/saw-profile-catalog.py from charts/saw-bom/profiles; do not edit.\n"
            + yaml.safe_dump(template, sort_keys=False, width=100, default_flow_style=None))


def render_lifecycle_template(catalog):
    """Use the owner create pipeline for authentication, admission, progress and logs."""
    template = yaml.safe_load(render_template(catalog))
    template["metadata"].update(labels={"saw.redhat.com/owners": "true"}, name="set-saw-workspace-state", title="Stop or start my Container or Kata workspace",
                                description="Pause or resume all sandboxes while retaining workspace files and audit history.")
    spec = template["spec"]
    spec["parameters"] = [{"title": "Workspace state", "required": ["operation"],
                           "properties": {"operation": {"type": "string", "enum": ["stop", "start"]}}}]
    request = spec["steps"][0]["input"]["body"]["stringData"]
    spec["steps"][0]["input"]["body"]["stringData"] = {
        "action": "create", "token": request["token"], "runtimeAction": "${{ parameters.operation }}",
        "registration": "${{ steps.current.output.body.registration }}",
        "expectedGeneration": "g-${{ steps.current.output.body.generation }}"}
    spec["steps"].insert(0, status_get("current", "Read my current registration", "workspace"))
    return "# Generated by scripts/saw-profile-catalog.py; do not edit.\n" + yaml.safe_dump(template, sort_keys=False, width=100, default_flow_style=None)


def render_delete_template(for_user=False):
    """The RHDH scaffolder template that deletes the user's workspace (an
    administrator's: any user's)."""
    picked = "${{ parameters.workspace | parseEntityRef | pick('name') }}"
    template = {
        "apiVersion": "scaffolder.backstage.io/v1beta3",
        "kind": "Template",
        "metadata": {
            "name": "delete-saw-workspace-for-user" if for_user else "delete-saw-workspace",
            "title": "Delete a user's agent workspace" if for_user else "Delete my agent workspace",
            "description": ("Administrators: removes a user's Secure Agent Workspace, its runtime, its sandboxes "
                            "and the user's keys in Vault. Retained audit history is separate. This cannot be undone."
                            if for_user else
                            "Removes your Secure Agent Workspace: its runtime, its sandboxes and the data in "
                            "them, and your keys in Vault. Retained audit history is separate. This cannot be undone."),
            "tags": ["openshell", "secure-agent-workspace"] + (["admin"] if for_user else []),
            # Administrators only; the user's: users with a workspace.
            "labels": {"saw.redhat.com/admin" if for_user else "saw.redhat.com/owners": "true"},
        },
        "spec": {
            "owner": "user:default/admin",
            "type": "agent-workspace",
            # The form's last button says "Create" unless told otherwise.
            "presentation": {"buttonLabels": {"reviewButtonText": "Review",
                                              "createButtonText": "Delete workspace"}},
            "parameters": [{
                "title": "Confirm",
                "required": ["workspace", "confirm"],
                "properties": {
                    # The user's form lists only their own workspace; the
                    # admin's lists all. The pipeline checks either way.
                    "workspace": {"title": "Workspace to delete", "type": "string",
                                  "ui:field": "EntityPicker" if for_user else "OwnedEntityPicker",
                                  "ui:options": {"catalogFilter": {"kind": "Component",
                                                                   "spec.type": "agent-workspace"},
                                                 "defaultKind": "Component",
                                                 "allowArbitraryValues": False}},
                    "confirm": {"title": "I understand that the workspace runtime, sandbox data and workspace keys will be deleted",
                                "type": "boolean", "const": True}},
            }],
            "steps": [
                {"id": "request", "name": "Submit the request", "action": "http:backstage:request",
                 "input": {"method": "POST", "path": "/proxy/saw-requests",
                           "headers": {"Content-Type": "application/json"},
                           "body": {"apiVersion": "v1", "kind": "Secret",
                                    "metadata": {"generateName": "saw-req-",
                                                 "labels": {"saw.redhat.com/request": "true"}},
                                    "type": "Opaque",
                                    "stringData": {"action": "delete",
                                                   "token": "${{ secrets.backstageToken }}",
                                                   "workspace": "${{ parameters.workspace }}"}}}},
                {"id": "run", "name": "Start the pipeline", "action": "http:backstage:request",
                 "input": {"method": "POST", "path": "/proxy/saw-pipelineruns",
                           "headers": {"Content-Type": "application/json"},
                           "body": pipeline_run("delete", picked)}},
                *pipeline_steps(DELETE_TASKS),
            ],
            "output": {"text": [{"title": "Workspace deleted", "content":
                                 "Pipeline run **" + RUN_NAME + "** deleted workspace " + picked
                                 + ": its workspace compute and access have been removed."}]},
        },
    }
    return ("# Generated by scripts/saw-profile-catalog.py; do not edit.\n"
            + yaml.safe_dump(template, sort_keys=False, width=100, default_flow_style=None))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="fail when an output is stale")
    parser.add_argument("--list", action="store_true",
                        help="print the files this script writes, one per line, and exit")
    args = parser.parse_args(argv)
    # The installer's provider-profile mirror: every shipped governance
    # profile (profiles/*.yaml, not the examples/ templates), byte for byte.
    mirror = {INSTALLER_PROFILES / src.name: src.read_text(encoding="utf-8")
              for src in sorted(GOVERNANCE_PROFILES.glob("*.yaml"))}
    extra = [p for p in sorted(INSTALLER_PROFILES.glob("*.yaml")) if p not in mirror]
    lifecycle = TEMPLATE_OUTPUT.with_name("set-workspace-state.yaml")
    policy_outputs = [
        (ROOT / "charts/saw-users/files/preflight.py",
         (ROOT / "charts/saw-portal-container/files/preflight.py").read_text()),
        (ROOT / "charts/openshell-rhdh/files/preflight.py",
         (ROOT / "charts/saw-portal-container/files/preflight.py").read_text()),
        (ROOT / "charts/openshell-rhdh/files/saw_keycloak_admin.py",
         (ROOT / "charts/openshell-keycloak/files/saw_keycloak_admin.py").read_text()),
        (ROOT / "charts/saw-workspace-relay/files/saw_ui_limit.py",
         (ROOT / "charts/openshell-saw/files/installer/saw_ui_limit.py").read_text()),
        (ROOT / "charts/openshell-rhdh/files/workspace.py",
         (ROOT / "charts/saw-users/files/workspace.py").read_text())]
    if args.list:
        # Every path this script owns: the generated files, each mirror, and
        # the mirror directory itself, so `git add -A -- <list>` (the hook,
        # the workflow) also stages a mirror this run removed.
        for path in (*CATALOG_OUTPUTS, TEMPLATE_OUTPUT, lifecycle, DELETE_TEMPLATE,
                     ADMIN_TEMPLATE_OUTPUT, ADMIN_DELETE_TEMPLATE, *(p for p, _ in policy_outputs), *mirror, INSTALLER_PROFILES):
            print(path.relative_to(ROOT))
        return 0
    try:
        text = render()
    except (ValueError, yaml.YAMLError) as exc:
        print(f"invalid profile catalog: {exc}", file=sys.stderr)
        return 1
    outputs = [(path, text) for path in CATALOG_OUTPUTS]
    outputs.append((TEMPLATE_OUTPUT, render_template(json.loads(text))))
    outputs.append((lifecycle, render_lifecycle_template(json.loads(text))))
    outputs.append((DELETE_TEMPLATE, render_delete_template()))
    outputs.append((ADMIN_TEMPLATE_OUTPUT, render_template(json.loads(text), for_user=True)))
    outputs.append((ADMIN_DELETE_TEMPLATE, render_delete_template(for_user=True)))
    outputs += policy_outputs
    outputs += sorted(mirror.items())
    stale = []
    for path in extra:
        if args.check:
            stale.append(f"{path.relative_to(ROOT)} (no longer a governance profile)")
        else:
            path.unlink()
            print(f"removed {path.relative_to(ROOT)}")
    for path, text in outputs:
        current = path.read_text(encoding="utf-8") if path.exists() else ""
        if current == text:
            continue
        if args.check:
            stale.append(str(path.relative_to(ROOT)))
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
            print(f"wrote {path.relative_to(ROOT)}")
    if stale:
        print("stale profile catalog (run `make catalog`, or scripts/saw-profile-catalog.py): "
              + ", ".join(stale), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
