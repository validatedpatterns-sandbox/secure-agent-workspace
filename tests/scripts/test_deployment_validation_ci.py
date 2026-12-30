import subprocess
"""Checks for the offline parts of deployment validation."""

import json
import io
import sys
import shutil
from pathlib import Path
from types import SimpleNamespace
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from scripts.ci import deployment_validation as dv
from scripts.ci.vendor_crd_schemas import validation_only


@pytest.mark.skipif(not shutil.which("helm"), reason="Helm is required")
def test_enabled_chart_graph_renders_every_component(tmp_path):
    result = dv.Validation()
    dv.render_charts(result, tmp_path)
    assert result.errors == []
    for chart in dv.charts():
        name = chart.parent.relative_to(dv.ROOT).as_posix().replace("/", "_")
        outputs = (list(tmp_path.glob(f"{name}-*.yaml"))
                   if chart.parent.name in dv.WORKSPACE_COMPONENT_CHARTS else [tmp_path / f"{name}.yaml"])
        assert outputs, chart
        for output in outputs:
            assert any(isinstance(item, dict) and item.get("kind")
                       for item in dv.yaml.safe_load_all(output.read_text())), output
    installer = (tmp_path / "charts_saw-installer.yaml").read_text()
    assert "https://example.invalid/repo.git" in installer
    assert dv.head_sha(dv.ROOT) in installer
    users = list(dv.yaml.safe_load_all((tmp_path / "charts_saw-users.yaml").read_text()))
    modes = {item["metadata"]["name"]: item["metadata"]["labels"]["saw.redhat.com/workspace-mode"] for item in users
             if item and item["kind"] == "Namespace" and "saw.redhat.com/workspace-mode" in item["metadata"]["labels"]}
    assert modes == {"saw-cicontainer": "container", "saw-cikata": "kata"}
    gateway_sources = {item["metadata"]["name"]: item["spec"]["source"] for item in users
                       if item and item["kind"] == "Application"
                       and item["metadata"]["name"] in {f"{namespace}-gateway" for namespace in modes}}
    for namespace, mode in modes.items():
        workspaces = tmp_path / f"charts_saw-container-workspace-{namespace}-inputs.json"
        assert json.loads(workspaces.read_text())["workspace"]["mode"] == mode
        source = gateway_sources[f"{namespace}-gateway"]
        assert source["repoURL"] == "oci://quay.io/ai-openshell/charts/openshell"
        assert source["targetRevision"].startswith("sha256:")
        assert source["path"] == "."


def test_vendored_schemas_have_no_upstream_sample_data():
    source = {"properties": {"password": {"type": "string", "example": "sample"}},
              "description": "sample", "default": "sample"}
    assert validation_only(source) == {"properties": {"password": {"type": "string"}}}
    for path in (dv.ROOT / "scripts/ci/schemas").glob("*/*.json"):
        document = json.loads(path.read_text(encoding="utf-8"))
        assert document == validation_only(document), path


def test_vendored_crd_schema_names_match_kubeconform_lookup():
    expected = (
        ("kataconfiguration.openshift.io", "kataconfig_v1.json"),
        ("rhdh.redhat.com", "backstage_v1alpha5.json"),
        ("hco.kubevirt.io", "hyperconverged_v1beta1.json"),
        ("tekton.dev", "pipeline_v1.json"),
        ("tekton.dev", "task_v1.json"),
        ("apiextensions.k8s.io", "customresourcedefinition_v1.json"),
        ("nfd.openshift.io", "nodefeaturediscovery_v1.json"),
        ("nfd.openshift.io", "nodefeaturerule_v1alpha1.json"),
        ("deviceplugin.intel.com", "sgxdeviceplugin_v1.json"),
        ("trustedservices.intel.com", "tdxquotegenerationservice_v1.json"),
    )
    for group, filename in expected:
        assert (dv.ROOT / "scripts/ci/schemas" / group / filename).is_file()


def test_dependency_discovery_reports_source_and_value_path():
    refs = dv.collect_references()
    assert any(
        item.source == "charts/openshell-saw/values.yaml"
        and item.path == "bom.spec.openshell.gateway.image"
        and item.kind == "image"
        for item in refs
    )
    assert any(
        item.source == "image-builder-charts/helm/nemoclaw-imagestream/values.yaml"
        and item.path == "source.git.ref"
        and item.kind == "git"
        for item in refs
    )
    upstream_images = {item.path: item.value for item in refs
                       if item.kind == "image" and item.source == "charts/saw-users/files/openshell-gateway-values.yaml"}
    assert upstream_images["gateway.image"].startswith("quay.io/opendatahub/odh-openshell-gateway@sha256:")
    assert upstream_images["supervisor.image"].startswith("quay.io/opendatahub/odh-openshell-supervisor@sha256:")
    assert any(item.path == "certgenImage" and item.value == upstream_images["gateway.image"] for item in refs)
    assert dv.is_own_image("ghcr.io/validatedpatterns-sandbox/nemoclaw-sandbox:latest")
    assert dv.is_own_image("ghcr.io/validatedpatterns-sandbox/saw-credential-proxy:latest")
    assert dv.is_own_image("ghcr.io/validatedpatterns-sandbox/saw-opencode:latest")
    assert str(dv.ROOT / "tests/fixtures/credential-proxy-values.yaml") not in dv.chart_args(
        dv.ROOT / "charts/openshell-saw")
    assert not dv.is_own_image("quay.io/opendatahub/odh-openshell-gateway:v0.1.2")
    legacy_host = "ghcr.io/" + "mkhaas"
    tracked_sources = ("charts", "scripts", "docs", "Makefile-quickstart", "values-secret.yaml.template")
    result = subprocess.run(["git", "grep", "-n", "-F", legacy_host, "--", *tracked_sources],
                            cwd=dv.ROOT, capture_output=True, text=True)
    assert result.returncode == 1, result.stdout or result.stderr


