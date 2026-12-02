"""The e2e host-execution canary script, run with a real sh against a fake
`openclaw` CLI and a fake gateway process (Linux /proc)."""
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from scripts.ci import pattern_e2e

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="reads /proc")

SWITCH = "OPENCLAW_DISABLE_CRON_HOST_EXECUTION"


def fake_cli(bin_dir, jobs, runs_command):
    """`automations create` saves a job; `run` executes its command when
    runs_command (host execution allowed) and refuses it otherwise."""
    exe = bin_dir / "openclaw"
    exe.write_text(f"""#!/bin/sh
case "$1 $2" in
  "automations create")
    shift 3
    while [ $# -gt 0 ]; do case "$1" in --name) n=$2; shift 2;; --command) c=$2; shift 2;; *) shift;; esac; done
    printf '%s\\n%s\\n' "$n" "$c" > {jobs}; echo "created";;
  "automations list")
    if [ -f {jobs} ]; then printf '{{"jobs":[{{"id":"job-1","name":"%s"}}]}}' "$(head -1 {jobs})"; else echo '{{"jobs":[]}}'; fi;;
  "automations run")
    if [ {1 if runs_command else 0} = 1 ]; then sh -c "$(tail -1 {jobs})"; echo ran;
    else echo "host execution is disabled for this gateway" >&2; exit 1; fi;;
  "automations remove") rm -f {jobs};;
esac
""")
    exe.chmod(0o755)


def run_canary(tmp_path, *, supervised=True, switch_on=True, runs_command=False):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    home = tmp_path / "home"
    (home / ".openclaw" / "state").mkdir(parents=True)
    trusted = home / ".saw" / "trusted"
    trusted.mkdir(parents=True)
    fake_cli(bin_dir, tmp_path / "jobs", runs_command)
    gateway = 'bash -c \'exec -a "openclaw gateway run" sleep 30\''
    sup = trusted / "saw-gateway-supervise.sh"
    sup.write_text((f"export {SWITCH}=1\n" if switch_on else "") + gateway + "\n")
    launcher = ["sh", str(sup)] if supervised else ["sh", "-c", gateway + "; :"]
    proc = subprocess.Popen(launcher, start_new_session=True)
    try:
        time.sleep(0.4)
        script = pattern_e2e.HOST_EXEC_CANARY_SCRIPT.replace("/sandbox", str(home)).replace("sleep 15", "sleep 0")
        done = subprocess.run(["sh", "-c", script], capture_output=True, text=True, timeout=30,
                              env={**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}"})
    finally:
        os.killpg(proc.pid, 9)
    assert not (home / ".openclaw" / "state" / "saw-e2e-host-exec-canary").exists(), "canary cleaned up"
    assert not (tmp_path / "jobs").exists(), "the job is removed"
    return done


def test_a_refused_run_passes(tmp_path):
    done = run_canary(tmp_path)
    assert done.returncode == 0 and "verdict: host-exec-refused" in done.stdout
    assert "gateway launch: trusted" in done.stdout and "disabled" in done.stdout
    assert "/environ" not in pattern_e2e.HOST_EXEC_CANARY_SCRIPT


def test_a_command_that_runs_fails(tmp_path):
    done = run_canary(tmp_path, runs_command=True)
    assert done.returncode == 6 and "verdict: host command RAN" in done.stdout


def test_a_gateway_the_supervisor_did_not_start_fails(tmp_path):
    done = run_canary(tmp_path, supervised=False)
    assert done.returncode == 7 and "gateway launch: untrusted" in done.stdout


def test_a_supervisor_without_the_switch_fails(tmp_path):
    done = run_canary(tmp_path, switch_on=False)
    assert done.returncode == 7 and "trusted-without-switch" in done.stdout
