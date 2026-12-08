"""Profile setup: files and scripts a generic sandbox runs (shared core and the VM installer)."""
import hashlib
import json
import os
import subprocess
import time
from pathlib import Path

import pytest

from test_apply_profiles import _creates, make_applier


SETUP = {
    "files": [{"path": ".config/tool/config.json", "content": '{"base": "set"}\n'}],
    "before": [{"name": "configure.sh",
                "run": '#!/bin/sh\necho "url=$SAW_INFERENCE_BASE_URL model=$SAW_INFERENCE_MODEL" > "$HOME/configured"\n'}],
    "after": [{"name": "later.sh", "run": '#!/bin/sh\necho done > "$HOME/after-ran"\n'}],
}


@pytest.fixture
def profiles(ab, shipped_profile_files):
    return ab.parse_profiles(shipped_profile_files)


@pytest.fixture
def creds(ab, profiles, secrets_dir, config, credential_mode):
    return ab.resolve_credentials(profiles, secrets_dir, config["credentialProxy"], credential_mode)


def _toolbox(profiles):
    ws = next(ws for p in profiles for ws in p.workspaces if ws.name == "default"
              and any(s.name == "toolbox" for s in ws.sandboxes))
    return ws, next(s for s in ws.sandboxes if s.name == "toolbox")


def test_setup_problems_accept_a_rendered_block(ab):
    assert ab.setup_problems(SETUP) == []
    assert ab.setup_problems({}) == []


@pytest.mark.parametrize("setup, problem", [
    ({"files": [{"path": "../escape", "content": ""}]}, "without '..'"),
    ({"files": [{"path": "/etc/passwd", "content": ""}]}, "relative to $HOME"),
    ({"files": [{"path": ".saw/setup/x", "content": ""}]}, "outside .saw/"),
    ({"files": [{"path": "a", "content": "", "mode": "755"}]}, "octal string"),
    ({"files": [{"path": "a", "source": "files/a"}]}, "rendered by the saw-bom chart"),
    ({"before": [{"source": "scripts/a.sh"}]}, "rendered by the saw-bom chart"),
    ({"before": [{"name": "a.sh", "run": "x"}, {"name": "a.sh", "run": "y"}]}, "listed twice"),
    ({"after": [{"name": "../a", "run": "x"}]}, "simple file name"),
    ({"before": [{"name": "a.sh", "run": " "}]}, "non-empty script"),
    ({"steps": []}, "unknown keys"),
    ({"files": [{"path": "big", "content": "x" * (64 * 1024 + 1)}]}, "the limit is"),
])
def test_setup_problems_refuse_unsafe_or_unrendered_entries(ab, setup, problem):
    assert any(problem in p for p in ab.setup_problems(setup)), ab.setup_problems(setup)


def test_setup_digest_is_empty_without_setup_and_changes_with_content(ab):
    assert ab.setup_digest({}) == ""
    changed = json.loads(json.dumps(SETUP))
    changed["after"][0]["run"] += "# edit\n"
    assert ab.setup_digest(SETUP) != ab.setup_digest(changed)


def test_setup_script_writes_files_runs_before_then_after_then_main(ab, tmp_path):
    script = ab.setup_script(SETUP, {"SAW_INFERENCE_BASE_URL": "https://models.example.test/v1",
                                     "SAW_INFERENCE_MODEL": "org/model", "UNRELATED": "dropped"},
                             main="echo main-ran")
    home, tmp = tmp_path / "home", tmp_path / "tmp"
    home.mkdir(exist_ok=True)
    tmp.mkdir()
    result = subprocess.run(["sh", "-c", script], capture_output=True, text=True,
                            env={"HOME": str(home), "TMPDIR": str(tmp), "PATH": os.environ["PATH"]})
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "main-ran"
    assert "saw setup: before configure.sh" in result.stderr
    assert (home / ".config/tool/config.json").read_text() == '{"base": "set"}\n'
    assert (home / "configured").read_text().strip() == "url=https://models.example.test/v1 model=org/model"
    for _ in range(50):
        if (home / "after-ran").exists():
            break
        time.sleep(0.1)
    assert (home / "after-ran").read_text().strip() == "done"
    assert "UNRELATED" not in script


