"""Host-executed automations are off for OpenClaw gateways unless a profile
opts in.

OpenClaw runs command and script payloads, condition triggers, on-exit
schedules and gateway-hosted streams as the gateway process itself, outside
the tool gate. OPENCLAW_DISABLE_CRON_HOST_EXECUTION=1 in the gateway's launch
environment refuses them (saved and manual runs included); OpenClaw reads it
only at launch. So the supervisor that launches the gateway sets it, and the
supervisor lives on the read-only gate mount where the agent cannot edit it
(found in testing: the agent rewrote a copy in its writable state dir).
"""
import os
import subprocess
import time
from types import SimpleNamespace

import pytest

from conftest import profile_files
from test_apply_profiles import applier_with_shipped_profiles, creds, profiles  # noqa: F401

KILL_SWITCH = "OPENCLAW_DISABLE_CRON_HOST_EXECUTION=1"


def notebook(profiles):
    # Not profiles[0].workspaces[0]: the shipped fixture's first workspace is
    # cuda-dev, which has no notebook sandbox.
    return next(s for profile in profiles for ws in profile.workspaces
                for s in ws.sandboxes if s.name == "notebook")


def with_opt_in(ab, value, strict=False):
    files = profile_files("custom-inference")
    key = next(k for k in files if k.endswith("__sandbox.yaml"))
    files[key] = files[key].replace("      type: openclaw\n",
                                    f"      type: openclaw\n      allowHostExecutedAutomations: {value}\n", 1)
    return ab.parse_profiles(files, strict=strict)


def test_the_supervisor_sets_the_kill_switch_before_it_starts_the_gateway(ab):
    lines = ab.gateway_supervisor_script().splitlines()
    run = next(i for i, line in enumerate(lines) if "openclaw gateway run" in line)
    assert lines.index(f"export {KILL_SWITCH}") < run


def test_opting_in_leaves_the_kill_switch_out(ab):
    assert KILL_SWITCH not in ab.gateway_supervisor_script(host_automations=True)


def test_profiles_default_off_and_can_opt_in(ab):
    assert notebook(ab.parse_profiles(profile_files("custom-inference"))).host_automations is False
    assert notebook(with_opt_in(ab, "true")).host_automations is True


@pytest.mark.parametrize("value", ['"yes"', '"false"', "1"])
def test_the_opt_in_must_be_a_boolean(ab, value):
    with pytest.raises(ab.InstallerError, match="allowHostExecutedAutomations must be boolean"):
        with_opt_in(ab, value, strict=True)
    # Unvalidated, only a real `true` opts in (a quoted "false" is truthy).
    assert notebook(with_opt_in(ab, value)).host_automations is False


def test_only_agent_sandboxes_can_opt_in(ab):
    files = profile_files("custom-inference")
    key = next(k for k in files if k.endswith("__sandbox.yaml"))
    files[key] = files[key].replace("      type: openclaw\n",
                                    "      type: generic\n      allowHostExecutedAutomations: true\n", 1)
    with pytest.raises(ab.InstallerError, match="only for openclaw and nemoclaw"):
        ab.parse_profiles(files, strict=True)


def test_the_supervisor_is_in_the_read_only_gate_bundle(ab):
    here = ab.Path(ab.__file__).resolve().parent
    identity = {"owner": "alice"}
    off, _, off_digest, _ = ab._saw_core.tool_gate_bundle(
        here, identity, supervisor=ab.gateway_supervisor_script(False))
    on, _, on_digest, _ = ab._saw_core.tool_gate_bundle(
        here, identity, supervisor=ab.gateway_supervisor_script(True))
    data, executable = off[ab.GATEWAY_SUPERVISOR]
    assert f"export {KILL_SWITCH}".encode() in data and not executable
    assert KILL_SWITCH.encode() not in on[ab.GATEWAY_SUPERVISOR][0]
    # Part of the bundle digest: opting in or out refills the gate volume,
    # which restarts the gateway with the new launch environment.
    assert off_digest != on_digest


def test_the_gateway_runs_only_the_read_only_supervisor(ab):
    script = ab.openclaw_gateway_script({"sandboxUiProxy": {}}, "default", "notebook",
                                        "OPENCLAW_HOME=/sandbox")
    lines = script.splitlines()
    assert f"SUP={ab.GATE_MOUNT}/{ab.GATEWAY_SUPERVISOR}" in lines
    assert "SAWSUP" not in script and 'cat > "$SUP"' not in script
    # The old writable copy is removed, and a missing gate mount stops the
    # launch instead of falling back to anything the agent could write.
    assert 'rm -f "$SAW_STATE/saw-gateway-supervise.sh"' in lines
    missing = next(i for i, line in enumerate(lines) if line.startswith('[ -r "$SUP" ] ||'))
    assert "exit 1" in lines[missing]
    assert missing < next(i for i, line in enumerate(lines) if "kill" in line and "sup_pids" in line)


