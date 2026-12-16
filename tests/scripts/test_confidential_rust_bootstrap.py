"""A rejected or corrupt Rust bootstrap must never be executed by either builder."""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[2]
BOOTSTRAP = ROOT / "openshell-confidential-carry/install-rust.sh"


def executable(path, content):
    path.write_text(content)
    path.chmod(0o755)


@pytest.mark.parametrize("arch,target", [("x86_64", "x86_64"), ("aarch64", "aarch64")])
@pytest.mark.parametrize("case", ["verified", "corrupt", "download-error"])
def test_download_verification_precedes_execution_and_cleans_up(tmp_path, arch, target, case):
    commands = tmp_path / "bin"
    commands.mkdir()
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    cargo = tmp_path / "cargo"
    (cargo / "bin").mkdir(parents=True)
    fixture = tmp_path / "fixture"
    fixture.write_text('#!/bin/sh\nprintf "%s\\n" "$@" > "$INSTALL_RECEIPT"\n')
    executable(commands / "uname", f"#!/bin/sh\nprintf '%s\\n' {arch}\n")
    executable(commands / "curl", """#!/usr/bin/env python3
import json,os,pathlib,sys
args=sys.argv[1:]
pathlib.Path(os.environ['FETCH_RECEIPT']).write_text(json.dumps(args))
if os.environ['DOWNLOAD_ERROR']=='yes': sys.exit(22)
pathlib.Path(args[args.index('--output')+1]).write_bytes(pathlib.Path(os.environ['FIXTURE']).read_bytes())
""")
    executable(cargo / "bin/rustup", '#!/bin/sh\nprintf "%s\\n" "$@" > "$UPDATE_RECEIPT"\n')
    script = BOOTSTRAP.read_text()
    if case == "verified":
        # Substitute a synthetic release digest only in the disposable test copy.
        # The real sha256sum, ordering, installer invocation and trap all execute.
        digest = hashlib.sha256(fixture.read_bytes()).hexdigest()
        script = re.sub(r"rustup_sha256=[a-f0-9]{64}", "rustup_sha256=" + digest, script)
    candidate = tmp_path / "install-rust.sh"
    candidate.write_text(script)
    environment = dict(os.environ, PATH=str(commands) + os.pathsep + os.environ["PATH"],
                       CARGO_HOME=str(cargo), TMPDIR=str(scratch), FIXTURE=str(fixture),
                       FETCH_RECEIPT=str(tmp_path / "fetch.json"),
                       INSTALL_RECEIPT=str(tmp_path / "install.args"),
                       UPDATE_RECEIPT=str(tmp_path / "update.args"),
                       DOWNLOAD_ERROR="yes" if case == "download-error" else "no")
    result = subprocess.run(["sh", str(candidate), "1.95.0"], env=environment, capture_output=True, text=True)
    args = json.loads((tmp_path / "fetch.json").read_text())
    assert args[-1] == f"https://static.rust-lang.org/rustup/archive/1.29.3/{target}-unknown-linux-gnu/rustup-init"
    assert args[args.index("--proto") + 1] == "=https" and "--tlsv1.2" in args
    assert not list(scratch.iterdir())
    if case == "verified":
        assert result.returncode == 0, result.stderr
        assert (tmp_path / "install.args").read_text().splitlines() == [
            "-y", "--no-modify-path", "--profile", "minimal", "--default-toolchain", "1.95.0",
            "--default-host", target + "-unknown-linux-gnu"]
        assert (tmp_path / "update.args").read_text().splitlines() == ["set", "auto-self-update", "disable"]
    else:
        assert result.returncode != 0
        assert not (tmp_path / "install.args").exists()
        assert not (tmp_path / "update.args").exists()


def test_unsupported_architecture_never_downloads_or_executes(tmp_path):
    executable(tmp_path / "uname", "#!/bin/sh\nprintf 'riscv64\\n'\n")
    executable(tmp_path / "curl", '#!/bin/sh\ntouch "$FETCH_RECEIPT"\n')
    environment = dict(os.environ, PATH=str(tmp_path) + os.pathsep + os.environ["PATH"],
                       FETCH_RECEIPT=str(tmp_path / "fetched"))
    result = subprocess.run(["sh", str(BOOTSTRAP), "1.95.0"], env=environment, capture_output=True, text=True)
    assert result.returncode != 0 and "unsupported" in result.stderr
    assert not (tmp_path / "fetched").exists()


def test_both_builder_contexts_use_the_verified_bootstrap():
    for component in ["supervisor", "gateway"]:
        base = ROOT / f"openshell-{component}-carry"
        dockerfile = (base / "Dockerfile").read_text()
        assert "sh.rustup.rs" not in dockerfile
        assert 'RUN sh /tmp/install-rust.sh "${RUST_VERSION}"' in dockerfile
        assert "COPY openshell-confidential-carry/install-rust.sh /tmp/install-rust.sh" in dockerfile
        assert "!openshell-confidential-carry/install-rust.sh" in (base / "Dockerfile.dockerignore").read_text()
