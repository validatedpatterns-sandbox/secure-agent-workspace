"""Exercise the ARO measured guest policy assembler."""

import importlib.util
import json
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location("aro_policy", ROOT / "tools/confidential/aro-policy.py")
ARO = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(ARO)


def fixture_profile():
    bootstrap = '{"purpose":"supervisor"}'
    metadata = {"gid": 1000, "uid": 0, "mode": 17901}
    infrastructure = {
        name: {
            "mount_options": ["ro", "rbind"], "root": metadata, "generation": metadata, "link": metadata,
            "files": {filename: dict(metadata, max_bytes=4096) for filename in files},
        } for name, files in ARO.REQUIRED_PROJECTION_FILES.items()
    }
    templates = {
        role: {"sandbox_pidns": False, "devices": [], "OCI": {
            "Root": {"Readonly": True}, "Annotations": {"io.kubernetes.cri-o.ContainerType": role}, "Mounts": [],
        }} for role in ("sandbox", "container")
    }
    templates["container"]["OCI"]["Mounts"] = [
        {"destination": destination, "source": f"aro:{destination}", "type_": "bind", "options": ["ro", "rbind"]}
        for destination in sorted(ARO.BOUND_DESTINATIONS)
    ]
    return {
        "storage": {
            "supervisor_image": "registry.example.test/supervisor@sha256:" + "a" * 64,
            "shm_bytes": 67108864, "scratch_gid": 1000,
            "run_mount_options": ["rw", "rbind"], "logs_mount_options": ["rw", "rbind"],
        },
        "infrastructure": infrastructure,
        "process": {"Args": ["/openshell-supervisor"], "Env": [ARO.BOOTSTRAP_PREFIX + bootstrap]},
        "bootstrap_json": bootstrap,
        "sandbox_request": {"hostname": "os-supervisor-fixture", "dns": [], "guest_hook_path": "", "kernel_modules": [], "sandbox_pidns": False},
        "pause_request": templates["sandbox"],
        "pause_files": {},
        "supervisor_request": templates["container"],
        "remove_timeout_seconds": 0,
        "guest_details_request": {"mem_block_size": True, "mem_hotplug_probe": True},
        "network_requests": {},
    }


def test_compile_assembles_all_verified_modules_with_unchanged_profile():
    profile = fixture_profile()
    policy = ARO.compile_policy(profile)
    rules, raw = policy.split("\n\naro_rpc_profile := ", 1)
    assert rules.count("package agent_policy\n") == 1
    assert rules.count("import future.keywords.if\n") == 1
    assert "aro_sandbox_storage_matches(request, profile) if" in rules
    assert "aro_infra_copy_ops(request, profile, state) := ops if" in rules
    assert "aro_supervisor_launch_ops(request, profile, state) := ops if" in rules
    assert "default AllowRequestsFailingPolicy := false" in rules
    assert "default SetPolicyRequest := false" in rules
    assert json.loads(raw) == profile
    assert policy == ARO.compile_policy(dict(reversed(list(profile.items()))))


@pytest.mark.parametrize("role", ["pause_request", "supervisor_request"])
def test_assembler_rejects_boot_initdata_inside_container_rpc(role):
    profile = fixture_profile()
    annotations = profile[role]["OCI"]["Annotations"]
    public = {"io.kubernetes.pod.terminationGracePeriod": "30"}
    annotations[ARO.CRIO_ANNOTATIONS] = json.dumps(public)
    assert json.loads(ARO.compile_policy(profile).split("\n\naro_rpc_profile := ", 1)[1]) == profile

    annotations[ARO.INITDATA_ANNOTATION] = "synthetic-initdata"
    with pytest.raises(ValueError, match="boot initdata"):
        ARO.compile_policy(profile)

    public[ARO.INITDATA_ANNOTATION] = annotations.pop(ARO.INITDATA_ANNOTATION)
    annotations[ARO.CRIO_ANNOTATIONS] = json.dumps(public)
    with pytest.raises(ValueError, match="boot initdata"):
        ARO.compile_policy(profile)


@pytest.mark.parametrize("mutation", [None, "hostname", "duplicate-id", "wrong-version"])
def test_assembler_requires_one_consistent_sample_openshell_launch_id(mutation):
    profile = fixture_profile()
    launch_id = "01234567-89ab-4cde-8fab-0123456789ab"
    if mutation == "wrong-version":
        launch_id = launch_id.replace("4cde", "1cde")
    profile["launch_identity"] = "openshell-sandbox-v4"
    profile["sandbox_request"]["hostname"] = f"os-supervisor-{launch_id}"
    profile["process"]["Env"].append(f"OPENSHELL_SANDBOX_ID={launch_id}")
    if mutation == "hostname":
        profile["sandbox_request"]["hostname"] = "os-supervisor-12345678-9abc-4def-8abc-123456789abc"
    elif mutation == "duplicate-id":
        profile["process"]["Env"].append(f"OPENSHELL_SANDBOX_ID={launch_id}")
    if mutation is None:
        assert json.loads(ARO.compile_policy(profile).split("\n\naro_rpc_profile := ", 1)[1]) == profile
    else:
        with pytest.raises(ValueError, match="same sample OpenShell launch UUID"):
            ARO.compile_policy(profile)


