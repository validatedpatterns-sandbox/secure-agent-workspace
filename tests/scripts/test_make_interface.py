"""Local contract tests for the public Make targets."""

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]


def run_make(*args, env=None):
    return subprocess.run(
        ["make", "-s", *args], cwd=ROOT, env=env, capture_output=True, text=True
    )


def executable(path, body):
    path.write_text("#!/usr/bin/env bash\nset -euo pipefail\n" + body)
    path.chmod(0o755)


@pytest.mark.parametrize("target,action", [("saw-create", "apply"), ("saw-preflight", "preflight"),
                                           ("saw-status", "status"), ("saw-delete", "delete")])
def test_container_make_dispatch_never_calls_vm_operations(tmp_path, target, action):
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    (scripts / "check-saw-name.sh").symlink_to(ROOT / "scripts/check-saw-name.sh")
    marker = tmp_path / "called"
    (scripts / "container-workspace.py").write_text(
        'import os,sys\nfrom pathlib import Path\nPath(os.environ["MARKER"]).write_text(sys.argv[1])\n')
    for filename in ("openshell-saw-create.sh", "saw-delete.sh"):
        executable(scripts / filename, "exit 99\n")
    # saw-create checks the cluster first; the real saw-init.sh needs one.
    executable(scripts / "saw-init.sh", 'touch "$MARKER.init"\n')
    result = run_make(target, "OPENSHELL_SAW_NAME=alice", "DEPLOYMENT_MODE=container",
                      "PYTHON=python3", f"SCRIPTS_DIR={scripts}", env=dict(os.environ, MARKER=str(marker)))
    assert result.returncode == 0, result.stderr
    assert marker.read_text() == action
    assert (tmp_path / "called.init").exists() == (target == "saw-create")


@pytest.mark.parametrize("target", ["saw-logs", "saw-vm-ssh", "saw-restart", "saw-restart-pending"])
def test_vm_specific_commands_fail_before_acting_on_container_workspace(target):
    result = run_make(target, "OPENSHELL_SAW_NAME=alice", "DEPLOYMENT_MODE=container")
    assert result.returncode != 0
    assert "This command operates on VMs" in result.stderr


def test_pattern_install_stays_the_plain_framework_install():
    """install runs SAW's prerequisites; pattern-install is the framework
    install with none of them, for when the install recipe is overridden."""
    plain = run_make("-n", "pattern-install")
    assert plain.returncode == 0, plain.stderr
    assert "rhvp.cluster_utils.install" in plain.stdout
    assert "saw-init.sh" not in plain.stdout and "saw-gitops-bootstrap" not in plain.stdout


def test_help_lists_public_targets_once_without_make_warnings():
    result = run_make("help")
    assert result.returncode == 0, result.stderr
    # The framework's Makefile-common defines uninstall; SAW replaces that
    # recipe with its drain-and-cleanup lifecycle. That is the only expected
    # override.
    warnings = result.stderr.splitlines()
    assert len(warnings) == 2, result.stderr
    assert re.search(r"^Makefile-quickstart:\d+: warning: overriding recipe for target 'uninstall'$", warnings[0])
    assert re.search(r"^Makefile-common:\d+: warning: ignoring old recipe for target 'uninstall'$", warnings[1])
    plain = re.sub(r"\x1b\[[0-9;]*m", "", result.stdout)
    assert re.search(r"^  uninstall +Uninstall the pattern, then clean operator state$",
                     plain, re.MULTILINE)
    targets = (
        "pre-uninstall lint test test-deployment "
        "prereqs-check quickstart-prereqs-check ssh-key-generate sandbox-build cli-build "
        "gateway-build-podman images-mirror keycloak-deploy "
        "keycloak-delete keycloak-check keycloak-password keycloak-session-max login logout whoami "
        "saw-create saw-configure saw-list saw-logs saw-status saw-restart saw-restart-pending "
        "saw-vm-ssh saw-ssh saw-tui saw-gui saw-delete quickstart-delete "
        "governance-interceptor-build governance-interceptor-build-local "
        "governance-deploy governance-delete governance-profile-list "
        "governance-profile-add governance-profile-remove governance-profile-create "
        "status check-oidc-ca catalog catalog-check git-hooks "
        "test-credential-proxy credential-proxy-build kata-worker-check kata-enable kata-disable kata-status "
        "credential-proxy-pin credential-proxy-pin-check test-credential-isolation"
    ).split()
    for target in targets:
        assert len(re.findall(rf"^  {target}\s", plain, re.MULTILINE)) == 1
    assert "Deprecated aliases" not in plain
    validation_help = plain.split("\nValidation\n", 1)[1].split("\n\n", 1)[0]
    for target in ("test-credential-proxy", "test-credential-isolation", "kata-worker-check"):
        assert re.search(rf"^  {target} +", validation_help, re.MULTILINE)
    assert "Retired targets" not in plain


@pytest.mark.parametrize("target", ["saw-tui", "saw-gui"])
def test_ui_targets_check_gateway_ca_before_launch(tmp_path, target):
    (tmp_path / "check-saw-name.sh").symlink_to(ROOT / "scripts/check-saw-name.sh")
    executable(tmp_path / f"{target}.sh",
               'echo "$SANDBOX_NAME $WORKSPACE $GUI_PORT"')
    args = [target, f"SCRIPTS_DIR={tmp_path}", f"HOME={tmp_path}",
            "OPENSHELL_SAW_NAME=alice", "SANDBOX_NAME=notebook", "WORKSPACE=research", "GUI_PORT=18790"]
    missing = run_make(*args)
    assert missing.returncode != 0 and "Gateway CA certificate not found" in missing.stdout
    ca = tmp_path / ".config/openshell/gateways/alice/mtls/ca.crt"
    ca.parent.mkdir(parents=True)
    ca.touch()
    result = run_make(*args)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "notebook research 18790"


def test_name_validation_stops_before_cluster_work():
    for name in ("", "UPPER", "a" * 20, "bad.name", "-bad"):
        result = run_make("saw-delete", f"OPENSHELL_SAW_NAME={name}")
        assert result.returncode != 0
        assert "OPENSHELL_SAW_NAME" in result.stderr


