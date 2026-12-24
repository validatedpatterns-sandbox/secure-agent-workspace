import base64
import copy
import gzip
import hashlib
import json

import pytest

from saw_kubernetes import ContractError, Reconciler, compile_profile_files
from saw_kubernetes.confidential import credential_bindings, placement_digest, verify_runtime, verify_launches, ConfidentialError
from .profile_fixtures import fixture_inputs
from .test_runtime import FakeGateway


def approved():
    files, cfg = fixture_inputs()
    cfg.update(mode="kata", workloadRuntimeClass="saw-kata",
               workloadRuntimeClassUID="12345678-1234-1234-1234-123456789012",
               workloadRuntimeClassDigest="1" * 64)
    identity = [cfg["ownerID"], "https://issuer.example", cfg["ownerSubject"], "0123456789abcdef", "supervisor", "inference"]
    resource = "saw-cc-" + hashlib.sha256(json.dumps(identity, separators=(",", ":")).encode()).hexdigest()[:56]
    cfg["confidential"] = {"hardware": "amd-snp", "runtimeClass": {
        "name": "kata-cc", "uid": "runtime-id", "sha256": "2" * 64},
        "ownerIssuer": identity[1], "registrationID": identity[3], "initdataSHA256": "3" * 64,
        "bindings": [{"secret": "inference", "key": "api_key", "type": "custom-inference",
                      "uri": f"kbs:///default/{resource}/value"}]}
    return files, cfg


def test_compiler_keeps_only_the_reference_and_preserves_generic_setup():
    files, cfg = approved()
    plan = compile_profile_files(files, cfg)
    provider = plan["workspaces"][0]["providers"][0]
    assert "credentialRef" not in provider
    assert provider["confidentialCredentialRef"]["uri"].startswith("kbs:///default/saw-cc-")
    assert "fixture/model" in json.dumps(plan)  # existing model/setup contract


@pytest.mark.parametrize("field,value", [("registrationID", "f" * 16), ("ownerIssuer", "https://other.example"),
                                        ("hardware", "unknown")])
def test_wrong_registration_or_source_cannot_reuse_a_resource(field, value):
    files, cfg = approved()
    cfg["confidential"][field] = value
    with pytest.raises(ContractError, match="confidential"):
        compile_profile_files(files, cfg)


def test_reconciler_hands_uri_to_gateway_without_reading_a_secret(tmp_path):
    files, cfg = approved()
    plan = compile_profile_files(files, cfg)
    ws = plan["workspaces"][0]
    provider = ws["providers"][0]
    class RevisionGateway(FakeGateway):
        def call(self, method, request):
            reply = super().call(method, request)
            if method == "CreateProvider":
                reply["provider"]["metadata"]["resource_version"] = "1"
            return reply
    gateway = RevisionGateway()
    def forbidden(*_):
        pytest.fail("confidential path read a provider Secret")
    core = Reconciler(gateway, tmp_path / "ledger", lambda _: None, read_credential=forbidden)
    core.credential_env[provider["type"]] = "CUSTOM_INFERENCE_API_KEY"
    core._apply_provider(ws, provider, plan, {}, 1, [])
    created = gateway.providers[(ws["name"], provider["metadata"]["name"])]
    assert created["credentials"] == {"CUSTOM_INFERENCE_API_KEY": provider["confidentialCredentialRef"]["uri"]}


def test_mixed_plaintext_or_refresh_contract_fails_before_reading(tmp_path):
    files, cfg = approved()
    plan = compile_profile_files(files, cfg)
    ws = plan["workspaces"][0]
    provider = copy.deepcopy(ws["providers"][0])
    provider["credentialRef"] = {"secret": "legacy", "key": "api_key"}
    with pytest.raises(ContractError, match="fallback"):
        Reconciler(FakeGateway(), tmp_path, lambda _: None)._apply_provider(ws, provider, plan, {}, 1, [])