def test_a_failing_before_script_stops_the_sandbox(ab, tmp_path):
    setup = {"before": [{"name": "fail.sh", "run": "#!/bin/sh\nexit 3\n"}]}
    result = subprocess.run(["sh", "-c", ab.setup_script(setup, {}, main="echo main-ran")],
                            capture_output=True, text=True,
                            env={"HOME": str(tmp_path), "TMPDIR": str(tmp_path), "PATH": os.environ["PATH"]})
    assert result.returncode == 3
    assert "main-ran" not in result.stdout


def test_setup_is_only_for_generic_sandboxes(ab, profiles):
    notebook = next(s for p in profiles for ws in p.workspaces for s in ws.sandboxes
                    if s.name == "notebook")
    notebook.setup = SETUP
    with pytest.raises(ab.InstallerError, match="setup is only for generic sandboxes"):
        ab.validate_profiles(profiles)


def test_vm_installer_runs_setup_as_the_sandbox_command(ab, fake_env, config, profiles, creds):
    ws, toolbox = _toolbox(profiles)
    toolbox.enabled = True
    toolbox.setup = SETUP
    make_applier(ab, config, creds).apply(profiles)
    create, = _creates(fake_env, "toolbox")
    command = create[create.index("--") + 1:]
    # The label hashes the whole start command (setup and the values it gets).
    label = hashlib.sha256(b"vm-setup-v2\n" + command[2].encode()).hexdigest()[:16]
    assert f"{ab.SETUP_LABEL_KEY}={label}" in create
    assert command[:2] == ["sh", "-c"]
    assert "saw setup: before configure.sh" in command[2]
    assert "export SAW_SANDBOX=toolbox" in command[2] and "exec sleep infinity" in command[2]


def test_vm_setup_change_recreates_and_keeps_files(ab, fake_env, config, profiles, creds, capsys):
    ws, toolbox = _toolbox(profiles)
    toolbox.enabled = True
    toolbox.setup = SETUP
    make_applier(ab, config, creds).apply(profiles)
    state = fake_env.openshell_state()
    key = next(k for k in state["sandboxes"] if k.endswith("/toolbox"))
    state["sandboxes"][key]["files"] = {"proof.txt": "keep this work"}
    (fake_env.state / "openshell.json").write_text(json.dumps(state))
    toolbox.setup = {**SETUP, "after": [{"name": "later.sh", "run": "#!/bin/sh\necho changed\n"}]}
    make_applier(ab, config, creds).apply(profiles)
    assert len(_creates(fake_env, "toolbox")) == 2
    assert fake_env.openshell_state()["sandboxes"][key]["files"]["proof.txt"] == "keep this work"
    assert "different setup files or scripts; recreating it" in capsys.readouterr().out
    make_applier(ab, config, creds).apply(profiles)
    assert len(_creates(fake_env, "toolbox")) == 2


def test_vm_setup_revision_recreates_legacy_sandbox_once(ab, fake_env, config, profiles, creds):
    ws, toolbox = _toolbox(profiles)
    toolbox.enabled = True
    toolbox.setup = SETUP
    make_applier(ab, config, creds).apply(profiles)
    create, = _creates(fake_env, "toolbox")
    command = create[create.index("--") + 1:]
    old_digest = hashlib.sha256(command[2].encode()).hexdigest()[:16]
    state = fake_env.openshell_state()
    labels = state["labels"]["sandbox/default/toolbox"]
    labels[:] = [label for label in labels if not label.startswith(ab.SETUP_LABEL_KEY + "=")]
    labels.append(f"{ab.SETUP_LABEL_KEY}={old_digest}")
    fake_env.set_openshell_state(state)

    make_applier(ab, config, creds).apply(profiles)
    assert len(_creates(fake_env, "toolbox")) == 2
    make_applier(ab, config, creds).apply(profiles)
    assert len(_creates(fake_env, "toolbox")) == 2


