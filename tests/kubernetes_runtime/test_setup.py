"""Profile setup in container and Kata workspaces: the compiled sandbox command."""
import pytest

from saw_kubernetes.compiler import ContractError, compile_profile
from .test_runtime import mutate, sandbox, source  # noqa: F401 (fixture)

SETUP = {
    "files": [{"path": ".config/tool/config.json", "content": "{}\n"}],
    "before": [{"name": "configure.sh", "run": "#!/bin/sh\necho configured\n"}],
}


def _command(plan):
    return plan["workspaces"][0]["sandboxes"][0]["spec"]["command"]


def test_generic_setup_becomes_the_sandbox_command(source):
    sandbox(source, lambda sb: sb.update(setup=SETUP))
    command = _command(compile_profile(*source))
    assert command[:2] == ["sh", "-c"]
    script = command[2]
    assert "saw setup: before configure.sh" in script and "exec sleep infinity" in script
    assert "export SAW_SANDBOX=toolbox" in script and "export SAW_WORKSPACE=default" in script
    assert "SAW_INFERENCE" not in script
    # Files and scripts land in the retained workspace volume, the sandbox's home.
    assert script.index("export HOME=/sandbox/workspace") < script.index("saw setup: before")


def test_without_setup_the_command_is_unchanged(source):
    # Existing generic sandboxes keep their compiled plan.
    assert _command(compile_profile(*source)) == ["sh", "-c", "sleep infinity"]


def test_a_setup_change_changes_the_compiled_spec(source):
    sandbox(source, lambda sb: sb.update(setup=SETUP))
    first = compile_profile(*source)
    sandbox(source, lambda sb: sb.update(setup={**SETUP, "after": [{"name": "x.sh", "run": "echo x"}]}))
    assert compile_profile(*source)["revision"] != first["revision"]


@pytest.mark.parametrize("setup", [
    {"files": [{"path": "../x", "content": ""}]},
    {"before": [{"source": "scripts/a.sh"}]},
])
def test_invalid_setup_is_refused(source, setup):
    # The shared validation (setup_problems) rejects it before compiling.
    sandbox(source, lambda sb: sb.update(setup=setup))
    with pytest.raises(ContractError, match="schema or semantic validation"):
        compile_profile(*source)


def test_setup_on_an_openclaw_sandbox_is_refused(source):
    sandbox(source, lambda sb: sb.update(type="openclaw", setup={"before": [{"name": "a.sh", "run": "x"}]}))
    with pytest.raises(ContractError):
        compile_profile(*source)


def test_setup_gets_the_sandbox_inference_settings(source):
    url = "https://models.example.test/v1"
    source[1]["customInferenceURL"] = url
    source[1]["credentialBindings"] = [{"type": "custom-inference", "secret": "inference", "key": "api_key"}]
    mutate(source, "providers.yaml", lambda d: d["spec"]["providers"].append(
        {"name": "custom-inference", "type": "custom-inference", "credentialSecret": "inference"}))
    sandbox(source, lambda sb: sb.update(providers=["custom-inference"], setup=SETUP, inference={
        "providerRef": "custom-inference", "protocol": "openai", "baseUrl": url, "model": "org/model"}))
    script = _command(compile_profile(*source))[2]
    assert f"export SAW_INFERENCE_BASE_URL={url}" in script
    assert "export SAW_INFERENCE_MODEL=org/model" in script
    assert "export SAW_INFERENCE_PROTOCOL=openai" in script
    assert "export SAW_INFERENCE_KEY_ENV=CUSTOM_INFERENCE_API_KEY" in script


def test_setup_inference_keeps_the_keyed_https_rule(source):
    url = "http://models.example.test:8000/v1"
    source[1]["customInferenceURL"] = url
    source[1]["credentialBindings"] = [{"type": "custom-inference", "secret": "inference", "key": "api_key"}]
    mutate(source, "providers.yaml", lambda d: d["spec"]["providers"].append(
        {"name": "custom-inference", "type": "custom-inference", "credentialSecret": "inference"}))
    sandbox(source, lambda sb: sb.update(providers=["custom-inference"], setup=SETUP, inference={
        "providerRef": "custom-inference", "protocol": "openai", "baseUrl": url, "model": "org/model"}))
    with pytest.raises(ContractError, match="custom inference endpoint is not approved"):
        compile_profile(*source)


def test_the_shipped_opencode_profile_compiles(tmp_path, source):
    # charts/saw-bom/profiles/opencode, with its script inlined as the saw-bom
    # chart ships it.
    import shutil
    from pathlib import Path
    import yaml
    shipped = Path(__file__).resolve().parents[2] / "charts/saw-bom/profiles/opencode"
    root = tmp_path / "opencode"
    (root / "default").mkdir(parents=True)
    for name in ("workspace.yaml", "providers.yaml", "sandbox.yaml"):
        shutil.copy(shipped / "default" / name, root / "default" / name)
    path = root / "default" / "sandbox.yaml"
    doc = yaml.safe_load(path.read_text())
    coder = doc["spec"]["sandboxes"][0]
    run = (shipped / "default" / coder["setup"]["before"][0]["source"]).read_text()
    coder["setup"]["before"] = [{"name": "configure-opencode.sh", "run": run}]
    path.write_text(yaml.safe_dump(doc))
    url = "https://models.example.test/v1"
    config = dict(source[1], customInferenceURL=url,
                  modelInputs={"inference.model": "org/model"},
                  credentialBindings=[{"type": "custom-inference", "secret": "inference", "key": "api_key"}],
                  bindings={"default/coder": source[1]["bindings"]["default/toolbox"]})
    plan = compile_profile(root, config)
    sb = plan["workspaces"][0]["sandboxes"][0]
    assert sb["spec"]["template"]["image"] == coder["image"]
    script = sb["spec"]["command"][2]
    assert "saw setup: before configure-opencode.sh" in script
    assert f"export SAW_INFERENCE_BASE_URL={url}" in script
    assert "export SAW_INFERENCE_MODEL=org/model" in script
    assert "export SAW_INFERENCE_KEY_ENV=CUSTOM_INFERENCE_API_KEY" in script
    names = {p["metadata"]["name"] for p in plan["workspaces"][0]["providers"]}
    assert names == {"custom-inference", "opencode"}


def test_the_generic_home_is_the_one_the_runtime_policy_admits():
    # saw-runtime-policies admits HOME on a sandbox pod only with this value.
    from pathlib import Path
    from saw_kubernetes.compiler import GENERIC_HOME
    policy = (Path(__file__).resolve().parents[2] /
              "charts/saw-runtime-policies/templates/runtime-validation.yaml").read_text()
    assert f"e.name != 'HOME' || e.value == '{GENERIC_HOME}'" in policy
