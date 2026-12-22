"""Exercise the SAW install phases with a local stand-in for stock Ansible and OpenShift."""
import json
import os
from pathlib import Path
import shutil
import subprocess

import pytest
import yaml


ROOT = Path(__file__).resolve().parents[2]
ANSIBLE = shutil.which("ansible-playbook")
HOLD = {"name": "global.kata.installDeferred", "value": "true"}
PARAMETERS = [{"name": "global.kata.enabled", "value": "true"}, {"name": "site.custom", "value": "keep"}]
PATTERN = {
    "kind": "Pattern",
    "metadata": {"name": "test", "namespace": "patterns-operator", "uid": "fixture", "resourceVersion": "13"},
    "spec": {"gitSpec": {"targetRevision": "main"}, "extraParameters": PARAMETERS},
}
pytestmark = pytest.mark.skipif(not ANSIBLE, reason="ansible-playbook unavailable")


@pytest.fixture
def install(tmp_path):
    collections = tmp_path / "ansible_collections"
    stock = collections / "rhvp/cluster_utils"

    def put_yaml(path, data):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(yaml.safe_dump(data))

    put_yaml(stock / "roles/pattern_settings/tasks/main.yml", [{
        "ansible.builtin.set_fact": {"values_global": {"global": {"secretLoader": {
            "disabled": "{{ lookup('env', 'TEST_VAULT_DISABLED') | bool }}"
        }, "secretStore": {"backend": "{{ lookup('env', 'TEST_SECRET_BACKEND') }}"}}}},
    }])
    put_yaml(stock / "roles/install_settings/tasks/main.yml", [{
        "ansible.builtin.set_fact": {"extra_helm_opts": "--set-string site.custom=keep"}
    }])
    put_yaml(stock / "roles/pattern_install_template/tasks/main.yml", [{
        "ansible.builtin.set_fact": {"pattern_install_rendered_yaml": yaml.safe_dump(PATTERN)}
    }])

    for play, phase, args in (
        ("load_bootstrap_secrets", "bootstrap", {}),
        ("operator_deploy", "install", {"options": "{{ extra_helm_opts }}"}),
        ("load_secrets", "vault", {}),
        ("argo_healthcheck", "health", {"with_retries": "{{ with_retries | default(false) }}"}),
    ):
        put_yaml(stock / f"playbooks/{play}.yml", [{
            "hosts": "localhost", "connection": "local", "gather_facts": False,
            "tasks": [{"kubernetes.core.simulate": {"phase": phase, **args}}],
        }])

    modules = collections / "kubernetes/core/plugins/modules"
    modules.mkdir(parents=True)
    module = """
import json
import os
from pathlib import Path
from ansible.module_utils.basic import AnsibleModule

module = AnsibleModule(argument_spec={
    "kind": {}, "api_version": {}, "name": {}, "namespace": {}, "patch": {"type": "list"},
    "phase": {}, "options": {}, "with_retries": {"type": "bool"},
})
path = Path(os.environ["TEST_INSTALL_STATE"])
state = json.loads(path.read_text())
phase = module.params["phase"]
if phase == "install":
    desired = json.loads(os.environ["TEST_INSTALL_PATTERN"])
    assert "--set-string site.custom=keep" in module.params["options"]
    if "global.kata.installDeferred" in module.params["options"]:
        assert "main.extraParameters[2].name=global.kata.installDeferred" in module.params["options"]
        desired["spec"]["extraParameters"].append({"name": "global.kata.installDeferred", "value": "true"})
    state["pattern"] = desired
elif phase == "health":
    assert module.params["with_retries"]
elif module.params["patch"]:
    current = state["pattern"]
    uid, git, parameters, remove = module.params["patch"]
    assert uid["value"] == current["metadata"]["uid"]
    assert git["value"] == current["spec"]["gitSpec"]
    extras = current["spec"]["extraParameters"]
    assert parameters == {"op": "test", "path": "/spec/extraParameters", "value": extras}
    index = int(remove["path"].rsplit("/", 1)[-1])
    assert extras[index] == {"name": "global.kata.installDeferred", "value": "true"}
    extras.pop(index)
    phase = "release"

if phase:
    state["events"].append(phase)
    path.write_text(json.dumps(state))
if phase == "vault" and os.environ["TEST_VAULT_FAIL"] == "true":
    module.fail_json(msg="injected Vault write failure")
if phase:
    module.exit_json(changed=True)
module.exit_json(resources=[state["pattern"]] if state["pattern"] else [])
"""
    for name in ("simulate", "k8s_info", "k8s_json_patch"):
        (modules / f"{name}.py").write_text(module)

    state_file = tmp_path / "state.json"
    config = tmp_path / "ansible.cfg"
    config.write_text("[defaults]\n")

    def run(*, initial=None, fail=False, disabled=False, backend="vault", error=None):
        if not state_file.exists():
            state_file.write_text(json.dumps({"pattern": initial, "events": []}))
        env = {
            **os.environ, "ANSIBLE_CONFIG": str(config), "ANSIBLE_COLLECTIONS_PATH": str(tmp_path),
            "ANSIBLE_STDOUT_CALLBACK": "default", "ANSIBLE_LOCAL_TEMP": str(tmp_path),
            "ANSIBLE_REMOTE_TEMP": str(tmp_path), "TEST_INSTALL_STATE": str(state_file),
            "TEST_INSTALL_PATTERN": json.dumps(PATTERN), "TEST_VAULT_FAIL": str(fail).lower(),
            "TEST_VAULT_DISABLED": str(disabled).lower(), "TEST_SECRET_BACKEND": backend,
            "VP_SKIP_ARGO_HEALTHCHECK": "false",
        }
        result = subprocess.run(
            [ANSIBLE, "ansible/playbooks/saw-install.yaml"], cwd=ROOT,
            text=True, capture_output=True, env=env, timeout=60,
        )
        error = "injected Vault write failure" if fail else error
        assert (result.returncode != 0) is bool(error), result.stdout + result.stderr
        if error:
            assert error in result.stdout, result.stdout + result.stderr
        return json.loads(state_file.read_text())

    return run