@pytest.mark.parametrize("mutation", [None, "no-size", "no-mount", "secret", "duplicate", "raw-path", "invalid-size", "cri-mount-type"])
def test_assembler_only_accepts_reviewed_bound_pause_files(mutation):
    profile = fixture_profile()
    files = {"resolv.conf": 42}
    mount = {"destination": "/etc/resolv.conf", "source": "aro:pause:resolv.conf", "type_": "bind", "options": ["ro"]}
    mounts = [mount]
    if mutation == "no-size":
        files.clear()
    elif mutation == "no-mount":
        mounts.clear()
    elif mutation == "secret":
        files["secrets"] = 42
    elif mutation == "duplicate":
        mounts.append(dict(mount))
    elif mutation == "raw-path":
        mount["source"] = "/tmp/unbound"
    elif mutation == "invalid-size":
        files["resolv.conf"] = 4097
    elif mutation == "cri-mount-type":
        mount["type"] = mount.pop("type_")
    profile["pause_files"] = files
    profile["pause_request"]["OCI"]["Mounts"] = mounts
    if mutation is None:
        assert json.loads(ARO.compile_policy(profile).split("\n\naro_rpc_profile := ", 1)[1]) == profile
    else:
        with pytest.raises(ValueError):
            ARO.compile_policy(profile)


@pytest.mark.parametrize("mutation", [None, "hostname", "qos", "namespace", "generated-key", "cgroups", "timestamp", "stale-uid"])
def test_assembler_requires_exact_crio_pause_template_outside_bound_identity(mutation):
    profile = fixture_profile()
    profile["pause_crio"] = {"cgroup_prefix": "kubepods-besteffort"}
    oci = profile["pause_request"]["OCI"]
    oci["Linux"] = {"Namespaces": []}
    oci["Annotations"].update({"io.kubernetes.pod.namespace": "fixture", "io.kubernetes.cri-o.Namespace": "fixture"})
    if mutation == "hostname":
        profile["sandbox_request"]["hostname"] = "../outside"
    elif mutation == "qos":
        profile["pause_crio"]["cgroup_prefix"] = "system"
    elif mutation == "namespace":
        oci["Annotations"]["io.kubernetes.cri-o.Namespace"] = "foreign"
    elif mutation == "generated-key":
        oci["Annotations"]["io.kubernetes.cri-o.SandboxID"] = "stale"
    elif mutation == "timestamp":
        oci["Annotations"]["io.kubernetes.cri-o.Created"] = "stale"
    elif mutation == "stale-uid":
        profile["supervisor_request"]["OCI"]["Annotations"]["io.kubernetes.pod.uid"] = "stale"
    elif mutation == "cgroups":
        oci["Linux"]["CgroupsPath"] = "stale"
    if mutation is None:
        assert json.loads(ARO.compile_policy(profile).split("\n\naro_rpc_profile := ", 1)[1]) == profile
    else:
        with pytest.raises(ValueError, match="CRI-O"):
            ARO.compile_policy(profile)


@pytest.mark.parametrize("mutation", [
    "missing", "unknown", "image-tag", "hook", "command", "missing-bootstrap", "duplicate-bootstrap",
    "bootstrap-drift", "mounts", "wrong-role", "network-rpc", "remove-timeout", "missing-shm",
    "writable-projection", "missing-token", "unbounded-file", "missing-dns", "wrong-dns", "unknown-sandbox-field",
    "incomplete-guest-details", "wrong-guest-details",
])
def test_assembler_rejects_incomplete_or_wrongly_scoped_profiles(mutation):
    profile = fixture_profile()
    if mutation == "missing":
        del profile["pause_request"]
    elif mutation == "unknown":
        profile["allow_exec"] = True
    elif mutation == "image-tag":
        profile["storage"]["supervisor_image"] = "registry.example.test/supervisor:latest"
    elif mutation == "hook":
        profile["sandbox_request"]["guest_hook_path"] = "/unreviewed"
    elif mutation == "missing-dns":
        del profile["sandbox_request"]["dns"]
    elif mutation == "wrong-dns":
        profile["sandbox_request"]["dns"] = [None]
    elif mutation == "unknown-sandbox-field":
        profile["sandbox_request"]["unreviewed"] = True
    elif mutation == "incomplete-guest-details":
        del profile["guest_details_request"]["mem_hotplug_probe"]
    elif mutation == "wrong-guest-details":
        profile["guest_details_request"]["mem_block_size"] = 1
    elif mutation == "command":
        profile["process"]["Args"] = ["/bin/sh"]
    elif mutation == "missing-bootstrap":
        profile["process"]["Env"] = []
    elif mutation == "duplicate-bootstrap":
        profile["process"]["Env"] *= 2
    elif mutation == "bootstrap-drift":
        profile["bootstrap_json"] = '{}'
    elif mutation == "mounts":
        profile["supervisor_request"]["OCI"]["Mounts"].pop()
    elif mutation == "wrong-role":
        profile["pause_request"]["OCI"]["Annotations"]["io.kubernetes.cri-o.ContainerType"] = "container"
    elif mutation == "network-rpc":
        profile["network_requests"]["ExecProcessRequest"] = [{}]
    elif mutation == "missing-shm":
        del profile["storage"]["shm_bytes"]
    elif mutation == "writable-projection":
        profile["infrastructure"]["openshell"]["mount_options"].append("rw")
    elif mutation == "missing-token":
        profile["infrastructure"]["openshell"]["files"].clear()
    elif mutation == "unbounded-file":
        profile["infrastructure"]["openshell"]["files"]["token"]["max_bytes"] = 2**30
    else:
        profile["remove_timeout_seconds"] = -1
    with pytest.raises(ValueError):
        ARO.compile_policy(profile)


@pytest.mark.parametrize("raw", ['{"storage":{},"storage":{}}', '{"value":NaN}'])
def test_profile_rejects_ambiguous_json(raw):
    with pytest.raises(ValueError):
        ARO.decode(raw)
