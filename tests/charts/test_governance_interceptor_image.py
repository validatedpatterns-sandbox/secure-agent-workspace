"""GitHub and OpenShift share the interceptor recipe and admission patches."""

import re
import shutil
import subprocess
import tomllib
from pathlib import Path

import pytest
from helm_cache import run_helm
import yaml

ROOT = Path(__file__).resolve().parents[2]
CHART = ROOT / "image-builder-charts" / "helm" / "governance-interceptor-image"
DOCKERFILE = CHART / "files/Dockerfile"
HELM = shutil.which("helm")

EXTENSION = CHART / "files/saw-extension"
PATCH_LINES = [
    'COPY saw-extension/driver_config.rs src/saw_driver_config.rs',
    'COPY saw-extension/integration.patch /tmp/saw-integration.patch',
    'git -C /build apply --check --directory="${CONTEXT_DIR}"',
]


def inline_dockerfile():
    out = run_helm([HELM, "template", "img", str(CHART)],
                         capture_output=True, text=True, check=True).stdout
    bc = next(d for d in yaml.safe_load_all(out) if d and d["kind"] == "BuildConfig")
    return bc["spec"]["source"]["dockerfile"]


@pytest.mark.skipif(not HELM, reason="helm is not installed")
@pytest.mark.parametrize("enabled", [False, True])
def test_gitops_build_trigger_is_explicit_opt_in(enabled):
    out = run_helm([HELM, "template", "img", str(CHART), "--set",
                    f"build.configChangeTrigger={str(enabled).lower()}"],
                   capture_output=True, text=True, check=True).stdout
    bc = next(d for d in yaml.safe_load_all(out) if d and d["kind"] == "BuildConfig")
    assert bc["spec"]["triggers"] == ([{"type": "ConfigChange"}] if enabled else [])


@pytest.mark.ci_external
@pytest.mark.parametrize("line", PATCH_LINES)
def test_dockerfile_carries_every_source_patch(line):
    assert line in DOCKERFILE.read_text()


@pytest.mark.ci_external
@pytest.mark.skipif(not HELM, reason="helm is not installed")
@pytest.mark.parametrize("line", PATCH_LINES)
def test_buildconfig_carries_every_source_patch(line):
    assert line in inline_dockerfile()


@pytest.mark.ci_external
def test_the_guard_runs_before_the_build():
    """A patch appended after `cargo build` would never reach the binary."""
    text = DOCKERFILE.read_text()
    assert text.index("COPY saw-extension/driver_config.rs") < text.index("RUN cargo test")


@pytest.mark.ci_external
def test_the_guard_admin_role_is_the_role_the_saw_gateways_grant():
    """The guard's OIDC admin role must match the VM installer configuration."""
    values = yaml.safe_load((ROOT / "charts" / "openshell-saw" / "values.yaml").read_text())
    role = values["oidc"]["adminRole"]
    assert f'const SAW_ADMIN_ROLE: &str = "{role}";' in (EXTENSION / "driver_config.rs").read_text()
    installer = (ROOT / "charts" / "openshell-saw" / "files" / "installer" / "apply_bom.py").read_text()
    assert f'ADMIN_CERT_SUBJECT = "/O=openshell/OU={role}/CN=saw-installer"' in installer


def test_kubernetes_gateway_uses_mtls_operator_authority():
    config = (ROOT / "charts" / "openshell-saw-kubernetes" / "templates" / "gateway-config.yaml").read_text()
    sessions = (ROOT / "kubernetes-runtime" / "saw_kubernetes" / "admin_session.py").read_text()
    assert "operator_enabled = true" in config
    assert "enabled = false" in config
    assert 'OPERATOR_SUBJECT = "/O=openshell/OU=operator/CN=saw-installer"' in sessions


@pytest.mark.ci_external
def test_openshift_builder_check_runs_in_every_platform_build():
    workflow = yaml.safe_load((ROOT / ".github/workflows/build-governance-interceptor.yml").read_text())
    names = [s.get("name") for s in workflow["jobs"]["build"]["steps"]]
    assert "Render OpenShift builder Dockerfile" in names
    assert "Compile and test OpenShift interceptor builder" in names
    merge_uses = [s["uses"] for s in workflow["jobs"]["merge"]["steps"] if "uses" in s]
    assert merge_uses == ["actions/checkout@v4", "./.github/actions/merge-image"]


