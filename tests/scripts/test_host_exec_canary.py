"""The e2e host-execution canary script, run with a real sh against a fake
`openclaw` CLI and a fake gateway process (Linux /proc)."""
import os
import shlex
import signal
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from scripts.ci import pattern_e2e  # noqa: E402

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="reads /proc")

SWITCH = "OPENCLAW_DISABLE_CRON_HOST_EXECUTION"


REFUSAL = ("invalid cron.add params: Automation jobs that execute on the Gateway host are "
           "disabled by OPENCLAW_DISABLE_CRON_HOST_EXECUTION")


def fake_cli(bin_dir, jobs, refuse_at, *, create_error=False, list_fails=False):
    """OpenClaw 2026.11.8's form: `automations create <name> --cron <expr>
    --command <shell>`. refuse_at: "create" (what the kill switch does, found
    live), "run", or None (host execution allowed)."""
    exe = bin_dir / "openclaw"
    exe.write_text(f"""#!/bin/sh
case "$1 $2" in
  "automations create")
    n=$3; shift 3
    while [ $# -gt 0 ]; do case "$1" in --command) c=$2; shift 2;; *) shift;; esac; done
    if [ "{create_error}" = True ]; then echo "error: unauthorized" >&2; exit 1; fi
    if [ "{refuse_at}" = create ]; then echo "{REFUSAL}" >&2; exit 1; fi
    printf '%s\\n%s\\n' "$n" "$c" > {jobs}; echo "created";;
  "automations list")
    if [ "{list_fails}" = True ]; then echo "error: unauthorized" >&2; exit 1; fi
    if [ -f {jobs} ]; then printf '{{"jobs":[{{"id":"job-1","name":"%s"}}]}}' "$(head -1 {jobs})"; else echo '{{"jobs":[]}}'; fi;;
  "automations run")
    if [ "{refuse_at}" = run ]; then echo "{REFUSAL}" >&2; exit 1; fi
    sh -c "$(tail -1 {jobs})"; echo ran;;
  "automations remove") rm -f {jobs};;
esac
""")
    exe.chmod(0o755)


def wait_for_gateway(proc, pid_file):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        assert proc.poll() is None, "fake gateway launcher exited before startup"
        try:
            pid = int(pid_file.read_text())
            command = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0", 1)[0]
            if os.getpgid(pid) == proc.pid and command == b"openclaw gateway run":
                return pid
        except (OSError, ValueError):
            pass  # The PID file or exec may not have completed yet.
        time.sleep(0.01)
    pytest.fail("fake gateway did not start before the deadline")


def run_canary(tmp_path, *, supervised=True, switch_on=True, refuse_at="create",
               create_error=False, list_fails=False, ready=None):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    home = tmp_path / "home"
    (home / ".openclaw" / "state").mkdir(parents=True)
    trusted = home / ".saw" / "trusted"
    trusted.mkdir(parents=True)
    fake_cli(bin_dir, tmp_path / "jobs", refuse_at,
             create_error=create_error, list_fails=list_fails)
    pid_file = tmp_path / "gateway.pid"
    gateway = "bash -c " + shlex.quote(
        f'printf "%s\\n" "$$" > {shlex.quote(str(pid_file))}; '
        'exec -a "openclaw gateway run" sleep 30')
    sup = trusted / "saw-gateway-supervise.sh"
    sup.write_text((f"export {SWITCH}=1\n" if switch_on else "") + gateway + "\n")
    launcher = ["sh", str(sup)] if supervised else ["sh", "-c", gateway + "; :"]
    proc = subprocess.Popen(launcher, start_new_session=True)
    try:
        pid = wait_for_gateway(proc, pid_file)
        if ready is not None:
            ready.wait(timeout=5)
        script = pattern_e2e.HOST_EXEC_CANARY_SCRIPT.replace("/sandbox", str(home)).replace("sleep 15", "sleep 0")
        # Real canaries run inside separate sandbox PID namespaces. Parallel
        # unit fixtures share /proc, so enumerate only this fixture's gateway;
        # its actual parent chain and every security verdict stay unchanged.
        enumeration = "for d in /proc/[0-9]*; do"
        assert script.count(enumeration) == 1
        script = script.replace(enumeration, f"for d in /proc/{pid}; do")
        done = subprocess.run(["sh", "-c", script], capture_output=True, text=True, timeout=30,
                              env={**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}"})
    finally:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        proc.wait(timeout=5)
    assert not (home / ".openclaw" / "state" / "saw-e2e-host-exec-canary").exists(), "canary cleaned up"
    assert not (tmp_path / "jobs").exists(), "the job is removed"
    return done


@pytest.mark.parametrize("refuse_at", ["create", "run"])
def test_a_refused_create_or_run_passes(tmp_path, refuse_at):
    done = run_canary(tmp_path, refuse_at=refuse_at)
    assert done.returncode == 0 and "verdict: host-exec-refused" in done.stdout
    assert "gateway launch: trusted" in done.stdout and "OPENCLAW_DISABLE_CRON_HOST_EXECUTION" in done.stdout
    assert ("run: no job was saved" in done.stdout) is (refuse_at == "create")
    assert "/environ" not in pattern_e2e.HOST_EXEC_CANARY_SCRIPT


def test_parallel_gateway_fixtures_are_isolated(tmp_path):
    ready = Barrier(2)
    homes = [tmp_path / name for name in ("first", "second")]
    for home in homes:
        home.mkdir()
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda home: run_canary(home, ready=ready), homes))
    for done in results:
        assert done.returncode == 0, done.stdout + done.stderr
        assert "verdict: host-exec-refused" in done.stdout


def test_a_command_that_runs_fails(tmp_path):
    done = run_canary(tmp_path, refuse_at=None)
    assert done.returncode == 6 and "verdict: host command RAN" in done.stdout


def test_a_gateway_the_supervisor_did_not_start_fails(tmp_path):
    done = run_canary(tmp_path, supervised=False)
    assert done.returncode == 7 and "gateway launch: untrusted" in done.stdout


def test_a_supervisor_without_the_switch_fails(tmp_path):
    done = run_canary(tmp_path, switch_on=False)
    assert done.returncode == 7 and "trusted-without-switch" in done.stdout


def test_an_authentication_error_on_create_fails(tmp_path):
    done = run_canary(tmp_path, refuse_at=None, create_error=True)
    assert done.returncode == 8 and "no kill-switch refusal seen" in done.stdout


def test_a_failed_automation_list_fails(tmp_path):
    done = run_canary(tmp_path, refuse_at="create", list_fails=True)
    assert done.returncode == 8 and "cannot list automations" in done.stdout