def test_operator_runtime_identity_and_effective_placement_are_pinned():
    runtime = {"metadata": {"name": "kata-cc", "uid": "operator-runtime"}, "handler": "kata-snp",
               "scheduling": {"nodeSelector": {"amd.feature.node.kubernetes.io/snp": "true"}},
               "overhead": {"podFixed": {"memory": "350Mi"}}}
    approval = {"name": "kata-cc", "uid": "operator-runtime", "sha256": placement_digest(runtime)}
    verify_runtime(approval, runtime, "amd-snp")
    for change in ("handler", "uid", "placement"):
        changed = copy.deepcopy(runtime)
        if change == "handler": changed["handler"] = "kata"
        elif change == "uid": changed["metadata"]["uid"] = "replacement"
        else: changed["scheduling"]["nodeSelector"] = {}
        with pytest.raises(ConfidentialError):
            verify_runtime(approval, changed, "amd-snp")


def launch_approval():
    _, cfg = approved()
    conf = cfg["confidential"]
    raw = b'algorithm="sha256"\n[data]\n"policy.rego"="reviewed OCI policy fixture"\n'
    conf["initdataSHA256"] = hashlib.sha256(raw).hexdigest()
    binding, = conf["bindings"]
    native = {"schemaVersion": 2, "owner": "alice", "registration": conf["registrationID"], "bindings": {
        "CUSTOM_INFERENCE_API_KEY": {"valueFormat": "raw", "resource": binding["uri"].removeprefix("kbs:///"), "key": binding["key"]}}}
    launches = {"default/notebook": {"image": "example.test/supervisor@sha256:" + "a" * 64,
        "init_data": base64.b64encode(gzip.compress(raw, mtime=0)).decode(),
        "bootstrap_json": json.dumps({"schemaVersion": 2, "nativeCredentials": native})}}
    return conf, launches


def test_enrollment_checks_the_actual_measured_bytes_and_native_binding():
    conf, launches = launch_approval()
    verify_launches(conf, launches, {"default/notebook": {}}, "alice")


@pytest.mark.parametrize("damage", ["invalid-deflate-block", "truncated-footer"])
def test_enrollment_rejects_unreadable_compressed_launch(damage):
    conf, launches = launch_approval()
    launch = launches["default/notebook"]
    compressed = bytearray(base64.b64decode(launch["init_data"]))
    if damage == "invalid-deflate-block":
        deflate_start = 10
        invalid_block_type = 0b110
        compressed[deflate_start] |= invalid_block_type
    else:
        del compressed[-1:]
    launch["init_data"] = base64.b64encode(compressed).decode()

    with pytest.raises(ConfidentialError, match="launch bytes do not match"):
        verify_launches(conf, launches, {"default/notebook": {}}, "alice")


@pytest.mark.parametrize("change", ["owner", "registration", "resource", "legacy-format", "bytes", "slot"])
def test_enrollment_rejects_changed_measured_launch_or_registration(change):
    conf, launches = launch_approval()
    launch = launches["default/notebook"]
    bootstrap = json.loads(launch["bootstrap_json"])
    native = bootstrap["nativeCredentials"]
    if change == "owner": native["owner"] = "bob"
    elif change == "registration": native["registration"] = "f" * 16
    elif change == "resource": native["bindings"]["CUSTOM_INFERENCE_API_KEY"]["resource"] = "default/other/value"
    elif change == "legacy-format": native["bindings"]["CUSTOM_INFERENCE_API_KEY"]["valueFormat"] = "jsonObject"
    elif change == "bytes": conf["initdataSHA256"] = "0" * 64
    else: launches["default/other"] = launches.pop("default/notebook")
    launch["bootstrap_json"] = json.dumps(bootstrap)
    with pytest.raises(ConfidentialError):
        verify_launches(conf, launches, {"default/notebook": {}}, "alice")


@pytest.mark.parametrize("confidential", [False, True])
def test_confidential_openclaw_uses_the_shared_private_temp_log_setting(confidential):
    files, cfg = approved()
    if not confidential:
        del cfg["confidential"]
    script = compile_profile_files(files, cfg)["workspaces"][0]["sandboxes"][0]["spec"]["command"][2]
    # Keep main's mktemp isolation and one logging.file leaf update; a second
    # whole logging subtree would conflict with the shared stock-writer batch.
    assert 'scratch=$(mktemp -d /tmp/saw-openclaw.XXXXXX)' in script
    assert 'export TMPDIR="$scratch" SQLITE_TMPDIR="$scratch"' in script
    assert script.count("path: 'logging.file'") == 1
    assert "value: process.env.TMPDIR + '/openclaw-gateway.log'" in script
    assert "logging: {file:" not in script