def test_opting_in_or_out_restarts_the_gateway(ab):
    def fingerprint(host_automations):
        script = ab.openclaw_gateway_script({"sandboxUiProxy": {}}, "default", "notebook",
                                            "OPENCLAW_HOME=/sandbox", host_automations=host_automations)
        return next(line for line in script.splitlines() if "saw-gateway.sha256" in line and "echo" in line)
    assert fingerprint(False) != fingerprint(True)


def verify(ab, output, host_automations=False, ok=True):
    applier = SimpleNamespace(cli=lambda *a, **k: SimpleNamespace(ok=ok, out=output, err=""))
    sb = SimpleNamespace(host_automations=host_automations, name="notebook")
    return ab.ProfileApplier.verify_gateway_launch(applier, None, sb, ("sandbox", "exec"))


def test_verify_fails_a_gateway_the_read_only_supervisor_did_not_start(ab):
    done = "scan-complete\n"
    assert verify(ab, "gateway trusted\nsupervisor trusted\n" + done) == []
    assert any(KILL_SWITCH in f and "did not start" in f
               for f in verify(ab, "gateway untrusted\nsupervisor trusted\n" + done))
    assert any("outside the read-only gate mount" in f
               for f in verify(ab, "gateway trusted\nsupervisor untrusted\n" + done))
    # A completed scan with no process verdict means no gateway is running.
    assert verify(ab, done) == []
    assert verify(ab, "") and verify(ab, "garbage\n")
    assert verify(ab, done, ok=False)


def test_revoking_opt_in_restarts_a_providerless_gateway(
        ab, fake_env, config, profiles, creds, monkeypatch):
    """Revoking the opt-in refills the gate volume with a supervisor that
    sets the kill switch. The running gateway keeps its old launch
    environment until it is restarted, so the apply that has no usable
    provider (no start_openclaw) must still restart it."""
    sb = notebook(profiles)
    sb.host_automations = True
    applier_with_shipped_profiles(ab, config, creds).apply(profiles)

    gate = fake_env.state / "volumes" / ab.sandbox_volume_name(
        ab.GATE_VOLUME_PREFIX, "default", sb.name)
    supervisor = gate / ab.GATEWAY_SUPERVISOR
    assert KILL_SWITCH not in supervisor.read_text()

    sb.host_automations = False
    retry = applier_with_shipped_profiles(ab, config, creds)
    # Emptying sb.providers is not enough: find_provider still resolves the
    # sandbox's inference.providerRef.
    monkeypatch.setattr(retry, "find_provider", lambda *args: None)
    before = len(fake_env.openshell_calls())
    retry.apply(profiles)

    calls = fake_env.openshell_calls()[before:]
    assert any(c[:2] == ["sandbox", "exec"] and "SUP=/sandbox/.saw/trusted/" in c[-1]
               for c in calls)
    assert f"export {KILL_SWITCH}" in supervisor.read_text()


def start_gateway(tmp_path, ab, *, supervised):
    """A process named like the gateway, either started by a supervisor
    script at the (test's) trusted path or on its own."""
    trusted = tmp_path / "trusted"
    trusted.mkdir(exist_ok=True)
    gateway = 'bash -c \'exec -a "openclaw gateway run" sleep 30\''
    if not supervised:
        proc = subprocess.Popen(["sh", "-c", f"{gateway}; :"], start_new_session=True)
    else:
        sup = trusted / ab.GATEWAY_SUPERVISOR
        sup.write_text(f"{gateway}\n")
        proc = subprocess.Popen(["sh", str(sup)], start_new_session=True)
    time.sleep(0.4)
    script = ab.gateway_launch_check_script().replace(ab.GATE_MOUNT, str(trusted))
    return proc, script


@pytest.mark.skipif(not os.path.isdir("/proc/self"), reason="needs /proc")
@pytest.mark.parametrize("supervised,expected", [(True, "gateway trusted"), (False, "gateway untrusted")])
def test_the_check_follows_the_gateway_to_its_supervisor(ab, tmp_path, supervised, expected):
    """Against real processes: only status and cmdline are read (an exec
    session cannot read another process's environ under OpenShell)."""
    proc, script = start_gateway(tmp_path, ab, supervised=supervised)
    try:
        out = subprocess.run(["sh", "-c", script], capture_output=True, text=True).stdout.splitlines()
        assert expected in out
        assert ("supervisor trusted" in out) is supervised
        assert "scan-complete" in out
        assert "/environ" not in script
    finally:
        os.killpg(proc.pid, 9)
