"""make saw-init is the one preparation step: keys, OIDC check, VM image, container checks."""
import os
from pathlib import Path
import shutil
import subprocess

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]

FAKE_OC = """#!/usr/bin/env bash
case "$*" in
  *"saw-owner-subject -n saw-${RESOLVED_OWNER:-none} "*) echo resolved ;;
  *"saw-owner-subject -n saw-${MISMATCHED_OWNER:-none} "*) echo subject-mismatch ;;
  *network.config*) echo OVNKubernetes ;;
  *clusterversion*) echo 4.22.0 ;;
  *api-resources*agents.x-k8s.io*) echo sandboxes.agents.x-k8s.io ;;
  *api-resources*) echo validatingadmissionpolicies.admissionregistration.k8s.io ;;
esac
exit 0
"""


def stub(path, body):
    path.write_text("#!/usr/bin/env bash\n" + body)
    path.chmod(0o755)


def run(tmp_path, users, oidc_exit=0, defaults="openshellWorkspace: {}\n", storage_exit=0, user_values=None, **extra):
    repo = tmp_path / "repo"
    scripts = repo / "scripts"
    scripts.mkdir(parents=True)
    shutil.copy(ROOT / "scripts/saw-init.sh", scripts / "saw-init.sh")
    log = tmp_path / "calls"
    for name in ("generate-keys.sh", "images-mirror.sh"):
        stub(scripts / name, f'echo {name} >> "{log}"\n')
    stub(scripts / "shared-storage.sh", f'echo shared-storage.sh "$@" >> "{log}"\nexit {storage_exit}\n')
    stub(scripts / "check-oidc-ca.sh", f'echo check-oidc-ca.sh >> "{log}"\necho "add oidc.caBundle"\nexit {oidc_exit}\n')
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    stub(bin_dir / "oc", FAKE_OC.split("\n", 1)[1])
    (repo / "overrides").mkdir()
    users_file = repo / "overrides/saw-users.yaml"
    users_file.write_text("users:\n" + "".join(
        f"  - name: {name}\n    values: {{deployment: {{mode: {mode}}}}}\n" for name, mode in users) if users
        else "users: []\n")
    if user_values:
        with users_file.open("a") as values:
            yaml.safe_dump(user_values, values)
    (repo / "overrides/saw-container.yaml").write_text(defaults)
    for chart in ("saw-users", "saw-container-workspace"):
        chart_values = repo / "charts" / chart / "values.yaml"
        chart_values.parent.mkdir(parents=True)
        shutil.copy(ROOT / "charts" / chart / "values.yaml", chart_values)
    env = {k: v for k, v in os.environ.items() if k not in ("DEPLOYMENT_MODE", "OPENSHELL_SAW_NAME")}
    env.update(PATH=f"{bin_dir}:{os.environ['PATH']}", SAW_INIT_SKIP_IMAGE_CHECK="1", **extra)
    result = subprocess.run([str(scripts / "saw-init.sh")], cwd=repo, env=env, capture_output=True, text=True)
    calls = log.read_text().split() if log.exists() else []
    return result, calls


@pytest.mark.parametrize("users", [[], [("alice", "vm")], [("alice", "container"), ("bob", "vm")]])
def test_vm_workspaces_get_keys_oidc_check_and_the_gateway_image(tmp_path, users):
    result, calls = run(tmp_path, users)
    assert result.returncode == 0, result.stderr
    assert calls[:3] == ["generate-keys.sh", "check-oidc-ca.sh", "images-mirror.sh"]


def test_container_only_users_skip_the_vm_image(tmp_path):
    result, calls = run(tmp_path, [("alice", "container")])
    assert result.returncode == 0, result.stderr
    assert "images-mirror.sh" not in calls
    assert calls[:2] == ["generate-keys.sh", "check-oidc-ca.sh"] and "shared-storage.sh" in calls


@pytest.mark.parametrize(("code", "fails"), [(0, False), (3, False), (1, False), (2, True)])
def test_an_untrusted_oidc_issuer_stops_init(tmp_path, code, fails):
    result, _ = run(tmp_path, [("alice", "vm")], oidc_exit=code)
    assert (result.returncode != 0) is fails
    if fails:
        assert "oidc.caBundle" in result.stderr


@pytest.mark.parametrize("mode", ["container", "kata"])
def test_deployment_mode_environment_does_not_synthesize_a_workspace(tmp_path, mode):
    result, calls = run(tmp_path, [], DEPLOYMENT_MODE=mode, OPENSHELL_SAW_NAME="alice")
    assert result.returncode == 0, result.stderr
    assert "images-mirror.sh" in calls
    assert calls[-2:] == ["shared-storage.sh", "--classes-only"]
    assert "alice" not in result.stdout



