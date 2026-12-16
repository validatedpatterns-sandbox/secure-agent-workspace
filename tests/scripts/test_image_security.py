"""Registry input boundaries and mirror shell injection regressions."""
import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]


def executable(path, body):
    path.write_text("#!/bin/bash\nset -euo pipefail\n" + body)
    path.chmod(0o755)


@pytest.mark.parametrize("repo", ["ghcr.io:443/validatedpatterns-sandbox", "ghcr.io:0443/validatedpatterns-sandbox/sub", "https://ghcr.io/validatedpatterns-sandbox", "ghcr.io/example;true", "ghcr.io/example ", "ghcr.io/example/../validatedpatterns-sandbox"])
def test_publish_guard_rejects_aliases_and_malformed_repositories(repo):
    result = subprocess.run(["bash", str(ROOT / "scripts/check-build-repo.sh"), repo], capture_output=True, text=True)
    assert result.returncode != 0


@pytest.mark.parametrize("repo", ["", "ghcr.io/example", "localhost:5000/team", "registry.example:443/team/project"])
def test_publish_guard_accepts_internal_or_other_namespaces(repo):
    result = subprocess.run(["bash", str(ROOT / "scripts/check-build-repo.sh"), repo], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("variable,value", [("IMAGE_REPO", 'ghcr.io/$(touch "$INJECTION_MARKER")'), ("IMAGE_TAG", 'latest";true;#'), ("BUILD_NS", "bad.namespace"), ("IMAGES", "gateway;true"), ("IMAGES", "a" * 57), ("IMAGES", "openshell-gateway\nbad;true")])
def test_invalid_mirror_inputs_stop_before_cluster_work(tmp_path, variable, value):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    calls = tmp_path / "calls"
    executable(bindir / "oc", 'echo called >> "$CALLS"\nexit 93\n')
    env = dict(os.environ, PATH=f"{bindir}:{os.environ['PATH']}", CALLS=str(calls),
               BUILD_NS="test-build", IMAGE_REPO="ghcr.io/example", IMAGE_TAG="latest", IMAGES="openshell-gateway")
    env[variable] = value
    result = subprocess.run(["bash", str(ROOT / "scripts/mirror-images-incluster.sh")], env=env, capture_output=True, text=True)
    assert result.returncode != 0
    assert not calls.exists(), "invalid inputs must fail before any cluster mutation"


@pytest.mark.parametrize("script", ["images-mirror.sh", "mirror-images-incluster.sh"])
@pytest.mark.parametrize("version", ["v0.1.6", ""])
def test_old_version_input_stops_mirror_before_cluster_work(tmp_path, script, version):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    calls = tmp_path / "oc-calls"
    executable(bindir / "oc", 'printf "%s\\n" "$*" >> "$CALLS"\n')
    env = dict(os.environ, PATH=f"{bindir}:{os.environ['PATH']}", CALLS=str(calls),
               OPENSHELL_VERSION=version, IMAGE_TAG="sha-requested")
    result = subprocess.run(["bash", str(ROOT / "scripts" / script)], env=env,
                            capture_output=True, text=True)
    assert result.returncode != 0
    assert "OPENSHELL_VERSION" in result.stderr
    assert "IMAGE_TAG" in result.stderr
    assert not calls.exists()


@pytest.mark.parametrize("from_command_line", [False, True])
def test_images_mirror_rejects_old_version_input(tmp_path, from_command_line):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    calls = tmp_path / "oc-calls"
    executable(bindir / "oc", 'printf "%s\\n" "$*" >> "$CALLS"\n')
    env = dict(os.environ, PATH=f"{bindir}:{os.environ['PATH']}", CALLS=str(calls))
    env.pop("OPENSHELL_VERSION", None)
    args = ["make", "-s", "images-mirror"]
    if from_command_line:
        args.append("OPENSHELL_VERSION=v0.1.6")
    else:
        env["OPENSHELL_VERSION"] = "v0.1.6"
    result = subprocess.run(args, cwd=ROOT, env=env,
                            capture_output=True, text=True)
    assert result.returncode != 0
    assert "Set IMAGE_TAG instead" in result.stderr
    assert not calls.exists()


def test_incluster_missing_tag_fails_without_latest_alias(tmp_path):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    calls = tmp_path / "oc-calls"
    executable(bindir / "uname", 'printf "Darwin\\n"\n')
    executable(bindir / "oc", r'''
printf '%s\n' "$*" >> "$CALLS"
if [[ "$1" == apply ]]; then
  cat > /dev/null
elif [[ "$1 $2" == 'get job' ]]; then
  if [[ "$*" == *'.status.succeeded'* ]]; then
    printf ''
  elif [[ "$*" == *'Failed'* ]]; then
    printf 'True'
  fi
elif [[ "$1" == logs ]]; then
  printf 'manifest unknown\n'
fi
''')
    env = dict(os.environ, PATH=f"{bindir}:{os.environ['PATH']}", CALLS=str(calls),
               IMAGE_TAG="sha-missing", BUILD_NS="test-build",
               IMAGE_REPO="ghcr.io/validatedpatterns-sandbox")
    env.pop("OPENSHELL_VERSION", None)
    result = subprocess.run(["bash", str(ROOT / "scripts/images-mirror.sh")], env=env,
                            capture_output=True, text=True)
    assert result.returncode != 0
    assert "image mirror failed for ghcr.io/validatedpatterns-sandbox/openshell-gateway:sha-missing" in result.stderr
    assert "manifest unknown" in result.stdout
    assert all(not call.startswith("tag ") for call in calls.read_text().splitlines())


@pytest.mark.parametrize("tag", ["latest", "sha-review"])
@pytest.mark.parametrize("images", ["openshell-gateway", "openshell-gateway nemoclaw-cli"])
def test_incluster_mirror_renders_jobs_without_envsubst(tmp_path, tag, images):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    # Match the utility container: only the tools this script needs, no gettext.
    for tool in ("bash", "dirname", "date", "cat"):
        (bindir / tool).symlink_to(shutil.which(tool))
    assert not (bindir / "envsubst").exists()
    jobs = tmp_path / "jobs.yaml"
    executable(bindir / "oc", r'''
case "$*" in
  "apply -n test-build -f -")
    printf '\n---\n' >> "$JOB_SPECS"
    cat >> "$JOB_SPECS" ;;
  "get job "*succeeded*) echo 1 ;;
esac
exit 0
''')
    env = dict(os.environ, PATH=str(bindir), JOB_SPECS=str(jobs),
               BUILD_NS="test-build", IMAGE_REPO="registry.example:5000/team/images",
               IMAGE_TAG=tag, IMAGES=images, TOKEN="caller-token-must-not-be-rendered")
    env.pop("OPENSHELL_VERSION", None)
    result = subprocess.run([str(bindir / "bash"), str(ROOT / "scripts/mirror-images-incluster.sh")],
                            env=env, capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    rendered = jobs.read_text()
    assert env["TOKEN"] not in rendered
    docs = list(yaml.safe_load_all(rendered))
    assert len(docs) == len(images.split())
    for image, job in zip(images.split(), docs):
        assert job["metadata"]["name"] == f"mirror-{image}"
        container = job["spec"]["template"]["spec"]["containers"][0]
        settings = {item["name"]: item["value"] for item in container["env"]}
        assert settings == {
            "MIRROR_IMAGE": image,
            "MIRROR_REPO": env["IMAGE_REPO"],
            "MIRROR_TAG": tag,
            "MIRROR_NAMESPACE": "test-build",
            "HOME": "/tmp/skopeo-home",
            "XDG_RUNTIME_DIR": "/tmp/xdg-runtime",
        }
        command = container["command"][2]
        for variable in ("HOME", "XDG_RUNTIME_DIR", "TOKEN", "MIRROR_REPO", "MIRROR_IMAGE", "MIRROR_TAG", "MIRROR_NAMESPACE"):
            assert "${" + variable + "}" in command


def test_mirror_values_are_data_not_shell_source(tmp_path):
    job = yaml.safe_load((ROOT / "scripts/mirror-images-job.yaml").read_text())
    marker = tmp_path / "injected"
    malicious = f'ghcr.io/$(touch {marker})/example'
    env = dict(os.environ, MIRROR_IMAGE="openshell-gateway", MIRROR_REPO=malicious,
               MIRROR_TAG="latest", MIRROR_NAMESPACE="test-build",
               HOME=str(tmp_path / "home"), XDG_RUNTIME_DIR=str(tmp_path / "runtime"))
    container = job["spec"]["template"]["spec"]["containers"][0]
    command = container["command"][2]
    assert malicious not in command
    bindir = tmp_path / "bin"
    bindir.mkdir()
    captured = tmp_path / "args"
    executable(bindir / "cat", 'printf fake-token\n')
    executable(bindir / "skopeo", 'printf "%s\n" "$@" > "$CAPTURED"\n')
    env.update(PATH=f"{bindir}:{os.environ['PATH']}", CAPTURED=str(captured))
    result = subprocess.run(["bash", "-c", command], env=env, text=True, capture_output=True)
    assert result.returncode == 0, result.stderr
    assert not marker.exists()
    assert "docker://" + malicious + "/openshell-gateway:latest" in captured.read_text().splitlines()