def test_credential_isolation_offline_render():
    result = subprocess.run(["bash", "tests/test-credential-isolation.sh"], cwd=ROOT,
                            env=dict(os.environ, SKIP_LIVE="1"), capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert "credential mode proxy" in result.stdout
    assert "credential mode direct" in result.stdout


@pytest.mark.parametrize("namespace,fail_first", [("", False), ("custom", False), ("custom", True)])
def test_governance_delete_release_order(tmp_path, namespace, fail_first):
    expected_ns = namespace or "openshell-agents"
    log = tmp_path / "uninstalls"
    executable(tmp_path / "oc", """[[ "$*" == "get namespaces -o json" ]]
echo '{"items":[{"metadata":{"name":"openshell-agents"}},{"metadata":{"name":"custom"}}]}'
""")
    executable(tmp_path / "helm", """case "$1" in
  list) echo '[{"name":"governance-policy"},{"name":"governance-interceptor"}]' ;;
  uninstall) echo "$*" >> "$CALLS"; [[ "$FAIL_FIRST" == 0 ]] ;;
  *) exit 99 ;;
esac
""")
    env = dict(os.environ, PATH=f"{tmp_path}:{os.environ['PATH']}",
               CALLS=str(log), FAIL_FIRST=str(int(fail_first)))
    result = run_make("governance-delete", f"NS={namespace}", env=env)
    assert (result.returncode != 0) == fail_first, result.stderr
    expected = [f"uninstall governance-interceptor -n {expected_ns}"]
    if not fail_first:
        expected.append(f"uninstall governance-policy -n {expected_ns}")
    assert log.read_text().splitlines() == expected


def test_invalid_runtime_stops_before_build(tmp_path):
    for command in ("oc", "helm"):
        executable(tmp_path / command, 'touch "$CALLS"\n')
    calls = tmp_path / "calls"
    env = dict(os.environ, PATH=f"{tmp_path}:{os.environ['PATH']}", CALLS=str(calls))
    for runtime in ("invalid", "docker"):
        result = run_make("gateway-build-podman", f"CONTAINER_RUNTIME={runtime}", "PUSH_IMAGE_REPO=", env=env)
        assert result.returncode != 0
        assert "CONTAINER_RUNTIME=podman only" in result.stderr
        assert not calls.exists()


@pytest.mark.parametrize("cdi", [True, False])
@pytest.mark.parametrize("gpu,image", [
    ("true", "openshell-gateway-gpu"),
    ("false", "openshell-gateway"),
])
def test_gateway_build_only_changes_its_own_golden_objects(tmp_path, cdi, gpu, image):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    log = tmp_path / "calls"
    executable(bindir / "oc", r'''echo "oc $*" >> "$CALLS"
case "$*" in
  "api-resources --api-group=cdi.kubevirt.io -o name")
    if [[ "$HAS_CDI" == true ]]; then
      printf 'datavolumes.cdi.kubevirt.io\ndatasources.cdi.kubevirt.io\n'
    fi ;;
esac
''')
    executable(bindir / "helm", 'echo "helm $*" >> "$CALLS"\n')
    env = dict(os.environ, PATH=f"{bindir}:{os.environ['PATH']}", CALLS=str(log),
               HAS_CDI=str(cdi).lower())
    env.pop("IMAGE_REPO", None)
    env.pop("PUSH_IMAGE_REPO", None)
    result = run_make("gateway-build-podman", f"GATEWAY_GPU={gpu}", "CONTAINER_RUNTIME=podman", env=env)
    assert result.returncode == 0, result.stderr
    assert "deprecated" not in result.stderr
    calls = log.read_text()
    assert f"start-build {image} -n openshell-agents --follow --wait" in calls
    assert f"helm upgrade --install {image}-image " in calls
    assert "--set containerRuntime=podman" in calls
    assert ("--set gpu.enabled=true" in calls) == (image == "openshell-gateway-gpu")
    assert "--set gpu.enabled=" in calls
    for other in {"openshell-gateway", "openshell-gateway-gpu"} - {image}:
        assert not re.search(rf"(?:^|[=\\s]){other}(?:-golden|-image)?(?:\\s|$)", calls)
    assert (f"delete dv {image}-golden" in calls) == cdi
    assert (f"delete datasource {image}" in calls) == cdi
    assert ("--set goldenImage.enabled=false" in calls) == (not cdi)


def test_profile_path_with_spaces_is_one_argument(tmp_path):
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    (scripts / "check-saw-name.sh").symlink_to(ROOT / "scripts" / "check-saw-name.sh")
    marker = tmp_path / "arguments"
    profile = tmp_path / "profile file.yaml"
    profile.write_text("name: example\n")
    executable(scripts / "governance-profile.sh", 'printf "%s\\n" "$@" > "$MARKER"\n')
    result = run_make("governance-profile-create", "OPENSHELL_SAW_NAME=review-01",
                      "PROFILE_NAME=example", f"PROFILE_FILE={profile}",
                      f"SCRIPTS_DIR={scripts}", env=dict(os.environ, MARKER=str(marker)))
    assert result.returncode == 0, result.stderr
    assert marker.read_text().splitlines() == ["create", "example", str(profile)]


def test_saw_ssh_uses_sandbox_and_workspace(tmp_path):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    marker = tmp_path / "ssh-args"
    executable(bindir / "ssh", 'printf "%s\\n" "$@" > "$MARKER"\n')
    home = tmp_path / "home"
    ca = home / ".config" / "openshell" / "gateways" / "review-01" / "mtls" / "ca.crt"
    ca.parent.mkdir(parents=True)
    ca.write_text("test CA")
    env = dict(os.environ, HOME=str(home), MARKER=str(marker),
               PATH=f"{bindir}:{os.environ['PATH']}")
    result = run_make("saw-ssh", "OPENSHELL_SAW_NAME=review-01",
                      "SANDBOX_NAME=cuda-sandbox", "WORKSPACE=cuda-dev", env=env)
    assert result.returncode == 0, result.stderr
    args = marker.read_text().splitlines()
    assert "ProxyCommand=openshell ssh-proxy --gateway-name review-01 --name cuda-sandbox --workspace cuda-dev" in args
    assert args[-1] == "sandbox@openshell-cuda-sandbox.cuda-dev"


def test_lint_checks_each_shell_file_and_uses_ci_python(tmp_path):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    marker = tmp_path / "lint-calls"
    executable(bindir / "helm", 'printf "helm %s\\n" "$*" >> "$MARKER"\n')
    executable(bindir / "python", 'printf "python %s\\n" "$*" >> "$MARKER"\n')
    executable(bindir / "uv", 'printf "unexpected uv\\n" >&2\nexit 19\n')
    bash_stub = bindir / "bash"
    bash_stub.write_text('''#!/bin/bash
set -euo pipefail
if [[ "$1" == -n ]]; then printf 'bash %s\\n' "$2" >> "$MARKER"; fi
exec /bin/bash "$@"
''')
    bash_stub.chmod(0o755)
    env = dict(os.environ, CI="true", MARKER=str(marker),
               PATH=f"{bindir}:{os.environ['PATH']}")
    for target, static, interface in (
        ("lint", True, True), ("lint-static", True, False), ("lint-interface", False, True),
    ):
        marker.write_text("")
        result = run_make(target, "PYTHON=python", env=env)
        assert result.returncode == 0, result.stderr
        calls = marker.read_text().splitlines()
        shell_files = [call.removeprefix("bash ") for call in calls if call.startswith("bash ")]
        assert (len(shell_files) >= 42) == static
        assert len(shell_files) == len(set(shell_files))
        assert "charts/openshell-saw/files/prepare.sh" not in shell_files
        assert ("scripts/test-deployment.sh" in shell_files) == static
        assert ("python scripts/lint-rendered-shell.py" in calls) == static
        assert sum(call.startswith("python -m pytest") for call in calls) == int(interface)
        helm_calls = [call for call in calls if call.startswith("helm ")]
        if static:
            # Helm lint deliberately softens template fail() guards and cannot
            # accept --api-versions. Real template renders must therefore check
            # enabled runtime paths with synthetic discovery as well.
            gateway = next(call for call in helm_calls if call.startswith(
                "helm template saw-lint charts/openshell-saw-kubernetes"))
            assert "-f tests/fixtures/saw-kubernetes-values.yaml" in gateway
            assert "--api-versions agents.x-k8s.io/v1beta1/Sandbox" in gateway
            assert "--api-versions policy.networking.k8s.io/v1alpha1/AdminNetworkPolicy" in gateway
            policy = next(call for call in helm_calls if call.startswith(
                "helm template runtime-lint charts/saw-runtime-policies"))
            assert "/container-values.yaml" in policy
            assert "--api-versions admissionregistration.k8s.io/v1/ValidatingAdmissionPolicy" in policy
            assert "helm lint charts/agent-sandbox" in helm_calls
            assert "helm lint charts/saw-runtime-policies" in helm_calls
            assert "helm lint charts/saw-kubernetes-identity" in helm_calls
            identity = next(call for call in helm_calls if call.startswith(
                "helm template identity-lint charts/saw-kubernetes-identity"))
            assert "--namespace saw-lint-trusted" in identity
            assert "-f tests/fixtures/saw-kubernetes-identity-values.yaml" in identity
            assert "sandboxName" not in identity
            assert "helm template agent-sandbox charts/agent-sandbox --namespace agent-sandbox-system --set enabled=true" in helm_calls


def test_default_python_suite_includes_offline_kubernetes_runtime():
    # A suite launched by make may inherit its explicit TEST_PATHS through both
    # the environment and recursive MAKEFLAGS. Inspect the fresh default here.
    env = {key: value for key, value in os.environ.items()
           if key not in {"MAKEFLAGS", "MFLAGS", "MAKEOVERRIDES", "TEST_PATHS", "PYTEST_ARGS"}}
    result = run_make("--dry-run", "test", "PYTHON=python3", env=env)
    assert result.returncode == 0, result.stderr
    assert "tests/kubernetes_runtime" in result.stdout
    assert "test-stock-protobuf.py" not in result.stdout  # optional explicit SDK environment


def test_saw_create_preserves_special_characters_in_environment(tmp_path):
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    (scripts / "check-saw-name.sh").symlink_to(ROOT / "scripts" / "check-saw-name.sh")
    executable(scripts / "openshell-saw-create.sh", 'printf "%s" "$API_KEY" > "$MARKER"\n')
    marker = tmp_path / "captured"
    key = 'space $HOME $(false) "quote" * apostrophe\'s'
    env = dict(os.environ, API_KEY=key, MARKER=str(marker))
    result = run_make("saw-create", "OPENSHELL_SAW_NAME=test-saw",
                      f"SCRIPTS_DIR={scripts}", env=env)
    assert result.returncode == 0, result.stderr
    assert marker.read_text() == key
    assert key not in result.stdout + result.stderr


def test_canonical_script_failure_is_visible(tmp_path):
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    executable(scripts / "saw-list.sh", 'echo "registry access denied" >&2\nexit 17\n')
    result = run_make("saw-list", f"SCRIPTS_DIR={scripts}")
    assert result.returncode != 0
    assert "registry access denied" in result.stderr


def test_key_generation_preserves_private_key_and_recovers_public_key(tmp_path):
    key = tmp_path / "keys" / "saw key"
    secret_file = tmp_path / "values-secret.yaml"
    env = dict(os.environ, SSH_KEY_PATH=str(key), VALUES_SECRET=str(secret_file))
    first = run_make("ssh-key-generate", env=env)
    assert first.returncode == 0, first.stderr
    private = key.read_bytes()
    public = key.with_name(key.name + ".pub")
    public.unlink()
    second = run_make("ssh-key-generate", env=env)
    assert second.returncode == 0, second.stderr
    assert key.read_bytes() == private
    assert public.read_text().startswith("ssh-ed25519 ")
    assert secret_file.exists()


def test_prereqs_distinguish_missing_operator_from_access_failure(tmp_path):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    executable(bindir / "uv", 'exit 0\n')
    executable(bindir / "openshell", 'printf "openshell 0.1.10\\n"\n')
    executable(bindir / "oc", '''
case "$*" in
  whoami) exit 0 ;;
  "get network.config cluster -o json")
    echo '{"status":{"clusterNetwork":[{"cidr":"10.232.0.0/14"}],"serviceNetwork":["172.231.0.0/16"]}}' ;;
  "get service kubernetes -n default -o json")
    echo '{"spec":{"clusterIP":"172.231.0.1","ports":[{"port":443,"protocol":"TCP"}]}}' ;;
  "get endpointslice -n default -l kubernetes.io/service-name=kubernetes -o json")
    echo '{"items":[{"addressType":"IPv4","ports":[{"port":6443,"protocol":"TCP"}],"endpoints":[{"addresses":["10.10.10.10"]}]}]}' ;;
  "get storageclass -o json")
    echo '{"items":[{"metadata":{"annotations":{"storageclass.kubernetes.io/is-default-class":"true"}}}]}' ;;
  "get nodes -o json")
    echo '{"items":[{"spec":{},"status":{"conditions":[{"type":"Ready","status":"True"}]}}]}' ;;
  "get csv -n openshift-cnv -o json")
    if [[ "${OC_MODE}" == denied ]]; then
      echo "Forbidden" >&2
      exit 3
    fi
    echo '{"items":[]}' ;;
  *) echo "unexpected oc call" >&2; exit 4 ;;
esac
''')
    base = dict(os.environ, PATH=f"{bindir}:{os.environ['PATH']}")
    missing = run_make("quickstart-prereqs-check", env=dict(base, OC_MODE="missing"))
    assert missing.returncode != 0
    assert "not installed" in missing.stderr
    denied = run_make("quickstart-prereqs-check", env=dict(base, OC_MODE="denied"))
    assert denied.returncode != 0
    assert "Forbidden" in denied.stderr
    assert "not installed" not in denied.stderr


def test_pattern_prereqs_do_not_require_operators(tmp_path):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    executable(bindir / "uv", 'exit 0\n')
    executable(bindir / "openshell", 'printf "openshell 0.1.10\\n"\n')
    executable(bindir / "oc", '''
case "$*" in
  whoami) exit 0 ;;
  "get network.config cluster -o json")
    echo '{"status":{"clusterNetwork":[{"cidr":"10.232.0.0/14"}],"serviceNetwork":["172.231.0.0/16"]}}' ;;
  "get service kubernetes -n default -o json")
    echo '{"spec":{"clusterIP":"172.231.0.1","ports":[{"port":443,"protocol":"TCP"}]}}' ;;
  "get endpointslice -n default -l kubernetes.io/service-name=kubernetes -o json")
    echo '{"items":[{"addressType":"IPv4","ports":[{"port":6443,"protocol":"TCP"}],"endpoints":[{"addresses":["10.10.10.10"]}]}]}' ;;
  "get storageclass -o json")
    echo '{"items":[{"metadata":{"annotations":{"storageclass.kubernetes.io/is-default-class":"true"}}}]}' ;;
  "get nodes -o json")
    echo '{"items":[{"spec":{},"status":{"conditions":[{"type":"Ready","status":"True"}]}}]}' ;;
  "get routes -n openshift-image-registry -o json") echo '{"items":[]}' ;;
  *) echo "unexpected oc call: $*" >&2; exit 4 ;;
esac
''')
    env = dict(os.environ, PATH=f"{bindir}:{os.environ['PATH']}",
               CA_OUT=str(tmp_path / "ingress-ca.pem"))
    result = run_make("prereqs-check", env=env)
    assert result.returncode == 0, result.stderr
    assert "Default StorageClass: available" in result.stdout


def test_prereqs_reject_incompatible_openshell_cli(tmp_path):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    executable(bindir / "uv", 'exit 0\n')
    executable(bindir / "openshell", 'printf "openshell 0.0.116\\n"\n')
    executable(bindir / "oc", 'echo "oc must not run" >&2\nexit 9\n')
    env = dict(os.environ, PATH=f"{bindir}:{os.environ['PATH']}")
    result = run_make("prereqs-check", env=env)
    assert result.returncode != 0
    values = yaml.safe_load((ROOT / "charts/openshell-saw/values.yaml").read_text())
    expected = values["bom"]["spec"]["openshell"]["cli"]["version"]
    assert f"does not match gateway BOM {expected}" in result.stderr
    assert "oc must not run" not in result.stderr


def test_both_prereq_modes_require_uv_before_cluster_calls(tmp_path):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for tool in ("oc", "helm", "jq", "openssl", "openshell"):
        executable(bindir / tool, 'echo "cluster tool must not run" >&2\nexit 9\n')
    # Isolate PATH: uv can be installed in /usr/bin on the developer's host.
    for tool in ("make", "bash"):
        (bindir / tool).symlink_to(shutil.which(tool))
    env = dict(os.environ, PATH=str(bindir))
    for target in ("prereqs-check", "quickstart-prereqs-check"):
        result = run_make(target, env=env)
        assert result.returncode != 0
        assert "uv is required" in result.stderr
        assert "cluster tool must not run" not in result.stderr


def test_logout_clears_gateway_when_oidc_revocation_fails(tmp_path):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    creds = tmp_path / "credentials"
    creds.mkdir()
    for name in ("alice", "bob"):
        (creds / name).write_text("stored credential")
    log = tmp_path / "logout.log"
    token_dir = tmp_path / "oidc"
    token_dir.mkdir()
    token = token_dir / "token.json"
    token.write_text('{"issuer_url":"https://login.example.test","refresh_token":"fake"}')
    executable(bindir / "curl", 'echo oidc >> "$LOGOUT_LOG"\nexit 7\n')
    executable(bindir / "openshell", '''
if [[ "$*" == 'gateway list -o json' ]]; then
  printf '%s\\n' '[{"name":"alice"},{"name":"bob"}]'
elif [[ "$1 $2" == 'gateway logout' ]]; then
  echo "gateway:$3" >> "$LOGOUT_LOG"
  rm "$CREDENTIALS_DIR/$3"
else
  echo "unexpected openshell command" >&2
  exit 2
fi
''')
    env = dict(os.environ, LOGOUT_LOG=str(log), CREDENTIALS_DIR=str(creds),
               OIDC_TOKEN_DIR=str(token_dir), OIDC_CA_BUNDLE="",
               OPENSHELL_SAW_NAME="", PATH=f"{bindir}:{os.environ['PATH']}")
    result = run_make("logout", env=env)
    assert result.returncode != 0
    assert log.read_text().splitlines() == ["oidc", "gateway:alice", "gateway:bob"]
    assert not token.exists()
    assert list(creds.iterdir()) == []
    assert "revocations or local cleanup" in result.stderr


def test_local_logout_can_select_one_gateway(tmp_path):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    creds = tmp_path / "credentials"
    creds.mkdir()
    for name in ("alice", "bob"):
        (creds / name).write_text("stored credential")
    executable(bindir / "openshell", '''
if [[ "$*" == 'gateway list -o json' ]]; then
  printf '%s\\n' '[{"name":"alice"},{"name":"bob"}]'
elif [[ "$1 $2" == 'gateway logout' ]]; then
  rm "$CREDENTIALS_DIR/$3"
else
  exit 2
fi
''')
    env = dict(os.environ, CREDENTIALS_DIR=str(creds), OPENSHELL_SAW_NAME="alice",
               PATH=f"{bindir}:{os.environ['PATH']}")
    result = subprocess.run(["bash", str(ROOT / "scripts/oidc-login.sh"), "gateway-logout"],
                            cwd=ROOT, env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert sorted(path.name for path in creds.iterdir()) == ["bob"]


@pytest.mark.parametrize("failure", ["", "keycloak", "openshell-gateway-docker-image"])
def test_quickstart_delete_stops_after_the_first_failure(tmp_path, failure):
    log = tmp_path / "calls"
    executable(tmp_path / "keycloak-delete.sh", 'echo keycloak >> "$CALLS"\n[[ "$FAIL_AT" != keycloak ]]\n')
    executable(tmp_path / "helm-uninstall-if-present.sh",
               'echo "$1 $2" >> "$CALLS"\n[[ "$FAIL_AT" != "$1" ]]\n')
    env = dict(os.environ, CALLS=str(log), FAIL_AT=failure)
    result = run_make("quickstart-delete", f"SCRIPTS_DIR={tmp_path}", "BUILD_NS=build-test", env=env)
    expected = ["keycloak", "openshell-gateway-image build-test", "openshell-gateway-docker-image build-test",
                "nemoclaw-imagestream build-test", "nemoclaw-cli-imagestream build-test",
                "governance-interceptor-image build-test"]
    if failure:
        stop = next(index for index, call in enumerate(expected) if call.split()[0] == failure)
        expected = expected[:stop + 1]
    assert (result.returncode == 0) == (not failure), result.stderr
    assert log.read_text().splitlines() == expected


@pytest.mark.parametrize("tag", ["latest", "sha-review"])
def test_image_mirror_uses_selected_ghcr_tag_without_fallback(tmp_path, tag):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    log = tmp_path / "mirror.log"
    executable(bindir / "uname", 'printf "Linux\\n"\n')
    executable(bindir / "oc", r'''case "$*" in
  "whoami --show-token") echo test-session-token ;;
  "get routes -n openshift-image-registry -o json")
    echo '{"items":[{"metadata":{"name":"default-route"},"spec":{"host":"registry.example"}}]}' ;;
  "image mirror "*)
    echo "$*" >> "$MIRROR_LOG"
    if [[ "${FAIL_MIRROR:-0}" == 1 ]]; then echo "manifest unknown" >&2; exit 2; fi ;;
  "tag "*) echo "$*" >> "$MIRROR_LOG" ;;
  "registry login "*) echo "$*" >> "$LOGIN_LOG" ;;
  *) : ;;
esac
''')
    logins = tmp_path / "login.log"
    env = dict(os.environ, PATH=f"{bindir}:{os.environ['PATH']}", MIRROR_LOG=str(log), LOGIN_LOG=str(logins))
    env.pop("XDG_RUNTIME_DIR", None)   # the utility container has none
    result = run_make("images-mirror", f"IMAGE_TAG={tag}", env=env)
    assert result.returncode == 0, result.stderr
    assert "test-session-token" not in result.stdout + result.stderr
    # Login and mirror share a private auth file, never the default location.
    login, = logins.read_text().splitlines()
    auth = login.split("--registry-config=", 1)[1]
    assert auth.endswith("/auth.json") and not Path(auth).exists()
    log.write_text(log.read_text().replace(f" --registry-config={auth}", ""))
    expected = [
        f"image mirror ghcr.io/validatedpatterns-sandbox/openshell-gateway:{tag} "
        f"registry.example/openshell-agents/openshell-gateway:{tag} "
        "--keep-manifest-list=true"]
    destinations = f"openshell-gateway:{tag}"
    if tag != "latest":
        expected.append(f"tag openshell-agents/openshell-gateway:{tag} openshell-agents/openshell-gateway:latest")
        destinations += " and openshell-gateway:latest"
    assert log.read_text().splitlines() == expected
    assert f"Mirrored openshell-gateway:{tag} as {destinations}." in result.stdout
    assert "deprecated" not in result.stderr
    log.unlink()
    result = run_make("images-mirror", "IMAGE_TAG=sha-missing", env=dict(env, FAIL_MIRROR="1"))
    assert result.returncode != 0
    assert len(log.read_text().splitlines()) == 1
    assert ":latest" not in log.read_text()
    assert "image mirror failed for ghcr.io/validatedpatterns-sandbox/openshell-gateway:sha-missing" in result.stderr


@pytest.mark.parametrize("tag", ["latest", "sha-review"])
@pytest.mark.parametrize("job_fails", [False, True])
def test_image_mirror_without_a_session_token_uses_job_credentials(tmp_path, tag, job_fails):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    log = tmp_path / "oc.log"
    job = tmp_path / "job.yaml"
    executable(bindir / "uname", 'echo Linux\n')
    executable(bindir / "oc", r'''echo "$*" >> "$OC_LOG"
case "$*" in
  "whoami --show-token")
    echo "error: no token is currently in use for this session" >&2; exit 1 ;;
  "registry login "*|"image mirror "*|"get routes "*) exit 99 ;;
  "apply -n ci-build -f -") cat > "$JOB_SPEC" ;;
  "get job mirror-openshell-gateway "*succeeded*)
    if [[ "$JOB_FAILS" == 0 ]]; then echo 1; fi ;;
  "get job mirror-openshell-gateway "*Failed*)
    if [[ "$JOB_FAILS" == 1 ]]; then echo True; fi ;;
  "logs "*)
    if [[ "$JOB_FAILS" == 1 ]]; then echo "manifest unknown"; fi ;;
esac
exit 0
''')
    env = dict(os.environ, PATH=f"{bindir}:{os.environ['PATH']}", OC_LOG=str(log),
               JOB_SPEC=str(job), JOB_FAILS=str(int(job_fails)), SAW_MIRROR_IN_CLUSTER="0")
    result = run_make("images-mirror", f"IMAGE_TAG={tag}", "BUILD_NS=ci-build",
                      "IMAGE_REPO=ghcr.io/example", env=env)
    assert (result.returncode != 0) is job_fails, result.stderr
    assert "No bearer token in the current session; using in-cluster image mirror jobs." in result.stdout
    assert "no token is currently in use" not in result.stderr
    calls = log.read_text().splitlines()
    assert "whoami --show-token" in calls
    assert not any(call.startswith(("registry login ", "image mirror ", "get routes ", "login "))
                   for call in calls)
    assert any("mirror-images-rbac.yaml" in call and "-n ci-build" in call for call in calls)
    rendered = yaml.safe_load(job.read_text())
    pod = rendered["spec"]["template"]["spec"]
    assert pod["serviceAccountName"] == "image-mirror"
    container = pod["containers"][0]
    settings = {item["name"]: item["value"] for item in container["env"]}
    assert settings["MIRROR_REPO"] == "ghcr.io/example"
    assert settings["MIRROR_TAG"] == tag
    assert settings["MIRROR_NAMESPACE"] == "ci-build"
    assert "/var/run/secrets/kubernetes.io/serviceaccount/token" in container["command"][2]
    tags = [call for call in calls if call.startswith("tag ")]
    if job_fails:
        assert "image mirror failed for ghcr.io/example/openshell-gateway:" + tag in result.stderr
        assert not tags
    elif tag != "latest":
        assert tags == [f"tag ci-build/openshell-gateway:{tag} ci-build/openshell-gateway:latest"]
    else:
        assert not tags


def test_in_cluster_mirror_copies_the_entire_manifest_list():
    template = (ROOT / "scripts/mirror-images-job.yaml").read_text()
    assert "skopeo copy --all --src-tls-verify=true" in template


def test_public_image_check_ignores_login_and_reports_private_packages(tmp_path):
    import yaml

    action = yaml.safe_load((ROOT / ".github/actions/verify-public-image/action.yml").read_text())
    bindir = tmp_path / "bin"
    bindir.mkdir()
    executable(bindir / "docker", r'''[[ "$1" == --config ]]
[[ -d "$2" && ! -e "$2/config.json" ]]
[[ "$3 $4" == "manifest inspect" ]]
[[ "$5" == "$IMAGE" ]]
printf '%s' "$2" > "$AUTH_LOG"
exit "${DOCKER_STATUS:-0}"
''')
    log = tmp_path / "auth.log"
    env = dict(os.environ, PATH=f"{bindir}:{os.environ['PATH']}", AUTH_LOG=str(log),
               IMAGE="ghcr.io/example/image@sha256:" + "a" * 64)
    for status in ("0", "1"):
        result = subprocess.run(["bash", "-c", action["runs"]["steps"][0]["run"]],
                                env=dict(env, DOCKER_STATUS=status), capture_output=True, text=True)
        assert result.returncode == int(status), result.stderr
        assert not Path(log.read_text()).exists()
        if status == "1":
            assert "visibility to Public" in result.stdout


@pytest.mark.parametrize("target", ["sandbox-build", "cli-build", "gateway-build-podman",
                                    "governance-interceptor-build"])
@pytest.mark.parametrize("repo", [None, "ghcr.io/validatedpatterns-sandbox", "ghcr.io/VALIDATEDPATTERNS-SANDBOX/", "ghcr.io/example"])
def test_manual_builds_keep_images_local_unless_safe_destination_is_explicit(tmp_path, target, repo):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    log = tmp_path / "calls"
    executable(bindir / "oc", r'''echo "oc $*" >> "$CALLS"
case "$*" in
  "start-build nemoclaw-discovery-runtime "*) echo build.build.openshift.io/nemoclaw-discovery-runtime-1 ;;
  "get build.build.openshift.io/nemoclaw-discovery-runtime-1 "*)
    case "$*" in
      *status.phase*) printf Complete ;;
      *imageDigest*) printf 'sha256:%064d' 0 ;;
    esac ;;
esac
''')
    executable(bindir / "helm", 'echo "helm $*" >> "$CALLS"\n')
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    shutil.copy2(ROOT / "scripts/check-build-repo.sh", scripts / "check-build-repo.sh")
    shutil.copytree(ROOT / "scripts/lib", scripts / "lib")
    executable(scripts / "push-image.sh", 'echo "push $*" >> "$CALLS"\n')
    env = dict(os.environ, PATH=f"{bindir}:{os.environ['PATH']}", CALLS=str(log))
    env.pop("IMAGE_REPO", None)
    env.pop("PUSH_IMAGE_REPO", None)
    args = [target, f"SCRIPTS_DIR={scripts}"]
    if target == "sandbox-build":
        args.append("BUILD_ARCH=amd64")
    if repo is not None:
        args.append(f"IMAGE_REPO={repo}")
    result = run_make(*args, env=env)
    if repo and repo.lower().rstrip("/") == "ghcr.io/validatedpatterns-sandbox":
        assert result.returncode != 0
        assert "CI" in result.stderr
        assert not log.exists(), "reject before any cluster mutations"
    else:
        assert result.returncode == 0, result.stderr
        calls = log.read_text()
        if repo is None:
            assert "push " not in calls
            assert "output.externalImage=ghcr.io" not in calls
        elif target == "governance-interceptor-build":
            assert "output.externalImage=ghcr.io/example/governance-interceptor:v0.1.10" in calls
        else:
            assert "push " in calls and "ghcr.io/example" in calls


def test_public_image_check_targets_the_published_tag():
    import yaml
    action = yaml.safe_load((ROOT / ".github/actions/build-push-image/action.yml").read_text())
    verify = next(s for s in action["runs"]["steps"]
                  if s.get("uses") == "./.github/actions/verify-public-image")
    assert verify["with"]["image"] == "ghcr.io/${{ steps.meta.outputs.owner }}/${{ inputs.image_name }}:sha-${{ github.sha }}"


def test_platform_builds_keep_the_repository_source_label():
    action = yaml.safe_load((ROOT / ".github/actions/build-push-image/action.yml").read_text())
    builds = [s for s in action["runs"]["steps"] if s.get("uses", "").startswith("docker/build-push-action")]
    assert len(builds) == 2
    assert {b["with"]["labels"] for b in builds} == {
        "org.opencontainers.image.source=https://github.com/${{ github.repository }}"}


@pytest.mark.parametrize("name", ["build-nemoclaw-sandbox.yml", "build-nemoclaw-cli.yml",
                                  "build-governance-interceptor.yml", "build-openshell-gateway.yml",
                                  "credential-proxy.yml"])
def test_platform_builds_report_independently_and_merge_needs_both(name):
    text = (ROOT / ".github/workflows" / name).read_text()
    workflow = yaml.safe_load(text)
    build, merge = workflow["jobs"]["build"], workflow["jobs"]["merge"]
    assert build["strategy"]["fail-fast"] is False
    matrix = build["strategy"]["matrix"]
    platforms = matrix.get("platform") or [e["platform"] for e in matrix["include"]]
    assert set(platforms) == {"linux/amd64", "linux/arm64"}
    publisher = "publish" if "publish" in workflow["jobs"] else "build"
    assert merge["needs"] == publisher
    assert workflow["jobs"][publisher]["strategy"] == build["strategy"]
    assert text.count(".github/actions/merge-image/**") == 2


def test_merge_downloads_only_its_own_image_digests():
    import fnmatch
    merge = yaml.safe_load((ROOT / ".github/actions/merge-image/action.yml").read_text())
    build = yaml.safe_load((ROOT / ".github/actions/build-push-image/action.yml").read_text())
    pattern = next(s for s in merge["runs"]["steps"]
                   if s.get("uses", "").startswith("actions/download-artifact"))["with"]["pattern"]
    upload = next(s for s in build["runs"]["steps"]
                  if s.get("uses", "").startswith("actions/upload-artifact"))["with"]["name"]
    assert upload == "digests-${{ inputs.image_name }}-${{ steps.plat.outputs.suffix }}"
    own = pattern.replace("${{ inputs.image_name }}", "openshell-gateway")
    assert fnmatch.fnmatchcase("digests-openshell-gateway-linux-arm64", own)
    # The docker disk shares the prefix; its digests must not join the podman tag.
    assert not fnmatch.fnmatchcase("digests-openshell-gateway-docker-linux-arm64", own)


@pytest.mark.parametrize("phase,digest", [("Complete", "sha256:" + "a" * 64), ("Failed", "sha256:" + "b" * 64), ("Complete", ""), ("Complete", "sha256:")])
def test_sandbox_build_consumes_only_its_completed_discovery_build(tmp_path, phase, digest):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    log = tmp_path / "calls"
    executable(bindir / "oc", r'''echo "oc $*" >> "$CALLS"
case "$*" in
  "start-build nemoclaw-discovery-runtime "*) echo build.build.openshift.io/nemoclaw-discovery-runtime-7 ;;
  "get build.build.openshift.io/nemoclaw-discovery-runtime-7 "*)
    case "$*" in
      *status.phase*) printf '%s' "$DISCOVERY_PHASE" ;;
      *imageDigest*) printf '%s' "$DISCOVERY_DIGEST" ;;
    esac ;;
  "get nodes -o json") echo '{"items":[{"spec":{},"status":{"nodeInfo":{"architecture":"arm64"}}}]}' ;;
esac
''')
    executable(bindir / "helm", 'echo "helm $*" >> "$CALLS"\n')
    env = dict(os.environ, PATH=f"{bindir}:{os.environ['PATH']}", CALLS=str(log),
               DISCOVERY_PHASE=phase, DISCOVERY_DIGEST=digest)
    env.pop("PUSH_IMAGE_REPO", None)
    result = run_make("sandbox-build", "IMAGE_REPO=", "BUILD_NS=test-build", env=env)
    calls = log.read_text().splitlines()
    if phase != "Complete" or len(digest) != 71:
        assert result.returncode != 0
        assert not any("start-build nemoclaw-sandbox " in line for line in calls)
        assert not any("source.discoveryImage=image-registry." in line for line in calls)
    else:
        assert result.returncode == 0, result.stderr
        pinned = next(i for i, line in enumerate(calls) if "source.discoveryImage=image-registry." in line)
        start = next(i for i, line in enumerate(calls) if "start-build nemoclaw-sandbox " in line)
        assert pinned < start
        assert f"source.discoveryImage=image-registry.openshift-image-registry.svc:5000/test-build/nemoclaw-discovery-runtime@{digest}" in calls[pinned]
        assert "build.targetArch=arm64" in calls[pinned]
        assert any("get build.build.openshift.io/nemoclaw-discovery-runtime-7 " in line and "imageDigest" in line for line in calls)
        assert not any("get bc/" in line for line in calls)


@pytest.mark.parametrize("terminal", ["Complete", "Failed", "Cancelled", "Error"])
def test_discovery_log_error_does_not_hide_build_phase(tmp_path, terminal):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    log = tmp_path / "calls"
    executable(bindir / "oc", r'''echo "oc $*" >> "$CALLS"
case "$*" in
  "start-build nemoclaw-discovery-runtime "*) echo build.build.openshift.io/nemoclaw-discovery-runtime-8 ;;
  "logs "*) echo 'build is pending' >&2; exit 1 ;;
  "get build.build.openshift.io/nemoclaw-discovery-runtime-8 "*)
    case "$*" in
      *status.phase*)
        if [ -e "$PHASE_COUNT" ]; then printf '%s' "$TERMINAL_PHASE";
        else touch "$PHASE_COUNT"; printf Pending; fi ;;
      *imageDigest*) printf 'sha256:%064d' 0 ;;
    esac ;;
  "wait "*) echo 'terminal-phase polling required' >&2; exit 99 ;;
esac
''')
    executable(bindir / "helm", 'echo "helm $*" >> "$CALLS"\n')
    executable(bindir / "sleep", 'echo "sleep $*" >> "$CALLS"\n')
    env = dict(os.environ, PATH=f"{bindir}:{os.environ['PATH']}", CALLS=str(log),
               TERMINAL_PHASE=terminal, PHASE_COUNT=str(tmp_path / "phase-count"))
    env.pop("PUSH_IMAGE_REPO", None)
    result = run_make("sandbox-build", "IMAGE_REPO=", "BUILD_NS=test-build", "BUILD_ARCH=amd64", env=env)
    calls = log.read_text().splitlines()
    assert sum("status.phase" in line for line in calls) >= 2
    assert not any("oc wait " in line for line in calls)
    if terminal == "Complete":
        assert result.returncode == 0, result.stderr
        assert any("start-build nemoclaw-sandbox " in line for line in calls)
    else:
        assert result.returncode != 0
        assert terminal in result.stderr
        assert not any("start-build nemoclaw-sandbox " in line for line in calls)
        assert not any("imageDigest" in line for line in calls)


def fake_cluster(tmp_path, vms, vmis='{"items": []}'):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (tmp_path / "vms.json").write_text(vms)
    (tmp_path / "vmis.json").write_text(vmis)
    executable(bin_dir / "oc", f'case " $* " in *" vmi "*) cat "{tmp_path}/vmis.json";; '
                               f'*) cat "{tmp_path}/vms.json";; esac\n')
    executable(bin_dir / "virtctl", f'echo "$*" >> "{tmp_path}/restarted"\n')
    return dict(os.environ, PATH=f"{bin_dir}:{os.environ['PATH']}")


PENDING_VMS = """{"items": [
  {"metadata": {"name": "alice", "namespace": "saw-alice"},
   "status": {"conditions": [{"type": "Ready", "status": "True"},
                             {"type": "RestartRequired", "status": "True"}]}},
  {"metadata": {"name": "bob", "namespace": "saw-bob"},
   "status": {"conditions": [{"type": "Ready", "status": "True"}]}}
]}"""


def test_saw_list_includes_manual_and_pattern_vms(tmp_path):
    env = fake_cluster(tmp_path, PENDING_VMS)
    executable(tmp_path / "bin/helm", """[[ "$*" == 'list -A -o json' ]]
echo '[{"name":"alice","namespace":"saw-alice","chart":"openshell-saw-1","status":"deployed","updated":"today"}]'
""")
    result = run_make("saw-list", env=env)
    assert result.returncode == 0, result.stderr
    assert [line.split()[:3] for line in result.stdout.splitlines()[1:]] == [
        ["alice", "saw-alice", "deployed"], ["bob", "saw-bob", "Pattern"]]


@pytest.mark.parametrize("script,first_phase,second_phase", [
    ("saw-delete.sh", "pre-delete", "delete"),
    ("pattern-operator-cleanup.sh", "mark", "cleanup"),
    ("pattern-pipelines-cleanup.sh", "mark", "cleanup"),
])
def test_teardown_phase_rejects_invalid_arguments_before_cluster_calls(
        tmp_path, script, first_phase, second_phase):
    marker = tmp_path / "called"
    for tool in ("oc", "helm"):
        executable(tmp_path / tool, 'touch "$MARKER"; exit 99')
    env = dict(os.environ, MARKER=str(marker), PATH=f"{tmp_path}:{os.environ['PATH']}")
    env.pop("OPENSHELL_SAW_NAME", None)
    for args in ([], ["typo"], [first_phase, "extra"], [second_phase, "extra"]):
        result = subprocess.run([ROOT / "scripts" / script, *args],
                                env=env, capture_output=True, text=True)
        assert result.returncode == 2, result.stderr
        assert f"Usage: {script} {first_phase}|{second_phase}" in result.stderr
        assert not marker.exists()


@pytest.mark.parametrize("ownership", ["true", "false", "absent", "api-error"])
@pytest.mark.parametrize("target", ["sandbox-pre-delete", "saw-delete"])
def test_saw_delete_scopes_helm_and_namespace_cleanup(tmp_path, ownership, target):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    log = tmp_path / "calls"
    executable(bindir / "oc", """echo "oc $*" >> "$CALLS"
case "$*" in
  'get namespaces -o json')
    case "$OWNERSHIP" in
      absent) echo '{"items":[]}' ;;
      api-error) exit 17 ;;
      *) printf '{"items":[{"metadata":{"name":"saw-alice","labels":{"openshell.pattern/saw":"%s"}}}]}' "$OWNERSHIP" ;;
    esac ;;
  'api-resources -o name') printf 'virtualmachines.kubevirt.io\\ndatavolumes.cdi.kubevirt.io\\n' ;;
  'delete '*) ;;
  *) exit 99 ;;
esac
""")
    executable(bindir / "helm", """echo "helm $*" >> "$CALLS"
case "$*" in
  'list -n saw-alice -o json') echo '[{"name":"alice"}]' ;;
  'uninstall alice -n saw-alice') ;;
  *) exit 99 ;;
esac
""")
    env = dict(os.environ, PATH=f"{bindir}:{os.environ['PATH']}", OWNERSHIP=ownership, CALLS=str(log))
    env.pop("SAW_NS", None)  # Let the nested Make derive the namespace from alice.
    result = run_make(target, "OPENSHELL_SAW_NAME=alice", "DEPLOYMENT_MODE=vm", env=env)
    assert (result.returncode == 0) == (ownership != "api-error"), result.stderr
    mutations = [line for line in log.read_text().splitlines()
                 if line.startswith(("oc delete ", "helm uninstall "))]
    expected = []
    if ownership in ("true", "false"):
        expected = ["oc delete vm alice -n saw-alice --wait=false --ignore-not-found=true",
                    "oc delete dv alice-root -n saw-alice --wait=false --ignore-not-found=true"]
        if target == "saw-delete":
            expected.append("helm uninstall alice -n saw-alice")
    if ownership == "true" and target == "saw-delete":
        expected.append("oc delete namespace saw-alice --wait=false")
    assert mutations == expected


def test_saw_restart_pending_lists_without_confirm(tmp_path):
    """Switching the governance engine changes each VM's gateway.toml, but
    KubeVirt only marks running VMs RestartRequired (PR #52 review)."""
    env = fake_cluster(tmp_path, PENDING_VMS)
    result = run_make("saw-restart-pending", env=env)
    assert result.returncode == 0, result.stderr
    assert "alice" in result.stdout and "bob" not in result.stdout
    assert "CONFIRM=yes" in result.stdout
    assert not (tmp_path / "restarted").exists()


def test_saw_restart_pending_restarts_only_pending_vms(tmp_path):
    env = fake_cluster(tmp_path, PENDING_VMS)
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    shutil.copy2(ROOT / "scripts/saw-restart-pending.sh", scripts)
    (scripts / "lib").symlink_to(ROOT / "scripts/lib", target_is_directory=True)
    executable(scripts / "openshell-saw-restart.sh",
               'printf "%s %s\\n" "$SAW_NS" "$VM_NAME" >> "$RESTARTED"\n')
    env["RESTARTED"] = str(tmp_path / "restarted")
    result = run_make("saw-restart-pending", "CONFIRM=yes", f"SCRIPTS_DIR={scripts}", env=env)
    assert result.returncode == 0, result.stderr
    assert (tmp_path / "restarted").read_text() == "saw-alice alice\n"


CHECKSUM_VMS = """{"items": [
  {"metadata": {"name": "alice", "namespace": "saw-alice"},
   "spec": {"template": {"metadata": {"annotations": {
     "openshell.pattern/installer-checksum": "new", "openshell.pattern/cloudinit-checksum": "c1"}}}},
   "status": {"conditions": [{"type": "Ready", "status": "True"}]}},
  {"metadata": {"name": "bob", "namespace": "saw-bob"},
   "spec": {"template": {"metadata": {"annotations": {
     "openshell.pattern/installer-checksum": "same", "openshell.pattern/cloudinit-checksum": "c1"}}}},
   "status": {"conditions": [{"type": "Ready", "status": "True"}]}},
  {"metadata": {"name": "carol", "namespace": "saw-carol"},
   "spec": {"template": {"metadata": {"annotations": {
     "openshell.pattern/installer-checksum": "new"}}}},
   "status": {"conditions": []}}
]}"""

CHECKSUM_VMIS = """{"items": [
  {"metadata": {"name": "alice", "namespace": "saw-alice", "annotations": {
     "openshell.pattern/installer-checksum": "old", "openshell.pattern/cloudinit-checksum": "c1"}}},
  {"metadata": {"name": "bob", "namespace": "saw-bob", "annotations": {
     "openshell.pattern/installer-checksum": "same", "openshell.pattern/cloudinit-checksum": "c1"}}}
]}"""


def test_saw_restart_pending_finds_checksum_drift_without_condition(tmp_path):
    """KubeVirt 1.8 does not set RestartRequired when only the template's
    checksum annotations change; a stopped VM (carol) has nothing to restart."""
    env = fake_cluster(tmp_path, CHECKSUM_VMS, CHECKSUM_VMIS)
    result = run_make("saw-restart-pending", env=env)
    assert result.returncode == 0, result.stderr
    assert "alice" in result.stdout
    assert "bob" not in result.stdout and "carol" not in result.stdout


def test_saw_restart_pending_with_nothing_pending(tmp_path):
    env = fake_cluster(tmp_path, '{"items": []}')
    result = run_make("saw-restart-pending", "CONFIRM=yes", env=env)
    assert result.returncode == 0, result.stderr
    assert "No SAW VM" in result.stdout


def install_opts(*args, env=None):
    """EXTRA_HELM_OPTS as `make install` hands it to the pattern framework."""
    if env is None:
        env = {k: v for k, v in os.environ.items()
               if k not in ("GOVERNANCE_ENGINE", "WEB_SEARCH_ENABLED", "EXTRA_HELM_OPTS")}
    return run_make("--eval", 'probe-install-opts:\n\t@printf "%s" "$$EXTRA_HELM_OPTS"',
                    "probe-install-opts", *args, env=env)


def test_pattern_rejects_a_global_apf_install():
    result = run_make("-n", "install", "GOVERNANCE_ENGINE=apf")
    assert result.returncode != 0
    assert "Pattern APF is selected per VM" in result.stderr


def test_values_global_decides_without_an_explicit_engine():
    env = {k: v for k, v in os.environ.items()
           if k not in ("GOVERNANCE_ENGINE", "WEB_SEARCH_ENABLED", "EXTRA_HELM_OPTS")}
    result = install_opts(env=env)
    assert result.returncode == 0, result.stderr
    assert result.stdout == ""


def test_the_engine_switch_keeps_other_helm_options():
    env = {**os.environ, "EXTRA_HELM_OPTS": "--set main.foo=bar"}
    result = install_opts("GOVERNANCE_ENGINE=interceptor", env=env)
    assert result.stdout.split()[:2] == ["--set", "main.foo=bar"]
    assert "global.governance.engine" not in result.stdout


def test_an_unknown_engine_stops_the_install():
    result = install_opts("GOVERNANCE_ENGINE=opa")
    assert result.returncode != 0
    assert "GOVERNANCE_ENGINE must be interceptor or apf" in result.stderr


def test_web_search_can_be_disabled_at_install():
    result = install_opts("WEB_SEARCH_ENABLED=false")
    assert result.returncode == 0, result.stderr
    assert result.stdout.split() == [
        "--set", "main.extraParameters[0].name=global.webSearch.enabled",
        "--set-string", "main.extraParameters[0].value=false"]


def test_confidential_install_propagates_all_four_parameters():
    result = install_opts("GOVERNANCE_ENGINE=interceptor", "WEB_SEARCH_ENABLED=false",
                          "INSTALL_WITH_TRUSTEE=true", "CONFIDENTIAL_HARDWARE=amd-snp",
                          "CONFIDENTIAL_AIRGAP=true")
    assert result.returncode == 0, result.stderr
    fields = [("global.webSearch.enabled", "false"),
              ("global.confidential.enabled", "true"), ("global.confidential.hardware", "amd-snp"),
              ("global.confidential.airgap", "true")]
    expected = []
    for i, (key, value) in enumerate(fields):
        expected += ["--set", f"main.extraParameters[{i}].name={key}",
                     "--set-string", f"main.extraParameters[{i}].value={value}"]
    assert result.stdout.split() == expected


@pytest.mark.parametrize("args", [
    ["INSTALL_WITH_TRUSTEE=true"], ["INSTALL_WITH_TRUSTEE=maybe"],
    ["CONFIDENTIAL_HARDWARE=amd-snp other"], ["CONFIDENTIAL_HARDWARE=%"],
    ["CONFIDENTIAL_AIRGAP=maybe"], ["CONFIDENTIAL_HARDWARE="],
])
def test_invalid_confidential_install_fails_before_setup(args):
    result = install_opts(*args)
    assert result.returncode != 0


@pytest.mark.parametrize("value", ["maybe", "", "true false"])
def test_an_invalid_web_search_switch_stops_the_install(value):
    result = install_opts(f"WEB_SEARCH_ENABLED={value}")
    assert result.returncode != 0
    assert "WEB_SEARCH_ENABLED must be true or false" in result.stderr


def _oc_storageclass(bindir, items_json, extra_cases=""):
    executable(bindir / "oc", f'''
case "$*" in
  "get storageclass -o json") echo '{items_json}' ;;
{extra_cases}
  *) echo "unexpected oc call: $*" >&2; exit 4 ;;
esac
''')


def test_storage_check_passes_when_a_default_exists(tmp_path):
    bindir = tmp_path / "bin"; bindir.mkdir()
    _oc_storageclass(bindir, '{"items":[{"metadata":{"name":"ocs","annotations":'
                     '{"storageclass.kubernetes.io/is-default-class":"true"}}}]}')
    env = dict(os.environ, PATH=f"{bindir}:{os.environ['PATH']}")
    result = run_make("storage-class-check", env=env)
    assert result.returncode == 0, result.stderr
    assert "Default StorageClass: available" in result.stdout


def test_storage_check_adopts_an_existing_class_when_confirmed(tmp_path):
    bindir = tmp_path / "bin"; bindir.mkdir()
    patch_log = tmp_path / "patched"
    _oc_storageclass(
        bindir,
        '{"items":[{"metadata":{"name":"thin-csi","annotations":{}}}]}',
        extra_cases=f'  "patch storageclass thin-csi "*) echo "{patch_log}" >"{patch_log}"; echo patched ;;')
    # No TTY under subprocess; SAW_STORAGE_ASSUME_YES stands in for the "yes".
    env = dict(os.environ, PATH=f"{bindir}:{os.environ['PATH']}", SAW_STORAGE_ASSUME_YES="1")
    result = run_make("storage-class-check", env=env)
    assert result.returncode == 0, result.stderr
    assert patch_log.exists(), "oc patch was not called to set the default"
    assert "Marked StorageClass 'thin-csi'" in result.stdout


def test_storage_check_fails_clearly_when_no_class_and_non_interactive(tmp_path):
    bindir = tmp_path / "bin"; bindir.mkdir()
    _oc_storageclass(bindir, '{"items":[]}')
    env = dict(os.environ, PATH=f"{bindir}:{os.environ['PATH']}")
    result = run_make("storage-class-check", env=env)
    assert result.returncode != 0
    assert "default StorageClass" in result.stderr
    assert "docs/storage-setup.md" in result.stderr


def test_storage_check_hpp_class_uses_the_csi_provisioner(tmp_path):
    bindir = tmp_path / "bin"; bindir.mkdir()
    applied = tmp_path / "applied.yaml"
    _oc_storageclass(bindir, '{"items":[]}', extra_cases=(
        '  "get crd hostpathprovisioners.hostpathprovisioner.kubevirt.io") exit 0 ;;\n'
        f'  "apply -f -") cat >> "{applied}" ;;'))
    env = dict(os.environ, PATH=f"{bindir}:{os.environ['PATH']}", SAW_STORAGE_ASSUME_YES="1")
    result = run_make("storage-class-check", env=env)
    assert result.returncode == 0, result.stderr
    text = applied.read_text()
    # storagePools (not legacy pathConfig) deploys only the CSI driver, named with a dot.
    assert "provisioner: kubevirt.io.hostpath-provisioner" in text
    assert "- name: saw-hpp" in text and "storagePool: saw-hpp" in text


@pytest.mark.parametrize("target", [
    "check-prereqs", "generate-keys", "build-nemoclaw", "build-nemoclaw-cli",
    "build-gateway-podman", "build-governance-interceptor",
    "build-governance-interceptor-local", "copy-images", "keycloak", "delete-keycloak",
    "delete-all", "openshell-saw-create", "openshell-saw-configure-gateway",
    "openshell-saw-list", "openshell-saw-logs", "openshell-saw-status", "openshell-saw-vm-ssh",
    "openshell-saw-restart", "openshell-saw-ssh", "openshell-saw-tui", "openshell-saw-gui",
    "openshell-saw-delete", "governance-list-profiles", "governance-add-profile",
    "governance-remove-profile", "governance-create-profile", "pattern-uninstall",
    "nemoclaw-tui", "openclaw-tui", "nemoclaw-gui", "openclaw-gui", "test-installer",
    "test-tool-gate", "keycloak-issuer", "credential-proxy-image", "gateway-build",
    "gateway-build-docker", "build-gateway-docker", "clean-stale-operators",
])
def test_retired_target_was_removed(target):
    result = run_make("-n", target, env=dict(os.environ, LC_ALL="C"))
    assert result.returncode != 0
    assert "No rule to make target" in result.stderr


@pytest.mark.parametrize("failure,falls_back", [
    pytest.param("x509: certificate signed by unknown authority", True, id="tls"),
    pytest.param("read: connection reset by peer", True, id="network"),
    pytest.param("manifest unknown", False, id="missing-tag"),
])
def test_image_mirror_falls_back_to_in_cluster_jobs_on_tls_errors(tmp_path, failure, falls_back):
    # A machine that can't verify ghcr.io (intercepting proxy, directory-only
    # trust store) hands the copy to the cluster; a missing tag still fails.
    bindir = tmp_path / "bin"
    bindir.mkdir()
    log = tmp_path / "oc.log"
    executable(bindir / "uname", 'printf "Linux\\n"\n')
    executable(bindir / "oc", r'''echo "$*" >> "$OC_LOG"
case "$*" in
  "get routes -n openshift-image-registry -o json")
    echo '{"items":[{"metadata":{"name":"default-route"},"spec":{"host":"registry.example"}}]}' ;;
  "image mirror "*) echo "error: $FAILURE" >&2; exit 1 ;;
  "apply -n openshell-agents -f -") cat > "$JOB_SPEC" ;;
  "get job mirror-openshell-gateway "*succeeded*) echo 1 ;;
  *) : ;;
esac
''')
    job = tmp_path / "job.yaml"
    env = dict(os.environ, PATH=f"{bindir}:{os.environ['PATH']}", OC_LOG=str(log), FAILURE=failure,
               JOB_SPEC=str(job), OIDC_CA_BUNDLE="", REGISTRY_CA_BUNDLE="")
    env.pop("XDG_RUNTIME_DIR", None)
    result = subprocess.run(["bash", str(ROOT / "scripts/images-mirror.sh")], env=env,
                            capture_output=True, text=True, timeout=30)
    calls = log.read_text()
    assert failure in result.stderr, "the local error is shown first"
    if falls_back:
        assert result.returncode == 0, result.stderr
        assert "mirroring openshell-gateway with an in-cluster job instead" in result.stderr
        assert "ghcr.io/validatedpatterns-sandbox" in job.read_text()
        assert "Mirrored openshell-gateway:latest" in result.stdout
    else:
        assert result.returncode != 0
        assert "image mirror failed for ghcr.io/validatedpatterns-sandbox/openshell-gateway:latest" in result.stderr
        assert "mirror-images-rbac" not in calls and not job.exists()


def test_image_mirror_can_be_forced_in_cluster(tmp_path):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    log = tmp_path / "oc.log"
    executable(bindir / "uname", 'printf "Linux\\n"\n')
    executable(bindir / "oc", r'''echo "$*" >> "$OC_LOG"
case "$*" in
  "image mirror "*) exit 9 ;;
  "get job mirror-openshell-gateway "*succeeded*) echo 1 ;;
  *) cat >/dev/null 2>&1 || true ;;
esac
''')
    env = dict(os.environ, PATH=f"{bindir}:{os.environ['PATH']}", OC_LOG=str(log), SAW_MIRROR_IN_CLUSTER="1")
    result = subprocess.run(["bash", str(ROOT / "scripts/images-mirror.sh")], env=env,
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    assert "Using in-cluster image mirror jobs." in result.stdout
    assert "image mirror" not in log.read_text()