def test_vm_inference_change_recreates_a_setup_sandbox(ab, fake_env, config, profiles, creds, capsys):
    # The setup command carries the resolved endpoint and model
    # (SAW_INFERENCE_*); a new model in the Secret must reach the scripts,
    # not leave the sandbox configured for the old one.
    ws, toolbox = _toolbox(profiles)
    toolbox.enabled = True
    toolbox.setup = SETUP
    provider = next(p.name for p in ws.providers if p.enabled and not p.credential_free)
    toolbox.inference_values = {"providerRef": provider, "protocol": "openai",
                                "baseUrl": "https://models.example.test/v1", "model": "org/first"}
    make_applier(ab, config, creds).apply(profiles)
    make_applier(ab, config, creds).apply(profiles)
    assert len(_creates(fake_env, "toolbox")) == 1
    toolbox.inference_values = {**toolbox.inference_values, "model": "org/second"}
    make_applier(ab, config, creds).apply(profiles)
    creates = _creates(fake_env, "toolbox")
    assert len(creates) == 2
    assert "export SAW_INFERENCE_MODEL=org/second" in creates[-1][-1]
    assert "recreating it" in capsys.readouterr().out


@pytest.mark.parametrize("via", [None, "volume"], ids=["gateway-archive", "workload-volume"])
def test_vm_setup_replay_runs_after_archive_restore_and_before_completion(
        ab, fake_env, config, profiles, creds, tmp_path, via):
    ws, toolbox = _toolbox(profiles)
    toolbox.enabled = True
    toolbox.setup = {
        "files": [{"path": ".config/tool/config.json", "content": '{"endpoint":"current"}\n'}],
        "before": [{"name": "configure.sh", "run":
                    '#!/bin/sh\nprintf "%s %s" "$SAW_INFERENCE_BASE_URL" '
                    '"$SAW_INFERENCE_MODEL" > "$HOME/current-inference"\n'}],
        "after": [{"name": "after.sh", "run": "touch $HOME/after-ran"}],
    }
    provider = next(p.name for p in ws.providers if p.enabled and not p.credential_free)
    toolbox.inference_values = {"providerRef": provider, "protocol": "openai",
                                "baseUrl": "https://new.example.test/v1", "model": "org/new"}
    applier = make_applier(ab, config, creds)
    home, tmp = tmp_path / "sandbox-home", tmp_path / "tmp"
    home.mkdir()
    tmp.mkdir(exist_ok=True)
    events = []
    applier.wait_exec_ready = lambda *_: events.append("ready")
    applier.wait_startup_setup = lambda *_: events.append("startup")

    def restore(*_):
        events.append("restore")
        (home / ".config/tool").mkdir(parents=True, exist_ok=True)
        (home / ".config/tool/config.json").write_text('{"endpoint":"old"}\n')
        (home / "proof.txt").write_text("user work")

    applier.restore_sandbox = restore

    def cli(*args, **kwargs):
        assert args[:2] == ("sandbox", "exec")
        assert kwargs == {"check": False, "quiet": True, "timeout": 900}
        command = list(args[args.index("--") + 1:])
        assert "export HOME=/sandbox" in command[2]
        command[2] = command[2].replace("export HOME=/sandbox", "export HOME=" + str(home))
        assert command[:2] == ["sh", "-c"]
        assert "exec true" in command[2]
        assert "after.sh" not in command[2]
        events.append("setup")
        result = subprocess.run(command, capture_output=True, text=True,
                                env={"HOME": str(tmp_path / "wrong-home"), "TMPDIR": str(tmp),
                                     "PATH": os.environ["PATH"]})
        assert result.returncode == 0, result.stderr
        return ab.Result(0, result.stdout, result.stderr)

    applier.cli = cli
    applier.recover_openclaw_lock = lambda *_: events.append("lock")
    applier.complete_migration = lambda *_: events.append("complete")
    key = applier.migration_key(ws, toolbox)
    record = {"toInstance": "replacement", "fromInstance": "original",
              "archive": str(tmp_path / "archive.tar.gz"), "sha256": "a" * 64}
    if via:
        record["via"] = via
    applier.migrations[key] = record

    state = applier.recover_migration(ws, toolbox, "running", ("", "replacement", ""))

    assert state == "running"
    assert events == ["ready", "startup", "restore", "setup", "lock", "complete"]
    assert json.loads((home / ".config/tool/config.json").read_text()) == {"endpoint": "current"}
    assert (home / "current-inference").read_text() == "https://new.example.test/v1 org/new"
    assert (home / "proof.txt").read_text() == "user work"
    assert not (home / "after-ran").exists()