@pytest.mark.ci_external
@pytest.mark.skipif(not HELM, reason="helm is not installed")
def test_gateway_allows_driver_guard_without_noninterceptable_template_rpc():
    out = run_helm(
        [HELM, "template", "guard-test", str(ROOT / "charts/openshell-saw"),
         "-f", str(ROOT / "tests/fixtures/saw-network-topology.yaml"),
         "-f", str(ROOT / "tests/fixtures/credential-proxy-values.yaml"),
         "--set", "global.clusterDomain=example.test"],
        capture_output=True, text=True, check=True).stdout
    config = next(d["data"]["gateway.toml"] for d in yaml.safe_load_all(out)
                  if d and "gateway.toml" in d.get("data", {}))
    gateway = tomllib.loads(config)["openshell"]["gateway"]
    governance = next(i for i in gateway["interceptors"] if i["name"] == "governance")
    assert governance["binding_policy"] == "allowlist"
    bindings = {b["rpc"]: b["phases"] for b in governance["bindings"]}
    assert "validate" in bindings["openshell.v1.OpenShell/CreateSandbox"]
    assert "openshell.v1.OpenShell/CreateSandboxTemplate" not in bindings


def appended_rust(text):
    # Dockerfile references the module; OpenShift mounts the same files as context.
    assert "COPY saw-extension/driver_config.rs src/saw_driver_config.rs" in text
    return "mod saw_driver_config {\n" + (EXTENSION / "driver_config.rs").read_text() + "\n}\n"


def test_openshift_build_context_contains_exact_extension_sources():
    rendered = run_helm([HELM, "template", "img", str(CHART)],
                        capture_output=True, text=True, check=True).stdout
    docs = [d for d in yaml.safe_load_all(rendered) if d]
    config, = [d for d in docs if d["kind"] == "ConfigMap"]
    build, = [d for d in docs if d["kind"] == "BuildConfig"]
    assert config["data"] == {p.name: p.read_text() for p in EXTENSION.iterdir()}
    assert build["spec"]["source"]["configMaps"] == [
        {"configMap": {"name": config["metadata"]["name"]}, "destinationDir": "saw-extension"}]
    assert "saw_driver_config::validate_sandbox_driver_config" in config["data"]["integration.patch"]


@pytest.mark.parametrize("builder", ["dockerfile", "buildconfig"])
def test_exact_embedded_guard_behavior(builder, tmp_path):
    if not shutil.which("cargo"):
        pytest.skip("cargo is required to execute the embedded Rust guard tests")
    if builder == "buildconfig" and not HELM:
        pytest.skip("helm is required to render the BuildConfig")
    text = DOCKERFILE.read_text() if builder == "dockerfile" else inline_dockerfile()
    guard = appended_rust(text)
    (tmp_path / "src").mkdir()
    (tmp_path / "Cargo.toml").write_text('[package]\nname="guard-test"\nversion="0.1.0"\nedition="2021"\n[dependencies]\nserde_json="1"\n')
    (tmp_path / "src/lib.rs").write_text(
        "use std::collections::HashMap;\nuse serde_json::Value;\n"
        "struct InterceptorResult { allowed: bool }\n"
        "fn allow() -> InterceptorResult { InterceptorResult { allowed: true } }\n"
        "fn deny(_: &str) -> InterceptorResult { InterceptorResult { allowed: false } }\n"
        + guard)
    result = subprocess.run(["cargo", "test", "--offline", "--manifest-path", str(tmp_path / "Cargo.toml")],
                            capture_output=True, text=True)
    if result.returncode and ("no matching package named" in result.stderr
                              or "attempting to make an HTTP request, but --offline was specified" in result.stderr):
        pytest.skip("serde_json dependencies are not cached; full image builders execute these tests in CI")
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.ci_external
def test_builder_pins_and_runs_embedded_tests():
    values = yaml.safe_load((CHART / "values.yaml").read_text())
    assert values["source"]["git"]["ref"] == "v0.1.10"
    assert "ARG OPENSHELL_REF=v0.1.10" in DOCKERFILE.read_text()
    texts = [DOCKERFILE.read_text()]
    if HELM:
        texts.append(inline_dockerfile())
    for text in texts:
        assert "mod agent_driver_tests {" in appended_rust(text)
        assert "cargo test --locked --release --target-dir /out agent_driver_tests" in text
        assert "cargo build --locked --release --target-dir /out" in text


