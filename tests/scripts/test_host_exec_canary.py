"""Run the shared live canary against a fake CLI and real shell processes."""
import json
import os
import shlex
import signal
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from scripts.ci import pattern_e2e  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
CANARY = (ROOT / "scripts/ci/host_exec_canary.sh").read_text()
SWITCH = "OPENCLAW_DISABLE_CRON_HOST_EXECUTION"
REFUSAL = ("invalid cron.add params: Automation jobs that execute on the Gateway host are "
           "disabled by OPENCLAW_DISABLE_CRON_HOST_EXECUTION; contact the Gateway "
           "deployment administrator to enable them.")
LINUX = pytest.mark.skipif(sys.platform != "linux", reason="reads /proc")


@pytest.fixture
def runtime(tmp_path, monkeypatch):
    home = tmp_path / "home"
    (home / ".openclaw/state").mkdir(parents=True)
    (home / ".openclaw/openclaw.json").write_text(json.dumps(
        {"gateway": {"auth": {"mode": "token", "token": "unit-test-credential"}}}))
    jobs = tmp_path / "jobs"
    jobs.mkdir()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    cli = bin_dir / "openclaw"
    cli.write_text(f"#!{sys.executable}\n" + r'''
import json, os, subprocess, sys
from pathlib import Path
args = sys.argv[1:]
if not (os.environ.get("OPENCLAW_GATEWAY_TOKEN") or os.environ.get("OPENCLAW_GATEWAY_PASSWORD")):
    sys.exit(22)
with open(os.environ["TEST_CALLS"], "a") as stream:
    stream.write(json.dumps(args) + "\n")
if args[0] == "agent":
    print(args[args.index("--message") + 1].split()[-1])
    sys.exit(0)
jobs = Path(os.environ["TEST_JOBS"])
mode = os.environ.get("TEST_MODE", "refuse")
refusal = os.environ["TEST_REFUSAL"]
if args[:2] == ["automations", "create"]:
    if mode == "refuse":
        print("Gateway call failed: Error: " + refusal, file=sys.stderr)
        sys.exit(int(os.environ.get("TEST_CREATE_EXIT", "1")))
    if mode in ("auth", "timeout"):
        print({"auth": "error: unauthorized", "timeout": "Gateway request timed out"}[mode], file=sys.stderr)
        sys.exit(124 if mode == "timeout" else 1)
    name = args[2]
    command = args[args.index("--command") + 1]
    (jobs / name).write_text(json.dumps({"id": name + "-id", "name": name}))
    if mode == "execute":
        subprocess.run(command, shell=True, check=True)
    print("created")
elif args[:2] == ["automations", "list"]:
    listing = os.environ.get("TEST_LIST", "valid")
    if listing == "failed":
        print("listing failed: unauthorized", file=sys.stderr)
        sys.exit(23)
    if listing != "valid":
        print(listing)
    else:
        print(json.dumps({"jobs": [json.loads(p.read_text()) for p in jobs.iterdir()]}))
elif args[:2] == ["automations", "remove"]:
    if os.environ.get("TEST_REMOVE_FAIL"):
        print("remove failed", file=sys.stderr)
        sys.exit(19)
    for path in jobs.iterdir():
        job = json.loads(path.read_text())
        if args[2] in (job["id"], job["name"]):
            path.unlink()
            break
    else:
        print("job not found", file=sys.stderr)
        sys.exit(1)
else:
    sys.exit(97)
''')
    cli.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ['PATH']}")
    monkeypatch.setenv("TEST_JOBS", str(jobs))
    monkeypatch.setenv("TEST_CALLS", str(tmp_path / "calls"))
    monkeypatch.setenv("TEST_REFUSAL", REFUSAL)
    return home


def run_canary(home, script=CANARY, extra=()):
    return subprocess.run(
        ["sh", "-c", script + '\nsaw_host_exec_canary "$@"', "test",
         str(home / ".openclaw/openclaw.json"), str(home), *extra],
        capture_output=True, text=True, timeout=15)


@pytest.mark.parametrize("mode", ["token", "password", "trusted-proxy"])
def test_create_refusal_passes(runtime, mode):
    key = "token" if mode == "token" else "password"
    (runtime / ".openclaw/openclaw.json").write_text(json.dumps(
        {"gateway": {"auth": {"mode": mode, key: "unit-test-credential"}}}))
    done = run_canary(runtime)
    assert done.returncode == 0, done.stdout + done.stderr
    assert done.stdout.splitlines()[-1] == "verdict: host-exec-refused"
    assert not list((runtime / ".openclaw/state").iterdir())
    assert "unit-test-credential" not in done.stdout + done.stderr


@pytest.mark.parametrize("mode", ["auth", "timeout", "accept", "execute"])
def test_other_results_fail(runtime, monkeypatch, mode):
    monkeypatch.setenv("TEST_MODE", mode)
    done = run_canary(runtime)
    assert done.returncode != 0
    assert "verdict: host-exec-refused" not in done.stdout
    assert not list((runtime.parent / "jobs").iterdir())
    assert not list((runtime / ".openclaw/state").iterdir())
    if mode == "execute":
        assert "host command RAN" in done.stderr