# These scenarios check external Ansible playbook sequencing. The Python
# modules above are test fixtures for the Kubernetes and Vault calls.
@pytest.mark.ci_external
def test_kata_waits_through_vault_failure_and_resumes_without_reinstall(install):
    failed = install(fail=True)
    assert failed["events"] == ["bootstrap", "install", "vault"]
    assert failed["pattern"]["spec"]["extraParameters"] == PARAMETERS + [HOLD]
    recovered = install()
    assert recovered["events"] == ["bootstrap", "install", "vault", "vault", "release", "health"]
    assert recovered["pattern"]["spec"]["extraParameters"] == PARAMETERS


@pytest.mark.ci_external
@pytest.mark.parametrize("existing,disabled", [(True, False), (False, True)])
def test_existing_kata_and_disabled_secret_loader_skip_the_hold(install, existing, disabled):
    result = install(initial=PATTERN if existing else None, disabled=disabled)
    assert result["events"] == ["bootstrap", "install", "vault", "health"]
    assert result["pattern"]["spec"]["extraParameters"] == PARAMETERS


@pytest.mark.ci_external
@pytest.mark.parametrize("disabled,backend", [(True, "vault"), (False, "kubernetes")])
def test_held_install_cannot_skip_the_vault_step(install, disabled, backend):
    held = install(fail=True)
    retried = install(disabled=disabled, backend=backend, error="Re-enable the Vault loader")
    assert retried == held


@pytest.mark.ci_external
def test_ambiguous_hold_is_rejected_by_name(install):
    pattern = json.loads(json.dumps(PATTERN))
    pattern["spec"]["extraParameters"] += [HOLD, {**HOLD, "value": "false"}]
    result = install(initial=pattern, error="must have at most one valid")
    assert result == {"pattern": pattern, "events": []}
