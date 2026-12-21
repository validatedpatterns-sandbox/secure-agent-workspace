"""A custom OpenAI-compatible endpoint (vLLM, Ollama, ...) on OpenShell 0.1.x:
a `custom-inference` provider (the deployment's own governance profile,
deploymentProfiles in the governance-policy chart) holds only the key; the endpoint and the model
are the sandbox's `inference:` settings (protocol openai, baseUrl and model
from the Secret), and OpenClaw is onboarded against that endpoint itself (no
inference routes, no https://inference.local)."""

import json
import shlex
from pathlib import Path

import pytest
import yaml

from conftest import profile_files
from conftest import marker, resolve

URL = "https://vllm.models.svc.cluster.local/v1"
MODEL = "meta-llama/Llama-3.1-8B-Instruct"
ROOT = Path(__file__).resolve().parents[2]
GOVERNANCE_VALUES = ROOT / "charts/governance-policy/values.yaml"


def custom_inference_profile():
    """deploymentProfiles.custom-inference, as the interceptor serves it."""
    return yaml.safe_load(GOVERNANCE_VALUES.read_text())["deploymentProfiles"]["custom-inference"]
# The optional model settings, as the inference Secret carries them.
MODEL_SETTINGS = {"thinking": "high", "reasoning": "false", "max_tokens": "32768",
                  "context_window": "128000"}
DEFAULT_CATALOG = {"web-search": ["api.tavily.com", "api.search.brave.com", "registry.npmjs.org"],
                   "brave": ["api.search.brave.com"], "nvidia": ["integrate.api.nvidia.com"]}


@pytest.fixture
def governed_catalog(fake_env):
    """The gateway's catalog with the deployment's custom-inference profile
    (deploymentProfiles in the governance-policy chart, as the interceptor serves it)."""
    record = custom_inference_profile()
    fake_env.set_catalog({**DEFAULT_CATALOG, "custom-inference": record})
    return record


@pytest.fixture
def custom_secrets(secrets_dir):
    inference = secrets_dir / "inference"
    for key, value in {"provider": "custom-inference",
                       "url": URL + "/", "model": MODEL, **MODEL_SETTINGS}.items():
        (inference / key).write_text(value + "\n")
    return secrets_dir


@pytest.fixture
def profiles(ab):
    return ab.parse_profiles(profile_files("custom-inference"))


def notebook(profiles):
    return next(s for s in profiles[0].workspaces[0].sandboxes if s.name == "openclaw")


def test_profile_is_valid_and_reads_url_and_model_from_the_secret(ab, profiles, custom_secrets):
    # The type is the deployment's governance profile: valid here, checked
    # against the live catalog at apply.
    ab.validate_profiles(profiles)
    creds = resolve(ab, profiles, custom_secrets)
    custom = next(p for p in profiles[0].workspaces[0].providers if p.name == "custom-inference")
    # The provider is only the credential...
    assert (custom.type, custom.base_url, custom.model) == ("custom-inference", "", "")
    assert creds["default"]["custom-inference"] == marker("inference")
    # ...the endpoint and model are the sandbox's (the URL normalised).
    sb = notebook(profiles)
    assert sb.inference_values == {"providerRef": "custom-inference", "protocol": "openai",
                                   "baseUrl": URL, "model": MODEL, "timeoutSeconds": 300,
                                   "thinking": "high", "reasoning": False,
                                   "maxTokens": 32768, "contextWindow": 128000}
    assert (ab.sandbox_endpoint(sb, custom), ab.sandbox_model(sb, custom)) == (URL, MODEL)