def test_without_container_users_init_still_prepares_the_storage_classes(tmp_path):
    """The portal can request a container workspace later."""
    result, calls = run(tmp_path, [("bob", "vm")])
    assert result.returncode == 0, result.stderr
    assert "shared-storage.sh" in calls


def test_a_shared_filesystem_is_optional_without_gate_slots(tmp_path):
    result, calls = run(tmp_path, [("alice", "container")], storage_exit=1)
    assert result.returncode == 0, result.stderr
    assert "--classes-only" in calls


@pytest.mark.parametrize(("mode", "configured_class", "required_class"), [
    ("container", "", "saw-shared"),
    ("kata", "gate-rwx", "gate-rwx"),
])
def test_gate_slots_require_shared_storage(tmp_path, mode, configured_class, required_class):
    defaults = yaml.safe_dump({
        "openshellWorkspace": {
            "profiles": {"data-science": {"slots": {"default/notebook": {}}}},
            "storage": {"sharedClass": configured_class},
        },
    })
    result, calls = run(tmp_path, [("pilot", mode)], defaults=defaults, storage_exit=1)
    assert result.returncode == 1
    assert calls[-3:] == ["shared-storage.sh", "--require-class", required_class]
    assert "SAW init: ready" not in result.stdout


@pytest.mark.parametrize("tool_gate", [False, "false", "False"])
def test_gate_check_uses_effective_profile_and_class_overrides(tmp_path, tool_gate):
    defaults = yaml.safe_dump({"openshellWorkspace": {
        "profiles": {
            "data-science": {"slots": {"default/notebook": {"toolGate": True}}},
            "unselected": {"slots": {"default/notebook": {}}},
        },
        "storage": {"sharedClass": "default-rwx"},
    }})
    user_values = {"openshellWorkspace": {
        "profiles": {"data-science": {"slots": {"default/notebook": {"toolGate": tool_gate}}}},
        "storage": {"sharedClass": "override-rwx"},
    }}
    result, calls = run(tmp_path, [("pilot", "container")], defaults=defaults, user_values=user_values, storage_exit=1)
    if tool_gate == "False":
        assert result.returncode == 1
        assert calls[-3:] == ["shared-storage.sh", "--require-class", "override-rwx"]
    else:
        assert result.returncode == 0, result.stderr
        assert calls[-2:] == ["shared-storage.sh", "--classes-only"]


@pytest.mark.parametrize(("override", "succeeds"), [(None, True), ("", True), ("ghcr.io/example/runtime:latest", False)])
def test_upstream_runtime_check_uses_chart_pin_unless_site_overrides(tmp_path, override, succeeds):
    upstream = {}
    if override is not None:
        upstream["reconcilerImage"] = override
    defaults = yaml.safe_dump({"openshellWorkspace": upstream})
    result, _ = run(tmp_path, [("pilot", "kata")], defaults=defaults)
    assert result.returncode == (0 if succeeds else 1), result.stderr
    if not succeeds:
        assert "openshellWorkspace.reconcilerImage" in result.stderr
    assert "Agent Sandbox API" in result.stdout


@pytest.mark.parametrize(("resolved", "warned"), [("", "alice, bob"), ("alice", "bob")])
def test_owners_without_a_keycloak_account_get_a_warning(tmp_path, resolved, warned):
    result, _ = run(tmp_path, [("alice", "container"), ("bob", "kata"), ("carol", "vm")], RESOLVED_OWNER=resolved)
    assert result.returncode == 0, result.stderr
    assert (f"warn  no Keycloak account yet for {warned}: after install, run make keycloak-add-users, "
            "then sync their workspaces") in result.stderr


def test_resolved_owners_need_no_warning(tmp_path):
    result, _ = run(tmp_path, [("alice", "container")], RESOLVED_OWNER="alice")
    assert result.returncode == 0, result.stderr
    assert "no Keycloak account" not in result.stderr
    assert "ok    Keycloak accounts exist for the workspace owners" in result.stdout


def test_a_subject_mismatch_gets_its_own_warning(tmp_path):
    result, _ = run(tmp_path, [("alice", "container"), ("bob", "kata")], RESOLVED_OWNER="alice", MISMATCHED_OWNER="bob")
    assert result.returncode == 0, result.stderr
    assert "warn  owner subject mismatch for bob:" in result.stderr
    assert "no Keycloak account" not in result.stderr