@pytest.mark.ci_external
def test_pr_builds_are_unauthenticated_and_check_pin():
    action = yaml.safe_load((ROOT / ".github/actions/build-push-image/action.yml").read_text())
    steps = action["runs"]["steps"]
    login = next(step for step in steps if step.get("uses", "").startswith("docker/login-action"))
    build = next(step for step in steps if step.get("uses", "").startswith("docker/build-push-action"))
    assert login["if"] == build["with"]["push"]
    workflow = (ROOT / ".github/workflows/build-governance-interceptor.yml").read_text()
    assert "test \"$REF\" = \"$DEFAULT_REF\"" in workflow
    assert ".github/workflows/build-governance-interceptor.yml" in workflow
    assert ".github/actions/build-push-image/**" in workflow
    assert "file: ${{ runner.temp }}/governance-build.Dockerfile" in workflow
    assert "target: builder" in workflow
    assert "push: false" in workflow


@pytest.mark.ci_external
@pytest.mark.skipif(not HELM, reason="helm is not installed")
def test_both_builds_share_recipe_with_configurable_inputs():
    workflow = yaml.safe_load((ROOT / ".github/workflows/build-governance-interceptor.yml").read_text())
    action = next(s for s in workflow["jobs"]["build"]["steps"]
                  if s.get("uses") == "./.github/actions/build-push-image")
    assert ROOT / action["with"]["dockerfile"] == DOCKERFILE
    rendered = subprocess.check_output([HELM, "template", "image", str(CHART),
        "--set", "source.git.uri=https://example.test/OpenShell.git", "--set", "source.git.ref=abc123",
        "--set", "build.builderImage=rust:test", "--set", "build.runtimeImage=ubi:test",
        "--set", "build.contextDir=examples/test"], text=True)
    build = next(d for d in yaml.safe_load_all(rendered) if d and d["kind"] == "BuildConfig")
    assert build["spec"]["source"]["dockerfile"].rstrip() == DOCKERFILE.read_text().rstrip()
    args = {a["name"]: a["value"] for a in build["spec"]["strategy"]["dockerStrategy"]["buildArgs"]}
    assert args == {"OPENSHELL_URI": "https://example.test/OpenShell.git", "OPENSHELL_REF": "abc123",
        "BUILDER_IMAGE": "rust:test", "RUNTIME_IMAGE": "ubi:test", "CONTEXT_DIR": "examples/test"}


@pytest.mark.ci_external
def test_shared_recipe_preserves_both_runtime_variants():
    values = yaml.safe_load((CHART / "values.yaml").read_text())
    assert values["build"]["runtimeImage"] == "registry.access.redhat.com/ubi9-micro:latest"
    assert values["build"]["ghcrRuntimeImage"] == "debian-runtime"
    text = DOCKERFILE.read_text()
    assert "debian:bookworm-slim AS debian-runtime" in text
    assert "apt-get install -y ca-certificates" in text
    assert "FROM ${RUNTIME_IMAGE}\nCOPY --from=builder" in text
    assert "--platform=linux/amd64" not in text


@pytest.mark.ci_external
@pytest.mark.skipif(not HELM, reason="helm is not installed")
def test_default_build_output_is_internal_and_push_requires_explicit_destination():
    rendered = subprocess.check_output([HELM, "template", "image", str(CHART)], text=True)
    build = next(d for d in yaml.safe_load_all(rendered) if d and d["kind"] == "BuildConfig")
    assert build["spec"]["output"]["to"] == {"kind": "ImageStreamTag", "name": "governance-interceptor:v0.1.10"}
    assert "pushSecret" not in build["spec"]["output"]
    rendered = subprocess.check_output([HELM, "template", "image", str(CHART),
        "--set", "output.imageStreamTag=", "--set", "output.externalImage=ghcr.io/example/governance-interceptor:v0.1.6"], text=True)
    build = next(d for d in yaml.safe_load_all(rendered) if d and d["kind"] == "BuildConfig")
    assert build["spec"]["output"]["to"]["name"] == "ghcr.io/example/governance-interceptor:v0.1.6"


