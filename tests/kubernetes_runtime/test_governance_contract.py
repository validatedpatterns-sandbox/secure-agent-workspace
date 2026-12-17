"""Execute the real Rust admission guard over the real Helm/compiler output."""
import copy
import json
import os
import shutil
import subprocess

import pytest
import yaml

from saw_kubernetes import compile_profile_files
from saw_kubernetes.core import shared
from saw_kubernetes.harness import read_bundles
from .profile_fixtures import ROOT, briefing_inputs, browser_slot


def _opencode_driver():
    """The shipped opencode profile (a generic sandbox), compiled as the
    runtime compiles it: only the workspace volume."""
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
                  bindings={"default/coder": {
                      "workspace": {"claimName": "workspace-coder", "uid": "pvc-uid", "readOnly": False},
                      "resources": {"limits": {"cpu": "2", "memory": "4Gi"}},
                  }})
    return compile_profile_files(files, config)["workspaces"][0]["sandboxes"][0]["spec"]["template"]["driver_config"]


def _notebook_driver(config):
    rendered = subprocess.check_output(["helm", "template", "fixture", str(ROOT / "charts/saw-bom"),
        "--set", "profiles[0]=data-science", "--set", "harnessEnabled=true",
        "--set", "webSearch.enabled=false"], text=True)
    files = yaml.safe_load(rendered)["data"]
    # The enrollment selects only the default workspace within data-science.
    files = {key: value for key, value in files.items()
             if not key.startswith("profiles__") or key.startswith("profiles__data-science__default__")}
    _, raw, index = shared.split_bom_files(files)
    bundle = read_bundles(raw, index)["ds-default"]
    slot = browser_slot()
    slot["toolGate"]["harness"] = {"name": bundle.name, "digest": bundle.digest}
    config = dict(config, bindings={"default/notebook": slot},
                  credentialBindings=[{"type": "nvidia", "secret": "inference", "key": "api_key"}])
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
        assert len(driver["kubernetes"]["containers"]["agent"]["volume_mounts"]) == 5 + additional
        valid.append(driver)
    # The default gate without receipts (localAudit) must pass the same guard.
    local = copy.deepcopy(config)
    gate = local["bindings"]["personal-assistant/assistant"]["toolGate"]
    del gate["receiptKey"]
    gate["localAudit"] = True
    valid.append(compile_profile_files(files, local)["workspaces"][0]["sandboxes"][0]["spec"]["template"]["driver_config"])
    # A generic sandbox (the opencode profile): only the workspace volume.
    valid.append(_opencode_driver())
    notebook = _notebook_driver(config)
    assert len(notebook["kubernetes"]["volumes"]) == 3
    assert len(notebook["kubernetes"]["containers"]["agent"]["volume_mounts"]) == 4
    valid.append(notebook)
    invalid = []
    for index, field, value in [
        (3,"name","saw-workspace"), (3,"read_only",False), (3,"mount_path","/etc"),
        (3,"sub_path","bundle"), (3,"sub_path","harness-../outside"),
        (3,"sub_path","harness-"+"g"*64), (3,"sub_path","harness-"+"a"*63),
        (3,"extra",True), (4,"name","saw-audit"), (4,"sub_path","other"),
        (4,"read_only",True), (4,"mount_path","/sandbox/harness"),
    ]:
        driver = copy.deepcopy(valid[0])
        driver["kubernetes"]["containers"]["agent"]["volume_mounts"][index][field] = value
        invalid.append(driver)
    for index in (3, 4):
        driver = copy.deepcopy(valid[0])
        mounts = driver["kubernetes"]["containers"]["agent"]["volume_mounts"]
        if index == 3:
            mounts.pop(index)  # Writable briefing alias alone.
        else:
            mounts.append(copy.deepcopy(mounts[index]))  # A third alias.
        invalid.append(driver)
    for field, value in [
        ("name", "saw-audit"), ("mount_path", "/sandbox/workspace/harness"), ("read_only", False),
        ("sub_path", "harness-" + "A" * 64), ("sub_path", "harness-" + "a" * 65), ("sub_path", "bundle"),
    ]:
        driver = copy.deepcopy(notebook)
        driver["kubernetes"]["containers"]["agent"]["volume_mounts"][3][field] = value
        invalid.append(driver)
    for claim in ["workspace-fixture", "saw-audit-fixture"]:
        driver = copy.deepcopy(notebook)
        driver["kubernetes"]["volumes"][1]["persistent_volume_claim"]["claim_name"] = claim
        invalid.append(driver)
    driver = copy.deepcopy(notebook)
    driver["kubernetes"]["volumes"][1]["persistent_volume_claim"]["read_only"] = False
    driver["kubernetes"]["containers"]["agent"]["volume_mounts"][1]["read_only"] = False
    invalid.append(driver)
    driver = copy.deepcopy(notebook)
    del driver["kubernetes"]["volumes"][1:3]
    del driver["kubernetes"]["containers"]["agent"]["volume_mounts"][1:3]
    invalid.append(driver)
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
