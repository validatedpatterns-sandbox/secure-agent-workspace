"""Validate Portal catalog inputs and check workspace routes without cluster writes."""
import ipaddress
import re
import urllib.error
import urllib.parse


class WorkspaceError(ValueError):
    """Invalid workspace configuration or immutable publication."""


def enabled_catalog_sandboxes(profile):
    for workspace in profile.get("workspaces", []):
        if workspace.get("enabled"):
            for sandbox in workspace.get("sandboxes", []):
                if sandbox.get("enabled"):
                    yield workspace["name"], sandbox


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


def sandbox_ui_links(user, profiles, catalog, domain):
    out = []
    for profile in profiles:
        for workspace, sb in enabled_catalog_sandboxes(catalog.get(profile, {})):
            if sb.get("uiRoute"):
                out.append((f"{sb['name']} UI ({workspace})",
                            f"https://{user}-{workspace}-{sb['name']}-ui.apps.{domain}"))
    return out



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