@pytest.mark.parametrize("listing", ["failed", "null", "{}", "bad json", '{"jobs":[{}]}'])
def test_failed_or_invalid_listing_fails(runtime, monkeypatch, listing):
    monkeypatch.setenv("TEST_LIST", listing)
    done = run_canary(runtime)
    assert done.returncode != 0
    assert "verdict: host-exec-refused" not in done.stdout
    assert "automation" in done.stderr


def test_failed_listing_still_removes_an_accepted_job(runtime, monkeypatch):
    monkeypatch.setenv("TEST_MODE", "accept")
    monkeypatch.setenv("TEST_LIST", "failed")
    done = run_canary(runtime)
    assert done.returncode != 0
    assert not list((runtime.parent / "jobs").iterdir())


def test_failed_job_cleanup_is_reported(runtime, monkeypatch):
    monkeypatch.setenv("TEST_MODE", "accept")
    monkeypatch.setenv("TEST_REMOVE_FAIL", "1")
    done = run_canary(runtime)
    assert done.returncode != 0
    assert "cleanup: cannot remove test job" in done.stderr
    assert "verdict: host-exec-refused" not in done.stdout


def test_failed_file_cleanup_cannot_print_pass(runtime):
    script = CANARY.replace('if rm -rf "$work"; then :', 'if false; then :')
    done = run_canary(runtime, script)
    assert done.returncode != 0
    assert "cleanup: cannot remove test directory" in done.stderr
    assert "verdict: host-exec-refused" not in done.stdout


def test_parallel_runs_use_unique_names_and_leave_other_jobs(runtime):
    other = runtime.parent / "jobs/owner-job"
    other.write_text(json.dumps({"id": "owner-job", "name": "owner-job"}))
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(run_canary, [runtime, runtime]))
    assert all(r.returncode == 0 for r in results)
    calls = [json.loads(line) for line in (runtime.parent / "calls").read_text().splitlines()]
    names = [args[2] for args in calls if args[:2] == ["automations", "create"]]
    assert len(set(names)) == 2
    assert other.exists()
    assert not list((runtime / ".openclaw/state").iterdir())


def test_invalid_auth_config_does_not_disclose_contents(runtime):
    (runtime / ".openclaw/openclaw.json").write_text('{"token":"unit-test-credential", invalid}')
    done = run_canary(runtime)
    assert done.returncode != 0
    assert "unit-test-credential" not in done.stdout + done.stderr


@pytest.mark.parametrize("refusal", [
    REFUSAL.split(";", 1)[0],
    REFUSAL,
    "changed prefix: cron.add: disabled by OPENCLAW_DISABLE_CRON_HOST_EXECUTION; changed suffix",
])
@pytest.mark.parametrize("exit_code", [1, 2, 17, 124])
def test_stable_marker_with_nonzero_exit_passes(runtime, monkeypatch, refusal, exit_code):
    monkeypatch.setenv("TEST_REFUSAL", refusal)
    monkeypatch.setenv("TEST_CREATE_EXIT", str(exit_code))
    done = run_canary(runtime)
    assert done.returncode == 0, done.stdout + done.stderr


@pytest.mark.parametrize("refusal", [
    REFUSAL.replace("cron.add", "cron.run"),
    "disabled by OPENCLAW_DISABLE_CRON_HOST_EXECUTION",
    "request: cron.add\n" + REFUSAL.replace("cron.add", "cron.run"),
    "request: cron.add\ndisabled by OPENCLAW_DISABLE_CRON_HOST_EXECUTION",
    "cron.addition disabled by OPENCLAW_DISABLE_CRON_HOST_EXECUTION",
    "invalid cron.add params: a different failure",
])
@pytest.mark.parametrize("exit_code", [1, 2, 17, 124])
def test_missing_or_wrong_method_refusal_fails(runtime, monkeypatch, refusal, exit_code):
    monkeypatch.setenv("TEST_REFUSAL", refusal)
    monkeypatch.setenv("TEST_CREATE_EXIT", str(exit_code))
    done = run_canary(runtime)
    assert done.returncode != 0
    assert "verdict: no cron.add kill-switch refusal" in done.stderr
    assert "verdict: host-exec-refused" not in done.stdout
    assert not list((runtime / ".openclaw/state").iterdir())


def test_zero_exit_with_refusal_fails(runtime, monkeypatch):
    monkeypatch.setenv("TEST_CREATE_EXIT", "0")
    done = run_canary(runtime)
    assert done.returncode != 0
    assert "verdict: host-exec-refused" not in done.stdout


def test_removed_four_argument_interface_fails(runtime):
    done = run_canary(runtime, extra=("unused-job", "unused-canary"))
    assert done.returncode == 2
    assert "usage: saw_host_exec_canary CONFIG HOME" in done.stderr
    assert not (runtime.parent / "calls").exists()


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
            pass
        time.sleep(0.01)
    pytest.fail("fake gateway did not start before the deadline")