@pytest.mark.parametrize("provider_type", ["custom-inference", "another-inference"])
def test_keyed_deployment_inference_requires_its_own_secret_url(ab, profiles, custom_secrets, provider_type):
    workspace = profiles[0].workspaces[0]
    sandbox = notebook(profiles)
    provider = next(p for p in workspace.providers if p.name == "custom-inference")
    provider.name = provider.type = sandbox.inference["providerRef"] = provider_type
    secret_input = {"secretKeyRef": {"name": "inference", "key": "url"}}
    sandbox.inference["baseUrl"] = secret_input
    assert ab.resolve_sandbox_inference(workspace, sandbox, custom_secrets)["baseUrl"] == URL

    other = custom_secrets / "other"
    other.mkdir()
    (other / "url").write_text(URL)
    (custom_secrets / "inference" / "other-url").write_text(URL)
    for base_url in (URL, {"secretKeyRef": {"name": "other", "key": "url"}},
                     {"secretKeyRef": {"name": "inference", "key": "other-url"}}):
        sandbox.inference["baseUrl"] = base_url
        with pytest.raises(ab.InstallerError, match="must reference the credential Secret 'inference' key 'url'"):
            ab.resolve_sandbox_inference(workspace, sandbox, custom_secrets)

    (custom_secrets / "inference" / "url").unlink()
    sandbox.inference["baseUrl"] = {**secret_input, "default": URL}
    with pytest.raises(ab.InstallerError, match="must reference the credential Secret 'inference' key 'url'"):
        ab.resolve_sandbox_inference(workspace, sandbox, custom_secrets)


def test_apply_creates_the_provider_from_the_governed_profile_and_onboards_on_its_endpoint(
        ab, fake_env, config, profiles, custom_secrets, governed_catalog):
    creds = resolve(ab, profiles, custom_secrets)
    ab.ProfileApplier(ab.Shell(), config, creds).apply(profiles)
    state = fake_env.openshell_state()
    # The credential env var is the governed profile's, not a built-in one;
    # no provider --config (not part of OpenShell 0.1.2's provider CLI).
    assert state["providers"]["default/custom-inference"] == {
        "type": "custom-inference", "credential": "CUSTOM_INFERENCE_API_KEY=" + marker("inference")}
    assert "env" not in state["sandboxes"]["default/openclaw"]     # inference is not env
    # The shipped profile's timeoutSeconds: 300 reaches OpenClaw's provider config.
    assert state["sandboxes"]["default/openclaw"]["openclawConfig"][
        "models.providers.custom-inference.timeoutSeconds"] == 300
    assert not [c for c in fake_env.openshell_calls() if c[:1] == ["inference"]]
    credential_args = [c[i + 1] for c in fake_env.openshell_calls()
                       for i, arg in enumerate(c[:-1]) if arg == "--credential"]
    assert "CUSTOM_INFERENCE_API_KEY" in credential_args
    assert all("=" not in arg for arg in credential_args)
    onboard = next(" ".join(c) for c in fake_env.openshell_calls() if "onboard" in " ".join(c))
    assert f'--custom-base-url {URL} ' in onboard and "inference.local" not in onboard
    assert 'CUSTOM_API_KEY="$CUSTOM_INFERENCE_API_KEY"' in onboard
    assert f'--custom-model-id {shlex.quote(MODEL)} ' in onboard


def test_rerun_updates_the_base_url(ab, fake_env, config, profiles, custom_secrets, governed_catalog):
    creds = resolve(ab, profiles, custom_secrets)
    ab.ProfileApplier(ab.Shell(), config, creds).apply(profiles)
    (custom_secrets / "inference" / "url").write_text("http://ollama.models.svc:11434/v1\n")
    profiles2 = ab.parse_profiles(profile_files("custom-inference"))
    creds = resolve(ab, profiles2, custom_secrets)
    before = len(fake_env.openshell_calls())
    ab.ProfileApplier(ab.Shell(), config, creds).apply(profiles2)
    calls = fake_env.openshell_calls()[before:]
    # The sandbox exists already: the agent is onboarded again on the new
    # endpoint (inference is agent configuration, not the sandbox's env, so
    # no recreation is needed).
    assert "sandbox delete" not in [" ".join(c[:2]) for c in calls]
    onboard = next(" ".join(c) for c in calls if "openclaw onboard " in " ".join(c))
    assert "--custom-base-url http://ollama.models.svc:11434/v1 " in onboard


@pytest.mark.parametrize("url", ["ftp://host/v1", "https://user:pw@host/v1", "https://host/v1?key=x",
                                 "https://host/v1#f", "http://localhost:8000/v1", "https://host:99999/v1",
                                 "not a url"])
def test_bad_base_urls_are_refused_without_echoing_them(ab, profiles, custom_secrets, url):
    (custom_secrets / "inference" / "url").write_text(url)
    with pytest.raises(ab.InstallerError) as err:
        resolve(ab, profiles, custom_secrets)
    assert url not in str(err.value) and "base URL" in str(err.value)


