"""VP smoke bootstrap isolation and the shared live-test success condition."""

import importlib.util
import io
import json
import os
from pathlib import Path
import sys
import subprocess
import tarfile

import pytest


ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location("vp_workspace_smoke", ROOT / "tests/ci/workspace_smoke.py")
smoke = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(smoke)


def tar_payload(entries):
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode="w:gz") as archive:
        for name, kind in entries:
            member = tarfile.TarInfo(name)
            member.type = kind
            member.size = 3 if kind == tarfile.REGTYPE else 0
            member.linkname = "/etc/passwd" if kind == tarfile.SYMTYPE else ""
            archive.addfile(member, io.BytesIO(b"ELF") if member.size else None)
    return output.getvalue()


def test_virtctl_archive_is_read_without_extracting_paths(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    payload = tar_payload([("../../virtctl", tarfile.REGTYPE)])
    assert smoke.archive_binary(payload, "virtctl") == b"ELF"
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("entries", [
    [("virtctl", tarfile.SYMTYPE)],
    [("a/virtctl", tarfile.REGTYPE), ("b/virtctl", tarfile.REGTYPE)],
    [("other", tarfile.REGTYPE)],
])
def test_virtctl_download_requires_one_regular_binary(entries):
    with pytest.raises(RuntimeError, match="one virtctl binary"):
        smoke.archive_binary(tar_payload(entries), "virtctl")


def test_subprocess_failure_redacts_credentials(tmp_path):
    runner = smoke.WorkspaceSmoke(tmp_path, "/unused-kubeconfig")
    runner.sensitive = ["synthetic-password", "synthetic-access-token"]
    with pytest.raises(RuntimeError) as failure:
        runner.run([sys.executable, "-c",
                    "import sys; print('synthetic-password synthetic-access-token'); sys.exit(1)"])
    assert "synthetic-password" not in str(failure.value)
    assert "synthetic-access-token" not in str(failure.value)
    assert "<redacted>" in str(failure.value)


def guest_snapshot(phase, step="apply"):
    status = {"install": {"phase": "Done"}, "apply": {"phase": "Done"}}
    status[step]["phase"] = phase
    return subprocess.CompletedProcess([], 0, json.dumps(status), "")


@pytest.mark.parametrize("step", ["install", "apply"])
def test_guest_waits_through_scheduled_retry_and_recovery(tmp_path, monkeypatch, step):
    runner = smoke.WorkspaceSmoke(tmp_path, "/unused-kubeconfig")
    replies = iter([
        guest_snapshot("Failed", step),
        subprocess.CompletedProcess([], 0,
                                    "ActiveState=activating\nSubState=auto-restart\nResult=exit-code\n", ""),
        guest_snapshot("Running", step),
        guest_snapshot("Done", step),
    ])
    commands = []

    def ssh(user, command):
        commands.append(command)
        return next(replies)

    runner.ssh = ssh
    sleeps = []
    monkeypatch.setattr(smoke.time, "sleep", sleeps.append)
    runner.wait("ciowner guest install/apply", lambda: runner.guest_ready("ciowner"))
    assert sleeps == [10, 10]
    assert commands[1].startswith(f"sudo systemctl show saw-{step}.service ")


def test_guest_fails_when_service_exhausts_its_retries(tmp_path):
    runner = smoke.WorkspaceSmoke(tmp_path, "/unused-kubeconfig")
    replies = iter([
        guest_snapshot("Failed"),
        subprocess.CompletedProcess([], 0,
                                    "ActiveState=failed\nSubState=failed\nResult=start-limit-hit\n", ""),
    ])
    runner.ssh = lambda user, command: next(replies)
    with pytest.raises(RuntimeError, match="ciowner apply failed.*stopped retrying.*start-limit-hit"):
        runner.guest_ready("ciowner")


def test_guest_retry_does_not_bypass_readiness_deadline(tmp_path, monkeypatch):
    runner = smoke.WorkspaceSmoke(tmp_path, "/unused-kubeconfig")
    runner.timeout = 1
    replies = [guest_snapshot("Failed"), subprocess.CompletedProcess(
        [], 0, "ActiveState=activating\nSubState=auto-restart\nResult=exit-code\n", "")]
    runner.ssh = lambda user, command: replies["systemctl" in command]
    ticks = iter([0, 0, 2])
    monkeypatch.setattr(smoke.time, "monotonic", lambda: next(ticks))
    monkeypatch.setattr(smoke.time, "sleep", lambda seconds: None)
    with pytest.raises(RuntimeError, match="timed out waiting for ciowner guest install/apply"):
        runner.wait("ciowner guest install/apply", lambda: runner.guest_ready("ciowner"))


def test_guest_rereads_stale_failed_status_after_service_recovers(tmp_path):
    runner = smoke.WorkspaceSmoke(tmp_path, "/unused-kubeconfig")
    replies = iter([
        guest_snapshot("Failed"),
        subprocess.CompletedProcess([], 0, "ActiveState=active\nSubState=exited\nResult=success\n", ""),
        guest_snapshot("Done"),
    ])
    runner.ssh = lambda user, command: next(replies)
    assert runner.guest_ready("ciowner") is False
    assert runner.guest_ready("ciowner") is True


@pytest.mark.parametrize("exit_code,expected", [(0, 0), (9, 1)])
def test_workspace_marker_on_failed_turn_is_not_success(tmp_path, exit_code, expected):
    oc = tmp_path / "oc"
    namespace = {"metadata": {"name": "saw-alice", "labels": {
        "openshell.pattern/saw": "true",
        "openshell.pattern/owner": "alice",
        "argocd.argoproj.io/managed-by": "vp-gitops",
    }}}
    apps = {"items": [{"metadata": {"name": name},
                       "spec": {"destination": {"namespace": "saw-alice"}},
                       "status": {"sync": {"status": "Synced"},
                                  "health": {"status": "Healthy"}}}
                      for name in ("saw-alice", "saw-alice-bom", "saw-alice-secrets")]}
    oc.write_text("#!/usr/bin/env python3\nimport sys\na=sys.argv[1:]\n"
                  f"if 'applications.argoproj.io' in a: print({json.dumps(apps)!r})\n"
                  f"elif 'namespace' in a: print({json.dumps(namespace)!r})\n"
                  "elif 'vmi' in a: print('Running')\n")
    oc.chmod(0o755)
    cli = tmp_path / "openshell"
    cli.write_text("#!/usr/bin/env python3\nimport sys\n"
                   "if '--workspace' in sys.argv and sys.argv[sys.argv.index('--workspace')+1] != 'default': sys.exit(8)\n"
                   "if 'exec' in sys.argv:\n"
                   " if 'saw_host_exec_canary' in sys.argv[sys.argv.index('-c')+1]:\n"
                   "  print('verdict: host-exec-refused'); sys.exit(0)\n"
                   f" print(sys.argv[-2]); sys.exit({exit_code})\n"
                   "print('notebook')\n")
    cli.chmod(0o755)
    directory = tmp_path / "runner"
    directory.mkdir()
    runner = smoke.WorkspaceSmoke(directory, "/unused-kubeconfig")
    runner.env.update(PATH=str(tmp_path) + os.pathsep + os.environ["PATH"],
                      WORKSPACE="/long/VP/checkout/path/that/is/not/an/openshell/workspace")
    runner.login = lambda user: None
    if expected:
        with pytest.raises(RuntimeError, match="reply did not finish with the expected nonce"):
            runner.check_workspace("alice")
    else:
        runner.check_workspace("alice")


def test_wait_retries_objects_that_do_not_exist_yet(tmp_path, monkeypatch):
    runner = smoke.WorkspaceSmoke(tmp_path, "/unused-kubeconfig")
    replies = iter([RuntimeError("oc failed (1): NotFound"), ValueError("partial JSON"), True])

    def probe():
        reply = next(replies)
        if isinstance(reply, Exception):
            raise reply
        return reply

    sleeps = []
    monkeypatch.setattr(smoke.time, "sleep", sleeps.append)
    runner.wait("CI VMs", probe)
    assert sleeps == [10, 10]


def test_a_guest_that_stopped_retrying_fails_the_wait_at_once(tmp_path, monkeypatch):
    runner = smoke.WorkspaceSmoke(tmp_path, "/unused-kubeconfig")
    replies = iter([guest_snapshot("Failed"), subprocess.CompletedProcess(
        [], 0, "ActiveState=failed\nSubState=failed\nResult=start-limit-hit\n", "")])
    runner.ssh = lambda user, command: next(replies)
    monkeypatch.setattr(smoke.time, "sleep", lambda seconds: pytest.fail("must not wait"))
    with pytest.raises(smoke.SetupFailed, match="stopped retrying"):
        runner.wait("ciowner guest install/apply", lambda: runner.guest_ready("ciowner"))


@pytest.mark.parametrize(("value_files", "configured"), [
    (["$patternref/overrides/saw-container.yaml", "$patternref/overrides/saw-users-ci.yaml"], True),
    (["$patternref/overrides/saw-container.yaml"], False),
])
def test_ci_users_require_the_ci_values_file(tmp_path, monkeypatch, value_files, configured):
    runner = smoke.WorkspaceSmoke(tmp_path, "/unused-kubeconfig")
    app = {"spec": {"sources": [{"helm": {"valueFiles": value_files}}]}}
    calls = []
    runner.get = lambda *args: calls.append(args) or app
    monkeypatch.setattr(smoke.time, "sleep", lambda seconds: pytest.fail("must not wait"))
    if configured:
        runner.wait("the saw-users Application", runner.ci_users_configured)
    else:
        with pytest.raises(smoke.SetupFailed, match="values-ci.yaml"):
            runner.wait("the saw-users Application", runner.ci_users_configured)
    assert calls == [("applications.argoproj.io", "saw-users", "vp-gitops")]