@pytest.mark.parametrize("filename", ["build-governance-interceptor.yml", "build-kubernetes-runtime.yml",
                                      "build-openclaw-image.yml", "build-openshell-sandbox-carry.yml"])
def test_pr_image_jobs_cannot_publish(filename):
    workflow = yaml.safe_load((ROOT / ".github/workflows" / filename).read_text())
    assert workflow[True]["push"]["branches"] == ["main"]
    assert workflow["permissions"] == {"contents": "read"}
    jobs = workflow["jobs"]
    assert "permissions" not in jobs["build"]
    assert workflow[True]["workflow_dispatch"]["inputs"]["publish"]["default"] is False
    assert jobs["build"]["if"] == ("github.event_name == 'pull_request' || "
                                   "(github.event_name == 'workflow_dispatch' && !inputs.publish)")
    assert jobs["publish"]["if"] == ("(github.event_name == 'push' && github.ref == 'refs/heads/main') || "
                                     "(github.event_name == 'workflow_dispatch' && inputs.publish)")
    for job in ("publish", "merge"):
        assert jobs[job]["permissions"] == {"contents": "read", "packages": "write"}
    assert jobs["merge"]["needs"] == "publish"
    assert "if" not in jobs["merge"]  # Default success() requires publish to have run.
    assert jobs["build"]["steps"] == jobs["publish"]["steps"]
    image = next(s for s in jobs["build"]["steps"] if s.get("uses") == "./.github/actions/build-push-image")
    assert image["with"]["publish"] == "${{ github.job == 'publish' && 'true' || 'false' }}"
    assert image["with"]["registry_token"] == "${{ github.job == 'publish' && secrets.GITHUB_TOKEN || '' }}"


@pytest.mark.parametrize(("publish", "expected"), [("false", "false"), ("true", "true"), ("", "true")])
def test_manual_main_build_respects_explicit_publish(tmp_path, publish, expected):
    action = yaml.safe_load((ROOT / ".github/actions/build-push-image/action.yml").read_text())
    meta = next(step for step in action["runs"]["steps"] if step.get("id") == "meta")
    output = tmp_path / "outputs"
    subprocess.run(["bash", "-eu", "-c", meta["run"]], check=True, env={
        "EVENT": "workflow_dispatch", "REF": "refs/heads/main", "PUBLISH": publish,
        "OWNER": "example", "IMAGE": "test", "SHA": "abc123", "EXTRA_TAG": "",
        "GITHUB_OUTPUT": str(output),
    })
    assert f"publish={expected}" in output.read_text().splitlines()


def test_a_branch_publish_never_moves_shared_tags():
    """Manual branch publishes are addressed by commit; :latest and the
    OpenShell release tag move only from main."""
    for action in ("build-push-image", "merge-image"):
        text = (ROOT / ".github/actions" / action / "action.yml").read_text()
        main_block = text[text.index('if [ "$REF" = refs/heads/main ]'):]
        assert ":latest" in main_block and "EXTRA_TAG" in main_block
        before = text[:text.index('if [ "$REF" = refs/heads/main ]')]
        assert ":latest" not in before.split("tags")[-1]


def test_shipped_image_pins_use_project_or_upstream_registry():
    unexpected = []
    for path in [*(ROOT / "charts").rglob("values*.yaml"), *(ROOT / "overrides").glob("*.yaml")]:
        for owner, image in re.findall(r"ghcr\.io/([a-z0-9-]+)/([a-z0-9-]+)@sha256:", path.read_text()):
            if owner not in {"validatedpatterns-sandbox", "openclaw", "nvidia"}:
                unexpected.append(f"{path.relative_to(ROOT)}: ghcr.io/{owner}/{image}")
    assert not unexpected, sorted(unexpected)