def test_a_secret_for_another_provider_still_fails(ab, profiles, custom_secrets):
    """Selecting a profile is explicit (saw-bom `profiles`); a mismatched
    Secret is still an error, never a silent skip."""
    (custom_secrets / "inference" / "provider").write_text("gemini\n")
    with pytest.raises(ab.InstallerError, match="is for 'gemini'"):
        resolve(ab, profiles, custom_secrets)


def test_the_secret_names_the_provider_type_or_nothing(ab, profiles, custom_secrets):
    """The Secret's `provider` key, when present, is the provider type the
    gateway creates (the deployment's profile id); a shared Secret may leave
    it out."""
    (custom_secrets / "inference" / "provider").write_text("custom\n")
    with pytest.raises(ab.InstallerError, match="expects a custom-inference credential"):
        resolve(ab, profiles, custom_secrets)
    (custom_secrets / "inference" / "provider").write_text("")
    resolve(ab, profiles, custom_secrets)


def test_base_url_only_for_types_the_router_supports(ab):
    """The provider-level baseUrlSecretKey (still accepted) only for types
    that take a base URL."""
    files = profile_files("custom-inference")
    key = next(k for k in files if k.endswith("providers.yaml"))
    files[key] = files[key].replace("type: custom-inference", "type: gemini").replace(
        "credentialSecretKey: api_key", "credentialSecretKey: api_key\n      baseUrlSecretKey: url", 1)
    with pytest.raises(ab.InstallerError, match="does not take a base URL"):
        ab.validate_profiles(ab.parse_profiles(files))


def test_data_science_profile_is_unchanged(ab, shipped_profile_files, secrets_dir):
    """No url/model keys in the Secret: the sandbox keeps its profile model;
    the provider carries credentials only."""
    profiles = ab.parse_profiles(shipped_profile_files)
    resolve(ab, profiles, secrets_dir)
    ws = next(w for w in profiles[0].workspaces if w.name == "default")
    nvidia = next(p for p in ws.providers if p.name == "nvidia")
    assert (nvidia.base_url, nvidia.model) == ("", "")
    notebook = next(s for s in ws.sandboxes if s.name == "openclaw")
    assert ab.sandbox_model(notebook, nvidia) == "nvidia/nemotron-3.5-lightning-30b-a3b"


def test_without_the_profile_in_the_catalog_the_apply_fails_before_creating_anything(
        ab, fake_env, config, profiles, custom_secrets):
    """A deployment that selects custom-inference but has not added the
    profile to the governance-policy chart: the error names the fix.
    (Earlier, with `type: openai`, the provider was skipped with a warning
    and OpenClaw was onboarded without it - found live.)"""
    creds = resolve(ab, profiles, custom_secrets)
    applier = ab.ProfileApplier(ab.Shell(), config, creds)
    with pytest.raises(ab.InstallerError, match="deploymentProfiles in the governance-policy chart") as err:
        applier.apply(profiles)
    assert "type 'custom-inference'" in str(err.value)
    calls = [" ".join(c) for c in fake_env.openshell_calls()]
    assert not any("provider create" in c or "sandbox create" in c or "onboard" in c for c in calls)


def test_a_governed_profile_without_a_credential_env_var_is_refused(
        ab, fake_env, config, profiles, custom_secrets, governed_catalog):
    record = dict(governed_catalog)
    record["credentials"] = [{"name": "api_key"}]
    fake_env.set_catalog({**DEFAULT_CATALOG, "custom-inference": record})
    creds = resolve(ab, profiles, custom_secrets)
    with pytest.raises(ab.InstallerError, match="declares no credential env var"):
        ab.ProfileApplier(ab.Shell(), config, creds).apply(profiles)


def test_the_profile_arriving_later_makes_the_next_apply_succeed(
        ab, fake_env, config, profiles, custom_secrets):
    """Boot 1 before the governance-policy app synced: the apply
    fails (nothing half-built); boot 2, with the profile in the catalog,
    creates the provider and the sandbox with it."""
    creds = resolve(ab, profiles, custom_secrets)
    with pytest.raises(ab.InstallerError):
        ab.ProfileApplier(ab.Shell(), config, creds).apply(profiles)
    fake_env.set_catalog({**DEFAULT_CATALOG,
                          "custom-inference": custom_inference_profile()})
    applier = ab.ProfileApplier(ab.Shell(), config, creds)
    applier.apply(profiles)
    assert fake_env.openshell_state()["sandboxes"]["default/openclaw"]["providers"] == ["custom-inference"]
    assert applier.verify(profiles) == []


