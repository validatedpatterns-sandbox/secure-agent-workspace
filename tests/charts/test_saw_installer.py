import os
import subprocess
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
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
        (child / "Chart.yaml").write_text(f"name: {name}\n")
    return root


def run_install(tmp_path, mode, sha=SHA):
    root = extracted(tmp_path)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    calls = tmp_path / "calls"
    executable(bin_dir / "helm", 'printf "%s\\n" "$@" >> "$CALLS"\n')
    executable(bin_dir / "oc", '[[ "$1" == get ]] && printf "namespace/%s\\n" "$3"\n')
    values = tmp_path / "site.yaml"
    values.write_text("users: []\n")
    env = dict(os.environ, PATH=f"{bin_dir}:{os.environ['PATH']}", CALLS=str(calls),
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
