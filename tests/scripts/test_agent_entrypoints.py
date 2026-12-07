"""Exercise the TUI and GUI launchers with fake executables."""
import json
import os
from pathlib import Path
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[2]


def executable(path, source):
    path.write_text(source)
    path.chmod(0o755)


@pytest.mark.parametrize("mode", ["nemoclaw", "openclaw"])
def test_tui_uses_the_local_password_without_putting_it_in_arguments(tmp_path, mode):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    output = tmp_path / "call.json"
    executable(bindir / "openshell", '''#!/usr/bin/env python3
import json,os,sys
from pathlib import Path
args=sys.argv[1:]
assert args[:3] == ["--gateway","alice","sandbox"]
assert "--tty" in args and "--no-tty" not in args
assert "-n" in args and args[args.index("-n")+1] == "cuda-sandbox"
assert args[args.index("--workspace")+1] == "cuda-dev"
Path(os.environ["TUI_TEST_ARGS"]).write_text(json.dumps(args))
os.execv("/bin/bash", ["bash","-c",args[-1]])
''')
    executable(bindir / "node", '#!/bin/sh\nprintf %s test-local-password\n')
    executable(bindir / "openclaw", '''#!/usr/bin/env python3
import json,os,sys
from pathlib import Path
Path(os.environ["TUI_TEST_OUTPUT"]).write_text(json.dumps({"args":sys.argv[1:],
    "env":{k:os.environ.get(k) for k in ("HOME","OPENCLAW_HOME","OPENCLAW_CONFIG_PATH",
        "OPENCLAW_GATEWAY_PASSWORD","SQLITE_TMPDIR","TMPDIR","OPENCLAW_NIX_MODE")}}))
''')
    executable(bindir / "ssh", '#!/bin/sh\necho "unexpected password-less SSH entrypoint" >&2\nexit 99\n')
    args = tmp_path / "args.json"
    env = dict(os.environ, PATH=f"{bindir}:{os.environ['PATH']}", OPENSHELL_SAW_NAME="alice",
               SANDBOX_NAME="cuda-sandbox", WORKSPACE="cuda-dev", TUI_TEST_OUTPUT=str(output),
               TUI_TEST_ARGS=str(args))
    result = subprocess.run(["bash",str(ROOT / "scripts/saw-tui.sh"),mode],env=env,
                            text=True,capture_output=True)
    assert result.returncode == 0, result.stderr
    call = json.loads(output.read_text())
    assert call["args"] == ["tui"]
    assert call["env"] == {
        "HOME":"/sandbox", "OPENCLAW_HOME":"/sandbox",
        "OPENCLAW_CONFIG_PATH":"/sandbox/.openclaw/openclaw.json",
        "OPENCLAW_GATEWAY_PASSWORD":"test-local-password",
        "SQLITE_TMPDIR":"/sandbox/.openclaw/state", "TMPDIR":"/sandbox/.openclaw/state",
        "OPENCLAW_NIX_MODE":"0"}
    assert "test-local-password" not in args.read_text() + result.stdout + result.stderr


@pytest.fixture
def gui(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    for name in ("OPENSHELL_SAW_NAME", "SANDBOX_NAME", "GATEWAY_NAME"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GUI_PORT", "28789")
    monkeypatch.setenv("SSH_USER", "dev")
    monkeypatch.setenv("WORKSPACE", "lab")
    executable(tmp_path / "openshell", '''#!/bin/sh
echo "$*" >> openshell.calls
if [ "$4" = list ]; then printf 'first\\nsecond\\n'; else echo "$GATEWAY_CONFIG"; fi
''')
    executable(tmp_path / "lsof", "#!/bin/sh\nexit 1\n")
    executable(tmp_path / "ssh", '''#!/bin/sh
echo "$*" > ssh.args
echo $$ > ssh.pid
exec /bin/sleep 5
''')
    # A browser failure exercises the launcher's EXIT trap while SSH is still live.
    executable(tmp_path / "open", '#!/bin/sh\nprintf %s "$1" > browser.url\nexit 24\n')
    def launch():
        return subprocess.run(["bash", str(ROOT / "scripts/saw-gui.sh")],
                              text=True, capture_output=True, timeout=10)
    return launch


@pytest.mark.parametrize("discovery", [True, False])
def test_gui_selection_auth_and_forward_cleanup(gui, tmp_path, monkeypatch, discovery):
    if discovery:
        monkeypatch.setenv("OPENSHELL_SAW_NAME", "alice")
        monkeypatch.setenv("GATEWAY_NAME", "ignored")
        monkeypatch.setenv("GATEWAY_CONFIG", '{"gateway":{"auth":{"mode":"trusted-proxy"}}}')
        sandbox, fragment = "first", ""
    else:
        monkeypatch.setenv("GATEWAY_NAME", "alice")
        monkeypatch.setenv("SANDBOX_NAME", "chosen")
        monkeypatch.setenv("GATEWAY_CONFIG", '{"gateway":{"auth":{"token":"test-only"}}}')
        sandbox, fragment = "chosen", "#token=test-only"
    result = gui()
    assert result.returncode == 24, result.stderr
    calls = (tmp_path / "openshell.calls").read_text().splitlines()
    assert calls[:-1] == (["--gateway alice sandbox list --workspace lab --names"] if discovery else [])
    assert calls[-1].startswith(f"--gateway alice sandbox exec -n {sandbox} --workspace lab ")
    assert (tmp_path / "browser.url").read_text() == f"http://localhost:28789/{fragment}"
    assert f"-L 28789:127.0.0.1:18789 -N dev@openshell-{sandbox}.lab" in (tmp_path / "ssh.args").read_text()
    assert "test-only" not in result.stdout + result.stderr
    with pytest.raises(ProcessLookupError):
        os.kill(int((tmp_path / "ssh.pid").read_text()), 0)


def test_gui_refuses_an_occupied_port_before_connecting(gui, tmp_path, monkeypatch):
    monkeypatch.setenv("OPENSHELL_SAW_NAME", "alice")
    monkeypatch.setenv("SANDBOX_NAME", "chosen")
    executable(tmp_path / "lsof", "#!/bin/sh\nexit 0\n")
    result = gui()
    assert result.returncode == 1
    assert "port 28789 is in use" in result.stderr
    assert not (tmp_path / "openshell.calls").exists()


@pytest.mark.parametrize("ssh_status,expected_status", [(37, 37), (0, 1)])
def test_gui_reports_ssh_stopping_without_opening_browser(gui, tmp_path, monkeypatch,
                                                        ssh_status, expected_status):
    monkeypatch.setenv("GATEWAY_NAME", "alice")
    monkeypatch.setenv("SANDBOX_NAME", "chosen")
    monkeypatch.setenv("GATEWAY_CONFIG", '{"gateway":{"auth":{"mode":"trusted-proxy"}}}')
    executable(tmp_path / "ssh", f"#!/bin/sh\nexit {ssh_status}\n")
    result = gui()
    assert result.returncode == expected_status
    assert "Error: the UI forward stopped." in result.stderr
    assert not (tmp_path / "browser.url").exists()