def test_the_default_deployment_profile_is_a_complete_openshell_profile():
    """deploymentProfiles.custom-inference in the governance-policy chart:
    what the BOM's `type: custom-inference` relies on."""
    doc = custom_inference_profile()
    assert doc["id"] == "custom-inference" and doc["category"] == "inference"
    assert doc["credentials"][0]["env_vars"] == ["CUSTOM_INFERENCE_API_KEY"]
    assert doc["endpoints"] and all({"host", "port"} <= set(e) for e in doc["endpoints"])
    # Served by default, but its placeholder alone grants no network access:
    # an administrator must also set egress.extraAllow.
    assert doc["endpoints"][0]["host"] == "api.inference.example.com", "a placeholder, not a real host"


REPLACED = ("error: Replacement credential saved but inactive. Your connection is unchanged. "
            "Test and activate it with:\nopenclaw models auth activate "
            "openai:setup-df67c47c-d3f2-46f5-b698-c42390c67b5d --agent main")


def test_a_replaced_openclaw_credential_is_activated(ab, fake_env, config, profiles, custom_secrets,
                                                     governed_catalog):
    """Found live: re-onboarding the existing notebook for the custom
    endpoint left OpenClaw on its previous connection."""
    (fake_env.state / "exec-output.json").write_text(json.dumps({"openclaw onboard": REPLACED}))
    creds = resolve(ab, profiles, custom_secrets)
    ab.ProfileApplier(ab.Shell(), config, creds).apply(profiles)
    calls = [" ".join(c) for c in fake_env.openshell_calls()]
    assert any("openclaw models auth activate openai:setup-df67c47c-d3f2-46f5-b698-c42390c67b5d --agent main"
               in c for c in calls)


@pytest.mark.parametrize("output", [
    "Onboarding complete",
    "Replacement credential saved but inactive.\nopenclaw models auth activate x;rm -rf / --agent main",
    REPLACED + "\nopenclaw models auth activate openai:setup-00000000-0000-0000-0000-000000000000 --agent main",
])
def test_replacement_parsing_is_strict(ab, output):
    assert ab.openclaw_replacement_profile(output) is None


def test_under_governance_a_provider_is_named_after_its_type(ab):
    """Found live: the governance interceptor compares a new sandbox's
    provider *names* with the vended profile ids, so `name: custom` with
    `type: custom-inference` is refused at sandbox create ("sandbox providers
    may only use vended provider profiles") while `brave`/`brave` passes."""
    files = profile_files("custom-inference")
    key = next(k for k in files if k.endswith("providers.yaml"))
    files[key] = files[key].replace("- name: custom-inference", "- name: custom", 1)
    sb_key = next(k for k in files if k.endswith("sandbox.yaml"))
    files[sb_key] = files[sb_key].replace("- custom-inference", "- custom").replace(
        "providerRef: custom-inference", "providerRef: custom")
    profiles = ab.parse_profiles(files)
    with pytest.raises(ab.InstallerError, match="must be named after its type 'custom-inference'"):
        ab.validate_profiles(profiles)
    # Shipped profiles all satisfy it.
    for name in ("custom-inference", "data-science"):
        ab.validate_profiles(ab.parse_profiles(profile_files(name)))


