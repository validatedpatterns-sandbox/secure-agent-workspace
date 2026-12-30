import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
pytestmark = pytest.mark.skipif(not shutil.which("helm"), reason="helm is required")
CHART = ROOT / "charts/saw-installer"
SCRIPT = CHART / "files/install.sh"
SHA = "0123456789abcdef0123456789abcdef01234567"
EXPECTED = {
    "openshell-keycloak": ("openshell-keycloak", "saw-keycloak"),
    "agent-sandbox": ("agent-sandbox", "agent-sandbox-system"),
    "saw-users": ("saw-users", "openshell-agents"),
    "openshell-rhdh": ("openshell-rhdh", "rhdh"),
    "saw-kata": ("saw-kata", "openshift-sandboxed-containers-operator"),
    "saw-telemetry": ("saw-telemetry", "openshell-agents"),
    "governance-policy": ("governance-policy", "openshell-agents"),
    "governance-interceptor": ("governance-interceptor", "openshell-agents"),
}


def executable(path, body):
    path.write_text("#!/usr/bin/env bash\nset -euo pipefail\n" + body)
    path.chmod(0o755)


def extracted(tmp_path):
    root = tmp_path / "saw-installer"
    (root / "files").mkdir(parents=True)
    (root / "charts").mkdir()
    (root / "Chart.yaml").write_text((CHART / "Chart.yaml").read_text())
    (root / "files/install.sh").write_text(SCRIPT.read_text())
    for name in EXPECTED:
        child = root / "charts" / name
        child.mkdir()
        (child / "Chart.yaml").write_text(f"name: {name}\nversion: 0.0.0\n")
        if name == "saw-users":
            (child / "templates").mkdir()
            (child / "templates" / "openshell-workspaces.yaml").write_text("# stub\n")
    return root


def use_real_chart(root, name):
    """Replace a stub child chart with the real one, including symlink targets."""
    # saw-users templates symlink into saw-bom (sandbox overrides).
    for chart in {name, "governance-interceptor", "saw-container-workspace",
                  "saw-bom"}:
        shutil.copytree(ROOT / "charts" / chart, root / "charts" / chart,
                        dirs_exist_ok=True, symlinks=True)
    return root


def run_install(tmp_path, mode, sha=SHA, site_values=None, real_saw_users=False):
    root = extracted(tmp_path)
    if real_saw_users:
        use_real_chart(root, "saw-users")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    calls = tmp_path / "calls"
    # Mode discovery renders the real chart; installs are recorded only.
    executable(bin_dir / "helm", '''if [[ "$1" == template ]]; then
  exec "${REAL_HELM:?}" "$@"
fi
printf "%s\\n" "$@" >> "$CALLS"
''')
    executable(bin_dir / "oc", '[[ "$1" == get ]] && printf "namespace/%s\\n" "$3"\n')
    values = tmp_path / "site.yaml"
    values.write_text(site_values if site_values is not None else "users: []\n")
    env = dict(os.environ, PATH=f"{bin_dir}:{os.environ['PATH']}", CALLS=str(calls),
               REAL_HELM=shutil.which("helm") or "",
               MODE=mode, SITE_VALUES=str(values),
               GLOBAL_REPO_URL="https://example.invalid/repo.git",
               GLOBAL_TARGET_REVISION=sha, INSTALLER_RUN_ID="run-123")
    result = subprocess.run(["bash", str(root / "files/install.sh")], env=env,
                            capture_output=True, text=True)
    return result, calls, root


def expected_commands(mode):
    commands = ["openshell-keycloak openshell-keycloak saw-keycloak"]
    if mode in {"container", "kata"}:
        commands.append("agent-sandbox agent-sandbox agent-sandbox-system")
    commands.extend([
        "saw-users saw-users openshell-agents",
        "openshell-rhdh openshell-rhdh rhdh",
    ])
    if mode == "kata":
        commands.append("saw-kata saw-kata openshift-sandboxed-containers-operator")
    commands.extend([
        "saw-telemetry saw-telemetry openshell-agents",
        "governance-policy governance-policy openshell-agents",
        "governance-interceptor governance-interceptor openshell-agents",
    ])
    return commands


def test_install_script_preserves_release_names_namespaces_and_mode_ownership(tmp_path):
    for mode in ("vm", "container", "kata"):
        result, calls, _ = run_install(tmp_path / mode, mode)
        assert result.returncode == 0, result.stderr
        args = calls.read_text().splitlines()
        found = []
        index = 0
        while index < len(args):
            if args[index] == "install":
                release, archive = args[index + 1:index + 3]
                namespace = args[args.index("--namespace", index + 3) + 1]
                found.append(f"{release} {Path(archive).name} {namespace}")
                index += 3
            else:
                index += 1
        assert found == expected_commands(mode)
        assert "--set-string" in args and "global.targetRevision=" + SHA in args
        saw_users = args.index("saw-users")
        mode_set = args.index("defaults.openshellSaw.deployment.mode=" + mode, saw_users)
        assert mode_set > saw_users
        assert "--wait" in args
        assert "--labels" in args
        assert "saw.redhat.com/owner-run-id=run-123" in args


def site_with_user_mode(mode):
    site = yaml.safe_load((ROOT / "overrides/saw-container.yaml").read_text())
    site["users"] = [{
        "name": "alice",
        "profiles": ["data-science"],
        "values": {"deployment": {"mode": mode}},
    }]
    return yaml.safe_dump(site)


@pytest.mark.parametrize("mode,user_mode,expected", [
    ("container", "kata", {"agent-sandbox", "saw-kata"}),
    ("vm", "container", {"agent-sandbox"}),
    ("vm", "kata", {"agent-sandbox", "saw-kata"}),
])
def test_install_script_installs_infrastructure_for_explicit_user_modes(
        tmp_path, mode, user_mode, expected):
    result, calls, _ = run_install(
        tmp_path, mode, site_values=site_with_user_mode(user_mode),
        real_saw_users=True)
    assert result.returncode == 0, result.stderr
    args = calls.read_text().splitlines()
    for chart in ("agent-sandbox", "saw-kata"):
        assert (chart in args) == (chart in expected)
    if "agent-sandbox" in expected:
        assert args.index("agent-sandbox") < args.index("saw-users")
    if "saw-kata" in expected:
        assert args.index("saw-kata") > args.index("openshell-rhdh")


def test_install_script_rejects_invalid_mode_before_helm(tmp_path):
    result, calls, _ = run_install(tmp_path, "invalid")
    assert result.returncode != 0
    assert "MODE must be vm, container, or kata" in result.stderr
    assert not calls.exists()


def test_chart_declares_exact_local_dependency_versions_and_mode_conditions():
    chart = yaml.safe_load((CHART / "Chart.yaml").read_text())
    dependencies = {item["name"]: item for item in chart["dependencies"]}
    assert set(dependencies) == set(EXPECTED)
    for name, item in dependencies.items():
        assert item["repository"] == f"file://../{name}"
    assert dependencies["agent-sandbox"]["condition"] == "modes.container.enabled"
    assert dependencies["saw-kata"]["condition"] == "modes.kata.enabled"
