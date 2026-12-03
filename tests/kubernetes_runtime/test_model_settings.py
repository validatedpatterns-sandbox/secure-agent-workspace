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


def mutable(source):
    """A lifecycle workspace: the model (and its settings) come from the gate."""
    import base64
    key = base64.b64encode(bytes.fromhex("302a300506032b6570032100") + bytes(range(32))).decode()
    source[1]["bindings"]["default/toolbox"]["toolGate"] = {
        "ownerLogin": "alice", "receiptKey": key, "modelSelector": True,
        "trusted": {"claimName": "saw-gate-test", "uid": "gate-uid", "readOnly": True},
        "audit": {"claimName": "saw-audit-test", "uid": "audit-uid", "readOnly": False}}


def config_from_gate(command, selection):
    """Run the startup's config builder with `selection` as the gate's model.json."""
    if not shutil.which("node"):
        pytest.skip("node is required to execute the compiled startup")
    js = command[2].split("<<'JS'\n", 1)[1].split("\nJS\n", 1)[0]
    js = js.split("const target = process.env.OPENCLAW_CONFIG_PATH;", 1)[0]
    js = js.split("// Best-effort audit", 1)[0].split("const root =", 1)[0]  # stop before the gate preflight
    js = js.replace("fs.readFileSync('/sandbox/.saw/trusted/model.json','utf8')", json.dumps(json.dumps(selection)))
    done = subprocess.run(["node", "-"], input=js + "\nconsole.log(JSON.stringify(config));",
                          capture_output=True, text=True)
    return done.returncode, (json.loads(done.stdout) if done.returncode == 0 else done.stderr)


def test_mutable_model_settings_follow_each_publication(source):
    """create -> update -> clear: the compiled command is stable (it holds the
    enrollment-time values only for validation) and OpenClaw gets the settings
    published with the current selection."""
    agent(source, "custom-inference", "org/model")
    declare_settings(source)
    mutable(source)
    command = compiled(source, thinking="high", maxTokens="32768")
    selections = [{"thinking": "high", "maxTokens": 32768}, {"thinking": "high", "maxTokens": 16384}, {}]
    entries = []
    for generation, settings in enumerate(selections, 1):
        code, config = config_from_gate(command, {"generation": generation, "model": "org/model",
                                                  "settings": settings})
        assert code == 0, config
        entries.append((model_entry(config), config["agents"]["defaults"].get("models")))
    assert entries[0][0]["maxTokens"] == 32768 and entries[0][0]["reasoning"] is True
    assert entries[1][0]["maxTokens"] == 16384
    assert list(entries[1][1].values()) == [{"params": {"thinking": "high"}}]
    assert entries[2] == ({"id": "org/model", "name": "org/model"}, None), "cleared settings use the defaults"


def test_mutable_model_keeps_literal_settings_and_rejects_bad_publications(source):
    agent(source, "custom-inference", "org/model")
    declare_settings(source)
    sandbox(source, lambda s: s["inference"].update(contextWindow=128000))
    mutable(source)
    command = compiled(source)
    code, config = config_from_gate(command, {"generation": 1, "model": "org/model", "settings": {"reasoning": False}})
    assert code == 0, config
    assert model_entry(config) == {"id": "org/model", "name": "org/model", "contextWindow": 128000, "reasoning": False}
    for bad in [{"thinking": "max"}, {"maxTokens": "16384"}, {"maxTokens": 0}, {"temperature": 1}, []]:
        code, _ = config_from_gate(command, {"generation": 1, "model": "org/model", "settings": bad})
        assert code != 0, bad