def test_reapply_replaces_saved_runtime_placeholder_with_provider_env_reference(
        ab, fake_env, config, profiles, custom_secrets, governed_catalog):
    """A reboot issues a new opaque OpenShell credential revision (#161).

    Persisting the old value in openclaw.json makes inference fail before it
    reaches the credential proxy. Keep a reference to the actual provider env
    name, including when repairing an existing sandbox in place.
    """
    creds = resolve(ab, profiles, custom_secrets)
    applier = ab.ProfileApplier(ab.Shell(), config, creds)
    applier.apply(profiles)
    state = fake_env.openshell_state()
    sb = state["sandboxes"]["default/openclaw"]
    key = "models.providers.custom-inference.apiKey"
    sb["openclawConfig"][key] = "openshell:resolve:env:v111_CUSTOM_INFERENCE_API_KEY"
    sb["openclawConfig"]["models.providers.user-choice.apiKey"] = "keep-user-choice"
    sb.setdefault("files", {})["notes.md"] = "preserve across reapply"
    fake_env.set_openshell_state(state)
    before = len(fake_env.openshell_calls())
    applier.apply(profiles)
    actual = fake_env.openshell_state()["sandboxes"]["default/openclaw"]
    assert actual["openclawConfig"][key] == {
        "source": "env", "provider": "default", "id": "CUSTOM_INFERENCE_API_KEY"}
    assert actual["openclawConfig"]["models.providers.user-choice.apiKey"] == "keep-user-choice"
    assert actual["files"]["notes.md"] == "preserve across reapply"
    assert not any(c[:2] == ["sandbox", "delete"]
                   for c in fake_env.openshell_calls()[before:])


def test_failed_credential_reference_write_stops_apply_before_agent_launch(
        ab, fake_env, config, profiles, custom_secrets, governed_catalog, monkeypatch):
    creds = resolve(ab, profiles, custom_secrets)
    applier = ab.ProfileApplier(ab.Shell(), config, creds)
    original = applier.cli
    launched = []

    def reject_reference(*args, **kwargs):
        if "# SAW: bind runtime credential references" in str(args[-1]):
            raise ab.InstallerError("credential reference write failed")
        return original(*args, **kwargs)

    monkeypatch.setattr(applier, "cli", reject_reference)
    monkeypatch.setattr(applier, "launch_openclaw", lambda *a, **kw: launched.append(True))
    with pytest.raises(ab.InstallerError, match="credential reference write failed"):
        applier.apply(profiles)
    assert not launched


def test_custom_route_uses_provider_ref_instead_of_stale_auth_profile(
        ab, fake_env, config, profiles, custom_secrets, governed_catalog):
    creds = resolve(ab, profiles, custom_secrets)
    applier = ab.ProfileApplier(ab.Shell(), config, creds)
    applier.apply(profiles)
    state = fake_env.openshell_state()
    saved = state["sandboxes"]["default/openclaw"]
    saved["openclawConfig"]["agents.entries.main.model"] = {
        "primary": "custom-inference/old@custom-inference:missing-after-reboot",
        "fallbacks": ["user-provider/model@user-provider:keep"]}
    saved["openclawAuthRefs"] = {"user-provider:keep": {"source": "env", "provider": "default", "id": "USER_KEY"}}
    fake_env.set_openshell_state(state)
    profile_id = "custom-inference:setup-00000000-0000-0000-0000-000000000001"
    output = ("Replacement credential saved but inactive.\n"
              f"openclaw models auth activate {profile_id} --agent main")
    (fake_env.state / "exec-output.json").write_text(json.dumps({"openclaw onboard": output}))
    applier.apply(profiles)
    actual = fake_env.openshell_state()["sandboxes"]["default/openclaw"]
    assert actual["openclawConfig"]["agents.entries.main.model"] == {
        "primary": f"custom-inference/{MODEL}",
        "fallbacks": ["user-provider/model@user-provider:keep"]}
    assert actual["openclawAuthRefs"] == saved["openclawAuthRefs"]
    plan = actual["credentialRefPlans"][-1]
    assert plan["scrubEnv"] is False
    assert plan["scrubAuthProfilesForProviderTargets"] is False
    assert [t["type"] for t in plan["targets"]] == ["models.providers.apiKey"]
    assert plan["targets"][0]["ref"]["id"] == "CUSTOM_INFERENCE_API_KEY"
    scripts = [str(c[-1]) for c in fake_env.openshell_calls() if c[:2] == ["sandbox", "exec"]]
    activation = next(text for text in scripts if f"openclaw models auth activate {profile_id}" in text)
    assert 'CUSTOM_API_KEY="$CUSTOM_INFERENCE_API_KEY" openclaw models auth activate' in activation
    migration = next(text for text in scripts if "# SAW: bind runtime credential references" in text)
    assert 'CUSTOM_API_KEY="$CUSTOM_INFERENCE_API_KEY" openclaw secrets apply' in migration
    gateway = next(text for text in scripts if "# providers: custom-inference" in text)
    assert f'export {ab.OPENCLAW_EXEC_ENV} CUSTOM_API_KEY="$CUSTOM_INFERENCE_API_KEY"' in gateway


