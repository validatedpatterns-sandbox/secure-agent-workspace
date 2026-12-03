"""The opencode example profile: a generic sandbox on the OpenShell community
base image, configured by a setup script from the profile."""
import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from helm_cache import run_helm

ROOT = Path(__file__).resolve().parents[2]
CHART = ROOT / "charts" / "saw-bom"
PROFILE = CHART / "profiles" / "opencode" / "default"
CORE = ROOT / "charts" / "openshell-saw" / "files" / "installer" / "saw_core.py"
SHIPPED = ROOT / "charts" / "governance-policy" / "profiles" / "opencode.yaml"
CUSTOM_INFERENCE = [ROOT / "overrides" / "governance-profiles" / "custom-inference.yaml",
                    ROOT / "charts" / "governance-policy" / "profiles" / "examples" / "custom-inference.yaml"]
HELM = shutil.which("helm")
NODE = shutil.which("node")
OPENCODE_BINARIES = {"/usr/lib/node_modules/opencode-ai/bin/.opencode", "/usr/local/bin/opencode"}


@pytest.fixture(scope="module")
def core():
    spec = importlib.util.spec_from_file_location("saw_core_opencode", CORE)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _sandbox(docs):
    sandboxes = yaml.safe_load(docs["profiles__opencode__default__sandbox.yaml"])["spec"]["sandboxes"]
    return next(s for s in sandboxes if s["name"] == "coder")


@pytest.mark.ci_external
@pytest.mark.skipif(not HELM, reason="helm is not installed")
def test_the_rendered_profile_is_valid_and_inlines_its_script(core):
    result = run_helm([HELM, "template", "t", str(CHART), "-n", "saw-bob",
                       "--set", "profiles[0]=opencode"],
                      capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    [cm] = [d for d in yaml.safe_load_all(result.stdout) if d]
    files = {k: v for k, v in cm["data"].items() if k.startswith("profiles__opencode__")}
    assert set(files) == {f"profiles__opencode__default__{n}.yaml"
                          for n in ("workspace", "providers", "sandbox")}
    profiles = core.parse_profiles(files, strict=True)
    core.validate_profiles(profiles, known_profiles={"opencode"}, governed=True)  # raises on errors
    coder = _sandbox(files)
    script = (PROFILE / "scripts" / "configure-opencode.sh").read_text()
    assert coder["type"] == "generic" and "@sha256:" in coder["image"]
    assert coder["setup"] == {"before": [{"name": "configure-opencode.sh", "run": script}]}
    assert core.setup_problems(coder["setup"]) == []


def test_opencode_binaries_may_reach_the_model_and_its_own_hosts():
    shipped = yaml.safe_load(SHIPPED.read_text())
    assert "credentials" not in shipped, "the opencode profile is keyless"
    assert {e["host"] for e in shipped["endpoints"]} == {"registry.npmjs.org", "opencode.ai"}
    assert all(e["access"] == "read-only" for e in shipped["endpoints"])
    assert OPENCODE_BINARIES <= set(shipped["binaries"])
    for path in CUSTOM_INFERENCE:
        assert OPENCODE_BINARIES <= set(yaml.safe_load(path.read_text())["binaries"]), path


@pytest.mark.skipif(not NODE, reason="node is not installed")
def test_the_setup_script_writes_the_opencode_config(tmp_path):
    env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path),
           "SAW_INFERENCE_BASE_URL": "https://llm.example.com/v1",
           "SAW_INFERENCE_MODEL": "qwen3-32b",
           "SAW_INFERENCE_KEY_ENV": "CUSTOM_INFERENCE_API_KEY"}
    subprocess.run(["sh", str(PROFILE / "scripts" / "configure-opencode.sh")],
                   env=env, check=True, capture_output=True, text=True)
    config = json.loads((tmp_path / ".config" / "opencode" / "opencode.json").read_text())
    assert config["model"] == "saw/qwen3-32b"
    provider = config["provider"]["saw"]
    assert provider["npm"] == "@ai-sdk/openai-compatible"
    assert provider["options"] == {"baseURL": "https://llm.example.com/v1",
                                   "apiKey": "{env:CUSTOM_INFERENCE_API_KEY}"}
    assert provider["models"] == {"qwen3-32b": {"name": "qwen3-32b"}}


def test_the_setup_script_fails_without_an_endpoint(tmp_path):
    result = subprocess.run(["sh", str(PROFILE / "scripts" / "configure-opencode.sh")],
                            env={"PATH": os.environ["PATH"], "HOME": str(tmp_path)},
                            capture_output=True, text=True)
    assert result.returncode != 0 and "no inference endpoint" in result.stderr


def _configure(home, model="qwen3-32b", url="https://llm.example.com/v1"):
    env = {"PATH": os.environ["PATH"], "HOME": str(home), "SAW_INFERENCE_BASE_URL": url,
           "SAW_INFERENCE_MODEL": model, "SAW_INFERENCE_KEY_ENV": "CUSTOM_INFERENCE_API_KEY"}
    return subprocess.run(["sh", str(PROFILE / "scripts" / "configure-opencode.sh")],
                          env=env, capture_output=True, text=True, check=True)


@pytest.mark.skipif(not NODE, reason="node is not installed")
def test_the_setup_script_keeps_what_the_user_added(tmp_path):
    path = tmp_path / ".config" / "opencode" / "opencode.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({
        "share": "manual", "theme": "dark", "mcp": {"local": {"type": "local"}},
        "model": "saw/old-model",
        "provider": {"other": {"npm": "x"},
                     "saw": {"options": {"baseURL": "https://stale.example/v1", "timeout": 600000},
                             "models": {"extra": {"name": "extra"}}}}}))
    _configure(tmp_path)
    config = json.loads(path.read_text())
    assert config["theme"] == "dark" and config["mcp"] == {"local": {"type": "local"}}
    assert config["share"] == "manual" and config["autoupdate"] is False
    assert config["provider"]["other"] == {"npm": "x"}
    saw = config["provider"]["saw"]
    # SAW's own: endpoint and key reference are reset; the user's options stay.
    assert saw["options"] == {"baseURL": "https://llm.example.com/v1", "timeout": 600000,
                              "apiKey": "{env:CUSTOM_INFERENCE_API_KEY}"}
    assert set(saw["models"]) == {"extra", "qwen3-32b"}
    assert config["model"] == "saw/qwen3-32b"   # a saw/ default follows the registration
    # A model the user picked from another provider is kept.
    config["model"] = "other/their-model"
    path.write_text(json.dumps(config))
    _configure(tmp_path)
    assert json.loads(path.read_text())["model"] == "other/their-model"


@pytest.mark.skipif(not NODE, reason="node is not installed")
def test_an_unreadable_config_is_kept_aside(tmp_path):
    path = tmp_path / ".config" / "opencode" / "opencode.json"
    path.parent.mkdir(parents=True)
    path.write_text("{not json")
    result = _configure(tmp_path)
    assert (path.parent / "opencode.json.invalid").read_text() == "{not json"
    assert json.loads(path.read_text())["model"] == "saw/qwen3-32b"
    assert "kept the unreadable" in result.stderr
