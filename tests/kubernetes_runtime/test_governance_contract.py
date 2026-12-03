"""Execute the real Rust admission guard over the real Helm/compiler output."""
import copy
import json
import os
import shutil
import subprocess

import pytest

from saw_kubernetes import compile_profile_files
from .profile_fixtures import ROOT, briefing_inputs


def _opencode_driver():
    """The shipped opencode profile (a generic sandbox), compiled as the
    runtime compiles it: the workspace volume at /sandbox and nothing else."""
    import yaml
    root = ROOT / "charts/saw-bom/profiles/opencode/default"
    files = {f"profiles__opencode__default__{name}": (root / name).read_text()
             for name in ("workspace.yaml", "providers.yaml", "sandbox.yaml")}
    key = "profiles__opencode__default__sandbox.yaml"
    doc = yaml.safe_load(files[key])
    coder = doc["spec"]["sandboxes"][0]
    coder["setup"]["before"] = [{"name": "configure-opencode.sh",
                                 "run": (root / coder["setup"]["before"][0]["source"]).read_text()}]
    files[key] = yaml.safe_dump(doc)
    _, config = briefing_inputs()
    config = dict(config, customInferenceURL="https://models.example.test/v1",
                  modelInputs={"inference.model": "org/model"},
                  credentialBindings=[{"type": "custom-inference", "secret": "inference", "key": "api_key"}],
                  bindings={"default/coder": {"workspace": {
                      "claimName": "workspace-coder", "uid": "pvc-uid", "readOnly": False}}})
    config.pop("browser", None)
    return compile_profile_files(files, config)["workspaces"][0]["sandboxes"][0]["spec"]["template"]["driver_config"]


def test_compiler_harness_output_and_tampering_against_rust_guard(tmp_path):
    if not shutil.which("cargo"):
        if os.environ.get("SAW_REQUIRE_RUST_TESTS") == "1":
            pytest.fail("cargo is required by this CI job")
        pytest.skip("cargo is required for the compiler/governance contract test")
    files, config = briefing_inputs()
    valid = []
    for additional in (0, 16):
        slot = config["bindings"]["personal-assistant/assistant"]
        slot["mounts"] = [{"claimName":f"data-{i}", "uid":f"uid-{i}", "readOnly":True,
                           "mountPath":f"/data/{i}"} for i in range(additional)]
        driver = compile_profile_files(files, config)["workspaces"][0]["sandboxes"][0]["spec"]["template"]["driver_config"]
        assert len(driver["kubernetes"]["volumes"]) == 3 + additional
        # The workspace (/sandbox), gate and audit, the harness alias, then data.
        assert len(driver["kubernetes"]["containers"]["agent"]["volume_mounts"]) == 4 + additional
        assert driver["kubernetes"]["containers"]["agent"]["volume_mounts"][0]["mount_path"] == "/sandbox"
        valid.append(driver)
    # The default gate without receipts (localAudit) must pass the same guard.
    local = copy.deepcopy(config)
    gate = local["bindings"]["personal-assistant/assistant"]["toolGate"]
    del gate["receiptKey"]
    gate["localAudit"] = True
    valid.append(compile_profile_files(files, local)["workspaces"][0]["sandboxes"][0]["spec"]["template"]["driver_config"])
    # A generic sandbox: only the workspace volume, at /sandbox.
    generic = _opencode_driver()
    assert generic["kubernetes"]["containers"]["agent"]["volume_mounts"] == [
        {"name": "saw-workspace", "mount_path": "/sandbox", "read_only": False}]
    valid.append(generic)
    invalid = []
    for index, field, value in [
        (3,"name","saw-workspace"), (3,"read_only",False), (3,"mount_path","/etc"),
        (3,"sub_path","bundle"), (3,"sub_path","harness-../outside"),
        (3,"sub_path","harness-"+"g"*64), (3,"sub_path","harness-"+"a"*63),
        (3,"extra",True), (0,"mount_path","/sandbox/workspace"), (0,"read_only",True),
    ]:
        driver = copy.deepcopy(valid[0])
        driver["kubernetes"]["containers"]["agent"]["volume_mounts"][index][field] = value
        invalid.append(driver)
    # A second harness alias, or the retired /sandbox/briefing alias.
    for extra in ("harness", "briefing"):
        driver = copy.deepcopy(valid[0])
        mounts = driver["kubernetes"]["containers"]["agent"]["volume_mounts"]
        mounts.append(copy.deepcopy(mounts[3]) if extra == "harness" else
                      {"name": "saw-workspace", "mount_path": "/sandbox/briefing",
                       "read_only": False, "sub_path": "briefing"})
        invalid.append(driver)
    generic = copy.deepcopy(valid[-1])
    generic["kubernetes"]["containers"]["agent"]["volume_mounts"][0]["mount_path"] = "/sandbox/workspace"
    invalid.append(generic)
    extension = ROOT/"image-builder-charts/helm/governance-interceptor-image/files/saw-extension/driver_config.rs"
    (tmp_path/"src").mkdir()
    (tmp_path/"Cargo.toml").write_text('[package]\nname="compiler-guard-contract"\nversion="0.1.0"\nedition="2021"\n[dependencies]\nserde_json="1"\n')
    (tmp_path/"src/lib.rs").write_text("""
use std::collections::HashMap;
use serde_json::Value;
struct InterceptorResult { allowed: bool }
fn allow() -> InterceptorResult { InterceptorResult { allowed: true } }
fn deny(_: &str) -> InterceptorResult { InterceptorResult { allowed: false } }
mod driver {
""" + extension.read_text() + """
#[test]
fn compiled_harness_contract() {
    let principal = HashMap::from([("kind".into(),"user".into()), ("provider".into(),"mtls".into()),
                                   ("roles".into(),"openshell-admin".into())]);
""" + '\n'.join(
        '    assert_eq!(validate_driver_config(Some(&serde_json::from_str::<Value>(r#"'
        + json.dumps(driver) + '"#).unwrap()), &principal).allowed, ' + str(allowed).lower() + ');'
        for allowed, drivers in [(True, valid), (False, invalid)] for driver in drivers
    ) + "\n}\n}\n")
    result = subprocess.run(["cargo","test","--offline","--manifest-path",str(tmp_path/"Cargo.toml")],
                            capture_output=True, text=True)
    if result.returncode and ("no matching package named" in result.stderr or
            "attempting to make an HTTP request, but --offline was specified" in result.stderr):
        if os.environ.get("SAW_REQUIRE_RUST_TESTS") == "1":
            pytest.fail("fetch serde_json before running the required Rust contract test")
        pytest.skip("serde_json is not cached; run with the CI Rust toolchain")
    assert result.returncode == 0, result.stdout + result.stderr