@pytest.mark.parametrize("preflight_fails", [False, True])
def test_reference_plan_shell_validates_regular_file_and_cleans_up(ab, tmp_path, preflight_fails):
    """Run the generated shell against the native API's regular-JSON-file contract."""
    import os
    import subprocess
    import textwrap

    capture = tmp_path / "captured.jsonl"
    executable = tmp_path / "openclaw"
    executable.write_text(textwrap.dedent("""\
        #!/usr/bin/env python3
        import json, os, pathlib, stat, sys
        assert sys.argv[1:3] == ['secrets', 'apply']
        assert os.environ.get('CUSTOM_API_KEY') == 'current-issued-placeholder'
        path = pathlib.Path(sys.argv[sys.argv.index('--from') + 1])
        assert path.is_file()
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        plan = json.loads(path.read_text())
        assert [t['type'] for t in plan['targets']] == ['models.providers.apiKey']
        with open(os.environ['ISSUE161_TEST_CAPTURE'], 'a') as out:
            out.write(json.dumps({'dryRun': '--dry-run' in sys.argv, 'plan': plan}) + '\\n')
        if os.environ.get('ISSUE161_PREFLIGHT_FAIL') == '1' and '--dry-run' in sys.argv:
            raise SystemExit(1)
        """))
    executable.chmod(0o755)
    script = ab.openclaw_credential_ref_script(
        "custom-inference", "CUSTOM_INFERENCE_API_KEY", 'CUSTOM_API_KEY="$CUSTOM_INFERENCE_API_KEY"')
    script = script.replace("/sandbox/.openclaw/state", str(tmp_path))
    result = subprocess.run(['sh', '-c', script], capture_output=True, text=True,
                            env={**os.environ, 'PATH': str(tmp_path) + os.pathsep + os.environ['PATH'],
                                 'ISSUE161_TEST_CAPTURE': str(capture),
                                 'CUSTOM_INFERENCE_API_KEY': 'current-issued-placeholder',
                                 'CUSTOM_API_KEY': '',
                                 'ISSUE161_PREFLIGHT_FAIL': '1' if preflight_fails else '0'})
    assert (result.returncode != 0) == preflight_fails, result.stderr
    calls = [json.loads(line) for line in capture.read_text().splitlines()]
    assert [c['dryRun'] for c in calls] == ([True] if preflight_fails else [True, False])
    assert all(t['ref']['id'] == 'CUSTOM_INFERENCE_API_KEY' for t in calls[0]['plan']['targets'])
    assert not list(tmp_path.glob('saw-credential-ref.*'))


def test_a_thinking_level_marks_the_model_as_reasoning_and_sets_its_default(
        ab, fake_env, config, profiles, custom_secrets, governed_catalog):
    """OpenClaw offers only default/off for a custom model unless its entry
    says reasoning: true and lists the efforts; the level is then the model's
    default (a chat's /think still overrides it)."""
    for key in ("reasoning", "maxTokens", "contextWindow"):
        notebook(profiles).inference.pop(key, None)
    notebook(profiles).inference["thinking"] = "medium"
    creds = resolve(ab, profiles, custom_secrets)
    ab.ProfileApplier(ab.Shell(), config, creds).apply(profiles)
    state = fake_env.openshell_state()
    sb = state["sandboxes"]["default/openclaw"]
    model_id = f"custom-inference/{MODEL}"
    assert sb["openclawConfig"]["agents.defaults.models"][model_id] == {"params": {"thinking": "medium"}}
    # Onboarding wrote the model entry; a rerun marks it as a reasoning model.
    sb["openclawConfig"]["models.providers.custom-inference.models"] = [
        {"id": MODEL, "name": MODEL, "contextWindow": 128000}, {"id": "other"}]
    fake_env.set_openshell_state(state)
    ab.ProfileApplier(ab.Shell(), config, creds).apply(profiles)
    models = fake_env.openshell_state()["sandboxes"]["default/openclaw"]["openclawConfig"][
        "models.providers.custom-inference.models"]
    assert models == [{"id": MODEL, "name": MODEL, "contextWindow": 128000, "reasoning": True,
                       "compat": {"supportedReasoningEfforts": ["low", "medium", "high"]}},
                      {"id": "other"}]
    # off marks the model as not reasoning, so no reasoning_effort is sent.
    notebook(profiles).inference["thinking"] = "off"
    ab.ProfileApplier(ab.Shell(), config, resolve(ab, profiles, custom_secrets)).apply(profiles)
    cfg = fake_env.openshell_state()["sandboxes"]["default/openclaw"]["openclawConfig"]
    assert cfg["models.providers.custom-inference.models"][0] == {
        "id": MODEL, "name": MODEL, "contextWindow": 128000, "reasoning": False}
    assert cfg["agents.defaults.models"][model_id] == {"params": {"thinking": "off"}}
    # Removing the level stops it applying.
    del notebook(profiles).inference["thinking"]
    ab.ProfileApplier(ab.Shell(), config, resolve(ab, profiles, custom_secrets)).apply(profiles)
    assert fake_env.openshell_state()["sandboxes"]["default/openclaw"]["openclawConfig"][
        "agents.defaults.models"][model_id] == {}