@LINUX
@pytest.mark.parametrize("supervised,switch_on,scan,expected", [
    (True, True, "complete", 0), (False, True, "complete", 7),
    (True, False, "complete", 7), (True, True, "absent", 7),
    (True, True, "incomplete", 7),
])
def test_vm_gateway_inspection(runtime, supervised, switch_on, scan, expected):
    trusted = runtime / ".saw/trusted"
    trusted.mkdir(parents=True)
    pid_file = runtime / "gateway.pid"
    gateway = "bash -c " + shlex.quote(
        f'printf "%s\\n" "$$" > {shlex.quote(str(pid_file))}; '
        'exec -a "openclaw gateway run" sleep 30')
    supervisor = trusted / "saw-gateway-supervise.sh"
    supervisor.write_text((f"export {SWITCH}=1\n" if switch_on else "") + gateway + "\n")
    launcher = ["sh", str(supervisor)] if supervised else ["sh", "-c", gateway + "; :"]
    proc = subprocess.Popen(launcher, start_new_session=True)
    try:
        pid = wait_for_gateway(proc, pid_file)
        script = pattern_e2e.HOST_EXEC_CANARY_SCRIPT.replace("/sandbox", str(runtime))
        # Unit fixtures share /proc; inspect only this fixture's real process.
        selected = pid if scan != "absent" else 999999999
        script = script.replace("for d in /proc/[0-9]*; do", f"for d in /proc/{selected}; do")
        if scan == "incomplete":
            script = script.replace("/proc/$q/status", "/proc/$q/missing-status")
        done = subprocess.run(["sh", "-c", script], capture_output=True, text=True, timeout=15)
    finally:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        proc.wait(timeout=5)
    assert done.returncode == expected, done.stdout + done.stderr
    assert ("verdict: host-exec-refused" in done.stdout) is (expected == 0)
    assert "/environ" not in script


@LINUX
@pytest.mark.parametrize("race,expected", [
    ("status", 0), ("cmdline", 0), ("twice", 7),
    ("exited-with-other", 0), ("exited-alone", 7),
    ("live-read-error", 7), ("invalid-parent", 7),
    ("other-untrusted", 7),
])
def test_gateway_ancestry_races(runtime, monkeypatch, race, expected):
    proc = runtime.parent / "proc"
    proc.mkdir()

    def process(pid, parent, command):
        directory = proc / str(pid)
        directory.mkdir()
        (directory / "status").write_text(f"PPid:\t{parent}\n")
        (directory / "cmdline").write_bytes(command.encode() + b"\0")

    trusted = runtime / ".saw/trusted"
    trusted.mkdir(parents=True)
    supervisor = trusted / "saw-gateway-supervise.sh"
    supervisor.write_text(f"export {SWITCH}=1\n")
    process(100, 200, "openclaw gateway run")
    process(200, 300, "intermediate parent")
    process(300, 1, f"sh {supervisor}")
    if race == "exited-with-other":
        process(400, 300, "openclaw gateway run")
    if race == "other-untrusted":
        process(400, 1, "openclaw gateway run")
    if race == "invalid-parent":
        (proc / "100/status").write_text("PPid:\tinvalid\n")

    # Inject exits at the exact read boundary; timing-based races are unreliable.
    sed = runtime.parent / "bin/sed"
    sed.write_text(f"#!{sys.executable}\n" + r'''
import os, shutil, sys
from pathlib import Path
path = Path(sys.argv[-1])
root = path.parent.parent
mode = os.environ["TEST_ANCESTRY_RACE"]
if path.parent.name == "200" and mode in ("status", "live-read-error"):
    if mode == "status":
        shutil.rmtree(path.parent)
        (root / "100/status").write_text("PPid:\t300\n")
    print("fixture: parent status read failed", file=sys.stderr)
    sys.exit(13)
parent = path.read_text().split(":", 1)[1].strip()
if path.parent.name == "100" and mode in (
        "cmdline", "twice", "exited-with-other", "exited-alone"):
    if parent == "200" or mode == "twice":
        shutil.rmtree(root / parent)
        if mode.startswith("exited-"):
            shutil.rmtree(path.parent)
        else:
            path.write_text("PPid:\t300\n")
print(parent)
''')
    sed.chmod(0o755)
    monkeypatch.setenv("TEST_ANCESTRY_RACE", race)
    script = pattern_e2e.HOST_EXEC_CANARY_SCRIPT.replace("/sandbox", str(runtime))
    script = script.replace("/proc/", str(proc) + "/")
    done = subprocess.run(["sh", "-c", script], capture_output=True, text=True, timeout=15)
    assert done.returncode == expected, done.stdout + done.stderr
    assert ("gateway scan: complete" in done.stdout) is (expected == 0)
    assert ("verdict: host-exec-refused" in done.stdout) is (expected == 0)