@pytest.mark.parametrize("failure", [7, 124], ids=["script-exit", "timeout"])
def test_failed_vm_setup_replay_keeps_migration_record_for_retry(
        ab, fake_env, config, profiles, creds, tmp_path, failure):
    ws, toolbox = _toolbox(profiles)
    toolbox.enabled = True
    toolbox.setup = {"before": [{"name": "configure.sh", "run":
        '#!/bin/sh\n[ ! -f "$TMPDIR/fail" ] || exit 7\ntouch "$HOME/configured"\n'}]}
    applier = make_applier(ab, config, creds)
    home, tmp = tmp_path / "home", tmp_path / "tmp"
    home.mkdir(exist_ok=True)
    tmp.mkdir(exist_ok=True)
    unpacked = []
    completions = []
    attempts = []
    applier.wait_exec_ready = lambda *_: None
    applier.wait_startup_setup = lambda *_: None

    def restore(*_):
        if not unpacked:
            unpacked.append("once")
            (home / "user.txt").write_text("preserved")

    applier.restore_sandbox = restore

    def cli(*args, **kwargs):
        attempts.append("setup")
        assert kwargs == {"check": False, "quiet": True, "timeout": 900}
        command = list(args[args.index("--") + 1:])
        assert "export HOME=/sandbox" in command[2]
        command[2] = command[2].replace("export HOME=/sandbox", "export HOME=" + str(home))
        if len(attempts) == 1:
            if failure == 124:
                return ab.Result(124, "", "timed out")
            (tmp / "fail").touch()
        else:
            (tmp / "fail").unlink(missing_ok=True)
        result = subprocess.run(command, capture_output=True, text=True,
                                env={"HOME": str(tmp_path / "wrong-home"), "TMPDIR": str(tmp),
                                     "PATH": os.environ["PATH"]})
        return ab.Result(result.returncode, result.stdout, result.stderr)

    applier.cli = cli
    applier.recover_openclaw_lock = lambda *_: None
    applier.complete_migration = lambda *_: completions.append("complete")
    key = applier.migration_key(ws, toolbox)
    record = {"toInstance": "replacement", "fromInstance": "original",
              "archive": str(tmp_path / "archive.tar.gz"), "sha256": "a" * 64}
    applier.migrations[key] = record

    with pytest.raises(ab.InstallerError, match="setup replay failed.*archive is retained"):
        applier.recover_migration(ws, toolbox, "running", ("", "replacement", ""))

    assert applier.migrations[key] is record
    assert not completions
    assert (home / "user.txt").read_text() == "preserved"
    (home / "user.txt").write_text("newer edit")
    applier.recover_migration(ws, toolbox, "running", ("", "replacement", ""))
    assert unpacked == ["once"]
    assert attempts == ["setup", "setup"]
    assert completions == ["complete"]
    assert (home / "user.txt").read_text() == "newer edit"
    assert (home / "configured").exists()


def test_migration_replay_reconfigures_shipped_opencode_settings(ab, profiles, config, creds, tmp_path):
    ws, toolbox = _toolbox(profiles)
    toolbox.enabled = True
    provider = next(p.name for p in ws.providers if p.enabled and not p.credential_free)
    toolbox.setup = {"before": [{"name": "configure-opencode.sh",
                                  "run": (Path(__file__).resolve().parents[2]
                                          / "charts/saw-bom/profiles/opencode/default/scripts/configure-opencode.sh")
                                          .read_text()}]}
    toolbox.inference_values = {"providerRef": provider, "protocol": "openai",
                                "baseUrl": "https://new.example.test/v1", "model": "org/new"}
    applier = make_applier(ab, config, creds)
    command = applier.sandbox_setup_replay(ws, toolbox)
    home, tmp = tmp_path / "home", tmp_path / "tmp"
    home.mkdir(exist_ok=True)
    tmp.mkdir(exist_ok=True)
    config_path = home / ".config/opencode/opencode.json"
    config_path.parent.mkdir(parents=True)
    config_path.write_text(json.dumps({"model": "saw/org/old", "custom": "keep",
                                       "provider": {"user-provider": {"name": "user"}}}))

    assert "export HOME=/sandbox" in command
    command = command.replace("export HOME=/sandbox", "export HOME=" + str(home))
    result = subprocess.run(["sh", "-c", command], capture_output=True, text=True,
                            env={"HOME": str(tmp_path / "wrong-home"), "TMPDIR": str(tmp), "PATH": os.environ["PATH"]})

    assert result.returncode == 0, result.stderr
    updated = json.loads(config_path.read_text())
    assert updated["model"] == "saw/org/new"
    assert updated["provider"]["saw"]["options"] == {
        "baseURL": "https://new.example.test/v1", "apiKey": "{env:NVIDIA_API_KEY}"}
    assert updated["provider"]["saw"]["models"]["org/new"]["name"] == "org/new"
    assert updated["custom"] == "keep"
    assert updated["provider"]["user-provider"] == {"name": "user"}