def test_reasoning_false_keeps_the_thinking_default_and_sets_the_token_limits(
        ab, fake_env, config, profiles, custom_secrets, governed_catalog):
    """MODEL_REASONING=false with a thinking level: the level stays the
    model's default but no reasoning_effort is sent; maxTokens and
    contextWindow land on the model's entry."""
    creds = resolve(ab, profiles, custom_secrets)
    ab.ProfileApplier(ab.Shell(), config, creds).apply(profiles)
    state = fake_env.openshell_state()
    sb = state["sandboxes"]["default/openclaw"]
    sb["openclawConfig"]["models.providers.custom-inference.models"] = [
        {"id": MODEL, "name": MODEL, "contextWindow": 200000, "reasoning": True,
         "compat": {"supportedReasoningEfforts": ["low", "medium", "high"]}}]
    fake_env.set_openshell_state(state)
    ab.ProfileApplier(ab.Shell(), config, creds).apply(profiles)
    cfg = fake_env.openshell_state()["sandboxes"]["default/openclaw"]["openclawConfig"]
    assert cfg["models.providers.custom-inference.models"] == [
        {"id": MODEL, "name": MODEL, "contextWindow": 128000, "maxTokens": 32768, "reasoning": False}]
    assert cfg["agents.defaults.models"][f"custom-inference/{MODEL}"] == {"params": {"thinking": "high"}}


def test_cleared_settings_restore_the_model_entry(
        ab, fake_env, config, custom_secrets, governed_catalog):
    """Set, clear, reapply: a setting removed from the Secret gives the model
    entry its original value back (or removes a field it did not have), and
    a later apply leaves it alone. OpenClaw's onboarding keeps existing model
    metadata, so the installer has to undo its own overrides."""
    original = {"id": MODEL, "name": MODEL, "contextWindow": 200000, "reasoning": True,
                "compat": {"supportedReasoningEfforts": ["low", "medium", "high"]}}

    def apply():
        profiles = ab.parse_profiles(profile_files("custom-inference"))
        ab.ProfileApplier(ab.Shell(), config, resolve(ab, profiles, custom_secrets)).apply(profiles)
        return fake_env.openshell_state()["sandboxes"]["default/openclaw"]

    apply()
    state = fake_env.openshell_state()
    state["sandboxes"]["default/openclaw"]["openclawConfig"][
        "models.providers.custom-inference.models"] = [dict(original), {"id": "other"}]
    fake_env.set_openshell_state(state)
    sb = apply()
    assert sb["openclawConfig"]["models.providers.custom-inference.models"][0] == {
        "id": MODEL, "name": MODEL, "contextWindow": 128000, "maxTokens": 32768, "reasoning": False}

    for key in ("thinking", "reasoning", "max_tokens", "context_window"):
        (custom_secrets / "inference" / key).unlink()
    sb = apply()
    cfg = sb["openclawConfig"]
    assert cfg["models.providers.custom-inference.models"] == [original, {"id": "other"}]
    assert cfg["agents.defaults.models"][f"custom-inference/{MODEL}"] == {}
    assert json.loads(sb["files"][".openclaw/saw-model-settings.json"]) == {}
    assert apply()["openclawConfig"]["models.providers.custom-inference.models"] == [original, {"id": "other"}]


