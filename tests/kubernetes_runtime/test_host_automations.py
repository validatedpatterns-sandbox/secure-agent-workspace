"""Container workspaces start the OpenClaw gateway with host-executed
automations off.

The gateway is the container's main process (`exec openclaw gateway run` at
the end of the pod's `sh -ec` script), so the agent cannot change its launch
environment; a killed gateway is restarted by the pod with the same command.
OpenClaw reads OPENCLAW_DISABLE_CRON_HOST_EXECUTION only at launch.
"""
import pytest

from saw_kubernetes.compiler import ContractError, compile_profile
from .test_openclaw import agent
from .test_runtime import sandbox, source  # noqa: F401 (fixture)

KILL_SWITCH = "export OPENCLAW_DISABLE_CRON_HOST_EXECUTION=1"


@pytest.mark.parametrize("kind", ["openai", "anthropic", "nvidia", "custom-inference"])
def test_the_gateway_starts_with_the_kill_switch(source, kind):
    agent(source, kind)
    command = compile_profile(*source)["workspaces"][0]["sandboxes"][0]["spec"]["command"]
    assert command[:2] == ["sh", "-ec"]
    lines = command[2].splitlines()
    launch = [i for i, line in enumerate(lines) if line.startswith("exec openclaw gateway run")]
    assert len(launch) == 1, "the gateway is exec'd once, as the container's main process"
    assert lines.count(KILL_SWITCH) == 1
    # Set before the launch, never undone in between.
    assert lines.index(KILL_SWITCH) < launch[0]
    assert not any("unset" in line and "CRON_HOST" in line for line in lines)


def test_a_trusted_profile_can_opt_in(source):
    agent(source)
    sandbox(source, lambda s: s.update(allowHostExecutedAutomations=True))
    script = compile_profile(*source)["workspaces"][0]["sandboxes"][0]["spec"]["command"][2]
    assert "OPENCLAW_DISABLE_CRON_HOST_EXECUTION" not in script
    assert "exec openclaw gateway run" in script


@pytest.mark.parametrize("value", ["true", "yes", 1])
def test_a_non_boolean_opt_in_is_refused(source, value):
    """Strict profile validation refuses it (the compiler does not echo
    validation details, which can contain input)."""
    agent(source)
    sandbox(source, lambda s: s.update(allowHostExecutedAutomations=value))
    with pytest.raises(ContractError, match="shared SAW schema or semantic validation"):
        compile_profile(*source)