def test_sandboxes_without_setup_keep_their_command_and_no_label(ab, fake_env, config, profiles, creds):
    ws, toolbox = _toolbox(profiles)
    toolbox.enabled = True
    make_applier(ab, config, creds).apply(profiles)
    create, = _creates(fake_env, "toolbox")
    assert create[-3:] == ["sh", "-c", "sleep infinity"]
    assert not any(arg.startswith(ab.SETUP_LABEL_KEY) for arg in create)
    make_applier(ab, config, creds).apply(profiles)
    assert len(_creates(fake_env, "toolbox")) == 1



def test_setup_script_home_overrides_the_supervisor_home(ab, tmp_path):
    # Container and Kata: the supervisor sets HOME=/sandbox (the image's, not
    # writable); files and scripts go to the retained workspace volume.
    image_home, workspace, tmp = tmp_path / "image", tmp_path / "workspace", tmp_path / "tmp"
    for d in (image_home, workspace, tmp):
        d.mkdir()
    setup = {"files": [{"path": "a/b.txt", "content": "x"}],
             "before": [{"name": "home.sh", "run": "#!/bin/sh\necho \"$HOME\" > \"$HOME/seen\"\n"}]}
    script = ab.setup_script(setup, {}, main="true", home=str(workspace))
    result = subprocess.run(["sh", "-c", script], capture_output=True, text=True,
                            env={"HOME": str(image_home), "TMPDIR": str(tmp), "PATH": os.environ["PATH"]})
    assert result.returncode == 0, result.stderr
    assert (workspace / "a/b.txt").read_text() == "x"
    assert (workspace / "seen").read_text().strip() == str(workspace)
    assert not any(image_home.iterdir())
    assert "export HOME" not in ab.setup_script(setup, {}, main="true")


@pytest.mark.parametrize("fail", [False, True])
def test_startup_marker_records_before_script_result(ab, tmp_path, fail):
    setup = {"before": [{"name": "configure.sh", "run":
              "#!/bin/sh\n" + ("exit 7\n" if fail else "test ! -f \"$TMPDIR/saw-setup/before.done\"\n")}]}
    result = subprocess.run(["sh", "-c", ab.setup_script(setup, {}, main="true", signal_ready=True)],
                            capture_output=True, text=True,
                            env={"HOME": str(tmp_path), "TMPDIR": str(tmp_path), "PATH": os.environ["PATH"]})
    assert result.returncode == (7 if fail else 0)
    assert (tmp_path / "saw-setup/before.done").exists() is not fail
    assert (tmp_path / "saw-setup/before.failed").exists() is fail


@pytest.mark.parametrize("state", ["delayed", "failed", "missing"])
def test_migration_waits_for_startup_setup(ab, config, creds, profiles, tmp_path, state):
    ws, sb = _toolbox(profiles)
    sb.setup = SETUP
    applier = make_applier(ab, config, creds)
    marker_dir = tmp_path / "saw-setup"
    marker_dir.mkdir()
    if state == "failed":
        (marker_dir / "before.failed").touch()
    def cli(*args, **kwargs):
        assert kwargs == {"check": False, "quiet": True, "timeout": 900}
        command = list(args[args.index("--") + 1:])
        if state == "delayed":
            command[2] = '(sleep 0.1; touch "$TMPDIR/saw-setup/before.done") & ' + command[2]
        try:
            result = subprocess.run(command, capture_output=True, text=True, timeout=2,
                                    env={"TMPDIR": str(tmp_path), "PATH": os.environ["PATH"]})
            return ab.Result(result.returncode, result.stdout, result.stderr)
        except subprocess.TimeoutExpired:
            return ab.Result(124)
    applier.cli = cli
    if state == "delayed":
        applier.wait_startup_setup(ws, sb)
    else:
        with pytest.raises(ab.InstallerError, match="startup setup.*archive is retained"):
            applier.wait_startup_setup(ws, sb)
