"""Container workspaces apply the custom model's optional settings (thinking,
reasoning, maxTokens, contextWindow) the way the VM installer does.

Like the model, the runtime reads them from the workspace's public
modelInputs, never from the Secret. Unset settings leave the compiled startup
command exactly as before, so existing pods are not recreated.
"""
import json
import shutil
import subprocess

import pytest

from saw_kubernetes.compiler import ContractError, compile_profile
from .test_openclaw import agent
from .test_runtime import sandbox, source  # noqa: F401 (fixture)

SETTINGS = {"thinking": "thinking", "reasoning": "reasoning",
            "maxTokens": "max_tokens", "contextWindow": "context_window"}


def declare_settings(source):
    """The shipped custom-inference profile's optional inputs."""
    sandbox(source, lambda s: s["inference"].update({
        name: {"secretKeyRef": {"name": "inference", "key": key}, "required": False}
        for name, key in SETTINGS.items()}))


def compiled(source, **inputs):
    source[1].setdefault("modelInputs", {}).update(
        {f"inference.{SETTINGS[name]}": value for name, value in inputs.items()})
    return compile_profile(*source)["workspaces"][0]["sandboxes"][0]["spec"]["command"]


def openclaw_config(command):
    """Run the startup script's config builder (the JS before it writes)."""
    if not shutil.which("node"):
        pytest.skip("node is required to execute the compiled startup")
    js = command[2].split("<<'JS'\n", 1)[1].split("\nJS\n", 1)[0]
    js = js.split("const target = process.env.OPENCLAW_CONFIG_PATH;", 1)[0]
    # As the startup runs it: `node - "$1"` (the model is process.argv[2]).
    done = subprocess.run(["node", "-", command[-1]], input=js + "\nconsole.log(JSON.stringify(config));",
                          capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def model_entry(config):
    (provider,) = config["models"]["providers"].values()
    (entry,) = provider["models"]
    return entry


def test_no_settings_leaves_the_startup_command_unchanged(source):
    agent(source, "custom-inference", "org/model")
    before = compiled(source)
    declare_settings(source)
    assert compiled(source) == before, "declared but unset settings must not change the pod"
    config = openclaw_config(before)
    assert model_entry(config) == {"id": "org/model", "name": "org/model"}
    assert "models" not in config["agents"]["defaults"]


def test_settings_reach_the_model_entry_and_thinking_default(source):
    agent(source, "custom-inference", "org/model")
    declare_settings(source)
    config = openclaw_config(compiled(source, thinking="high", reasoning="false",
                                      maxTokens="32768", contextWindow="128000"))
    assert model_entry(config) == {"id": "org/model", "name": "org/model", "maxTokens": 32768,
                                   "contextWindow": 128000, "reasoning": False}
    (selected, choice), = config["agents"]["defaults"]["models"].items()
    assert selected.endswith("/org/model") and selected == config["agents"]["defaults"]["model"]["primary"]
    assert choice == {"params": {"thinking": "high"}}


def test_a_thinking_level_alone_marks_the_model_reasoning(source):
    """As on the VM: no explicit reasoning flag, a level other than off."""
    agent(source, "custom-inference", "org/model")
    declare_settings(source)
    entry = model_entry(openclaw_config(compiled(source, thinking="Medium")))
    assert entry["reasoning"] is True
    assert entry["compat"] == {"supportedReasoningEfforts": ["low", "medium", "high"]}
    entry = model_entry(openclaw_config(compiled(source, thinking="off")))
    assert entry["reasoning"] is False and "compat" not in entry


@pytest.mark.parametrize("name,value", [("thinking", "max"), ("reasoning", "yes"), ("maxTokens", "0"),
                                        ("contextWindow", "big"), ("maxTokens", "$(id)")])
def test_invalid_settings_are_refused(source, name, value):
    agent(source, "custom-inference", "org/model")
    declare_settings(source)
    with pytest.raises(ContractError):
        compiled(source, **{name: value})


def test_only_declared_settings_are_read(source):
    """A modelInputs key the profile does not reference is ignored."""
    agent(source, "custom-inference", "org/model")
    before = compiled(source)
    assert compiled(source, thinking="high") == before