def test_clearing_one_setting_keeps_the_others(ab, fake_env, config, custom_secrets, governed_catalog):
    """Only the removed setting is restored; a field the model entry did not
    have before is removed rather than left at the old override."""
    def apply():
        profiles = ab.parse_profiles(profile_files("custom-inference"))
        ab.ProfileApplier(ab.Shell(), config, resolve(ab, profiles, custom_secrets)).apply(profiles)
        return fake_env.openshell_state()["sandboxes"]["default/openclaw"]["openclawConfig"]

    apply()
    state = fake_env.openshell_state()
    state["sandboxes"]["default/openclaw"]["openclawConfig"][
        "models.providers.custom-inference.models"] = [{"id": MODEL, "name": MODEL}]
    fake_env.set_openshell_state(state)
    assert apply()["models.providers.custom-inference.models"] == [
        {"id": MODEL, "name": MODEL, "contextWindow": 128000, "maxTokens": 32768, "reasoning": False}]
    (custom_secrets / "inference" / "max_tokens").unlink()
    assert apply()["models.providers.custom-inference.models"] == [
        {"id": MODEL, "name": MODEL, "contextWindow": 128000, "reasoning": False}]


@pytest.mark.parametrize("key,value", [("reasoning", "no"), ("maxTokens", 0),
                                       ("contextWindow", "big"), ("maxTokens", True)])
def test_bad_reasoning_or_token_limits_are_refused(ab, profiles, key, value):
    sb = notebook(profiles)
    sb.inference[key] = value
    assert ab.sandbox_inference_problems(sb, {"custom-inference": "custom-inference"})


@pytest.mark.parametrize("level", ["max", "Medium", 1])
def test_an_unknown_thinking_level_is_refused(ab, profiles, level):
    sb = notebook(profiles)
    sb.inference["thinking"] = level
    assert any("thinking must be one of" in p for p in ab.sandbox_inference_problems(sb, {"custom-inference": "custom-inference"}))


def test_an_unquoted_yaml_off_means_off(ab):
    """YAML 1.1 reads `thinking: off` as false; it still means off."""
    files = profile_files("custom-inference")
    key = next(k for k in files if k.endswith("__sandbox.yaml"))
    doc = yaml.safe_load(files[key])
    doc["spec"]["sandboxes"][0]["inference"]["thinking"] = "off"
    files[key] = yaml.safe_dump(doc).replace("thinking: 'off'", "thinking: off")
    assert notebook(ab.parse_profiles(files)).inference["thinking"] == "off"


def test_model_settings_left_out_of_the_secret_are_not_applied(ab, profiles, custom_secrets):
    """The settings are optional Secret inputs: an absent or empty key leaves
    the setting out, so OpenClaw keeps its own default."""
    (custom_secrets / "inference" / "thinking").unlink()
    (custom_secrets / "inference" / "max_tokens").write_text("\n")
    resolve(ab, profiles, custom_secrets)
    values = notebook(profiles).inference_values
    assert "thinking" not in values and "maxTokens" not in values
    assert (values["reasoning"], values["contextWindow"]) == (False, 128000)
    for key in ("reasoning", "context_window"):
        (custom_secrets / "inference" / key).unlink()
    profiles2 = ab.parse_profiles(profile_files("custom-inference"))
    resolve(ab, profiles2, custom_secrets)
    assert not set(ab.MODEL_SETTING_KEYS) & set(notebook(profiles2).inference_values)


@pytest.mark.parametrize("key,value", [("thinking", "max"), ("reasoning", "no"),
                                       ("max_tokens", "0"), ("context_window", "big")])
def test_bad_model_settings_in_the_secret_are_refused(ab, profiles, custom_secrets, key, value):
    (custom_secrets / "inference" / key).write_text(value + "\n")
    with pytest.raises(ab.InstallerError, match="inference"):
        resolve(ab, profiles, custom_secrets)


def test_the_secret_settings_are_optional_form_fields(ab, profiles):
    """Shipped as inputs, not literals: valid, and not required."""
    spec = notebook(profiles).inference
    for key in ab.MODEL_SETTING_KEYS:
        assert spec[key]["required"] is False
    assert not ab.sandbox_inference_problems(notebook(profiles), {"custom-inference": "custom-inference"})