def test_bom_mismatch_fails_with_value_path(monkeypatch):
    original = dv.read_yaml

    def changed(path):
        data = original(path)
        if path.name == "values.yaml" and path.parent.name == "openshell-gateway-image":
            data["openshell"]["gatewayImage"] = "quay.io/example/gateway:v9"
        return data

    monkeypatch.setattr(dv, "read_yaml", changed)
    result = dv.Validation()
    dv.check_bom(result)
    assert any("openshell.gatewayImage" in item for item in result.errors)


def test_missing_schema_and_skipped_resource_fail(monkeypatch, tmp_path):
    (tmp_path / "sample.yaml").write_text("apiVersion: example/v1\nkind: Example\n")
    report = {
        "resources": [
            {"filename": "sample.yaml", "kind": "Example", "status": "ERROR",
             "msg": "could not find schema for Example"}
        ],
        "summary": {"valid": 0, "invalid": 0, "errors": 1, "skipped": 1},
    }
    monkeypatch.setattr(
        dv.subprocess, "run",
        lambda *args, **kwargs: SimpleNamespace(returncode=1, stdout=json.dumps(report), stderr=""),
    )
    result = dv.Validation()
    dv.validate_schemas(result, tmp_path)
    assert any("could not find schema" in item for item in result.errors)
    assert any("skipped" in item for item in result.errors)


def test_failed_external_dependency_never_passes(monkeypatch):
    refs = [
        dv.Reference("image", "quay.io/example/missing:1", "one.yaml", "image"),
        dv.Reference("git", "https://github.com/example/missing.git#v1", "two.yaml", "source.git.ref"),
        dv.Reference("package", "https://registry.npmjs.org/missing/-/missing-1.tgz",
                     "package-lock.json", "packages.node_modules/missing.resolved"),
    ]
    monkeypatch.setattr(dv, "collect_references", lambda _output_dir=None: refs)
    monkeypatch.setattr(dv, "package_references", lambda: [])

    def fail(_):
        raise RuntimeError("not found")

    monkeypatch.setattr(dv, "check_reference", fail)
    result = dv.Validation()
    dv.check_dependencies(result)
    assert len(result.errors) == 3
    assert all("not found" in item for item in result.errors)


def test_rendered_build_args_resolve_dockerfile_image(tmp_path):
    path = tmp_path / "image-builder-charts_helm_example.yaml"
    path.write_text("""apiVersion: build.openshift.io/v1
kind: BuildConfig
metadata:
  name: example
spec:
  source:
    dockerfile: 'FROM ${NODE_IMAGE} AS build'
  strategy:
    dockerStrategy:
      buildArgs:
        - name: NODE_IMAGE
          value: docker.io/library/node:22-slim
""")
    refs = dv.collect_references(tmp_path)
    assert any(ref.kind == "image" and ref.value == "docker.io/library/node:22-slim"
               and ref.path == "BuildConfig.example.dockerfile.line 1" for ref in refs)


def test_redhat_catalog_verifies_login_only_tag(monkeypatch):
    urls = []

    def fake_open(request, **_kwargs):
        urls.append(request.full_url)
        return io.BytesIO(b'{"data":[{"_id":"test"}]}')

    monkeypatch.setattr(dv.urllib.request, "urlopen", fake_open)
    dv.check_reference(dv.Reference("image", "registry.redhat.io/rhel9/postgresql-16:latest",
                                    "values.yaml", "postgres.image"))
    assert urls == ["https://catalog.redhat.com/api/containers/v1/repositories/"
                    "registry/registry.access.redhat.com/repository/"
                    "rhel9/postgresql-16/tag/latest"]


def test_skopeo_uses_digest_without_tag(monkeypatch):
    commands = []

    def fake_run(command, **_kwargs):
        commands.append(command)
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(dv.subprocess, "run", fake_run)
    digest = "sha256:" + "a" * 64
    dv.check_reference(dv.Reference("image", f"docker.io/library/node:24@{digest}",
                                    "values.yaml", "image"))
    assert commands == [["skopeo", "inspect", "--raw",
                         f"docker://docker.io/library/node@{digest}"]]
