import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from scripts.ci import check_upstream_openshell as check


@pytest.fixture
def package(monkeypatch, tmp_path):
    chart = tmp_path / "openshell-0.1.12.tgz"
    contents = b"synthetic package"
    chart.write_bytes(contents)
    monkeypatch.setattr(check, "PACKAGE_DIGEST", "sha256:" + hashlib.sha256(contents).hexdigest())
    return chart


def test_offline_package_mismatch_stops_before_render(monkeypatch, capsys, package):
    package.write_bytes(b"changed package")
    monkeypatch.setattr(check.subprocess, "run", lambda *args, **kwargs: pytest.fail("Helm called"))

    assert check.main(["--chart", str(package)]) == 1
    assert "package digest" in capsys.readouterr().err


def test_manifest_pin_covers_both_oci_bytes_and_layer(monkeypatch):
    manifest = json.dumps({"schemaVersion": 2, "layers": [{
        "mediaType": check.CHART_LAYER_MEDIA_TYPE,
        "digest": check.PACKAGE_DIGEST,
    }]}).encode()
    monkeypatch.setattr(check, "MANIFEST_DIGEST", "sha256:" + hashlib.sha256(manifest).hexdigest())

    check.verify_manifest(manifest)
    with pytest.raises(check.CheckError, match="manifest digest"):
        check.verify_manifest(manifest + b"\n")

    monkeypatch.setattr(check, "PACKAGE_DIGEST", "sha256:" + "0" * 64)
    with pytest.raises(check.CheckError, match="package layer"):
        check.verify_manifest(manifest)


def test_native_oci_rejects_additional_manifest_layers(monkeypatch):
    manifest = json.dumps({"schemaVersion": 2, "layers": [
        {"mediaType": check.CHART_LAYER_MEDIA_TYPE, "digest": check.PACKAGE_DIGEST},
        {"mediaType": "application/vnd.cncf.helm.chart.provenance.v1.prov",
         "digest": "sha256:" + "0" * 64},
    ]}).encode()
    monkeypatch.setattr(check, "MANIFEST_DIGEST", "sha256:" + hashlib.sha256(manifest).hexdigest())

    with pytest.raises(check.CheckError, match="single pinned Helm package layer"):
        check.verify_manifest(manifest)


def test_online_check_verifies_tag_and_stages_package(monkeypatch, package, tmp_path):
    calls = []
    scratch = tmp_path / "output"
    scratch.mkdir()
    monkeypatch.setattr(check, "fetch_manifest", lambda: b"sample")
    monkeypatch.setattr(check, "verify_manifest", calls.append)

    def run(args, **kwargs):
        calls.append(args[:3])
        (scratch / package.name).write_bytes(package.read_bytes())
        return subprocess.CompletedProcess(args, 0)

    monkeypatch.setattr(check.subprocess, "run", run)
    chart = check.stage_chart(None, scratch)
    assert chart.read_bytes() == package.read_bytes()
    assert calls == [b"sample", ["helm", "pull", check.CHART_OCI]]


def test_offline_render_passes_findings_without_exposing_secret(monkeypatch, capsys, package, tmp_path):
    report = tmp_path / "report.json"
    values = tmp_path / "values.yaml"
    values.write_text("server:\n  extraEnv: [{name: EXTRA_SETTING, value: public}]\n")

    def run(args, **kwargs):
        assert args[:2] == ["helm", "template"]
        assert args[args.index("--namespace") + 1] == "saw-test"
        overlay = json.loads(Path(args[-1]).read_text())
        if Path(args[3]) == check.COMPANION_CHART:
            assert args[2] == "saw-test"
            assert overlay == {"gatewayRelease": "saw-test-gateway", "routeHost": ""}
            return subprocess.CompletedProcess(args, 0, stdout="kind: Certificate\n")
        assert args[2] == "saw-test-gateway"
        assert args[args.index("--api-versions") + 1] == "agents.x-k8s.io/v1beta1/Sandbox"
        assert overlay["fullnameOverride"] == "saw-test-gateway"
        assert overlay["server"]["defaultRuntimeClassName"] == "saw-kata"
        env = {entry["name"]: entry["value"] for entry in overlay["server"]["extraEnv"]}
        assert env["EXTRA_SETTING"] == "public"
        assert env["OPENSHELL_ATTACH_REQUEST_TIMEOUT_SECONDS"] == "900"
        return subprocess.CompletedProcess(args, 0, stdout="""\
kind: ConfigMap
data:
  gateway.toml: |
    [openshell]
    version = 2
---
kind: Secret
data:
  token: do-not-print-this
""")

    def check_render(documents, *, release, namespace, mode, require_companion):
        assert require_companion is True
        assert [document["kind"] for document in documents] == ["ConfigMap", "Secret", "Certificate"]
        assert (release, namespace, mode) == ("saw-test-gateway", "saw-test", "kata")
        return ["Pilot is blocked by the test finding."]

    monkeypatch.setattr(check.subprocess, "run", run)
    monkeypatch.setattr(check, "check_render", check_render)

    assert check.main([
        "--chart", str(package), "--mode", "kata", "--namespace", "saw-test",
        "--release", "saw-test-gateway", "--values", str(values), "--report", str(report),
    ]) == 1
    output = capsys.readouterr()
    assert "Pilot is blocked" in output.err
    assert "do-not-print-this" not in output.out + output.err + report.read_text()
    assert json.loads(report.read_text())["findings"] == ["Pilot is blocked by the test finding."]


@pytest.mark.parametrize(("status", "rendered", "message"), [
    (1, "", "Helm template failed"),
    (0, "kind: [malformed-do-not-disclose", "invalid YAML"),
    (0, 'kind: ConfigMap\ndata: {gateway.toml: "malformed-do-not-disclose"}', "invalid gateway.toml"),
])
def test_render_failure_diagnostics_are_safe(monkeypatch, capsys, package, tmp_path,
                                             status, rendered, message):
    values = tmp_path / "values.yaml"
    values.write_text("{}\n")
    monkeypatch.setattr(check.subprocess, "run", lambda args, **kwargs: subprocess.CompletedProcess(
        args, status, stdout=rendered, stderr="malformed-do-not-disclose"
    ))

    assert check.main(["--chart", str(package), "--values", str(values)]) == 1
    output = capsys.readouterr()
    assert message in output.err
    assert "malformed-do-not-disclose" not in output.out + output.err


@pytest.mark.parametrize("interceptors", [
    '["do-not-disclose-this-interceptor"]',
    '[{name = "governance", bindings = [{rpc = ["do-not-disclose-this-interceptor"]}]}]',
])
def test_invalid_contract_shape_cannot_expose_rendered_values(monkeypatch, capsys, package,
                                                              tmp_path, interceptors):
    report = tmp_path / "report.json"
    values = tmp_path / "values.yaml"
    values.write_text("{}\n")
    rendered = """\
kind: ConfigMap
metadata: {name: gateway-config}
data:
  gateway.toml: |
    [openshell]
    version = 2
    [openshell.gateway]
    interceptors = INTERCEPTOR_VALUES
---
kind: StatefulSet
metadata: {name: saw-pilot-gateway}
spec:
  template:
    spec:
      containers:
      - name: openshell-gateway
        volumeMounts:
        - {name: config, mountPath: /etc/openshell/gateway.toml, subPath: gateway.toml, readOnly: true}
      volumes:
      - {name: config, configMap: {name: gateway-config}}
""".replace("INTERCEPTOR_VALUES", interceptors)
    monkeypatch.setattr(check.subprocess, "run", lambda args, **kwargs: subprocess.CompletedProcess(
        args, 0, stdout=rendered
    ))

    assert check.main(["--chart", str(package), "--values", str(values), "--report", str(report)]) == 1
    output = capsys.readouterr()
    findings = json.loads(report.read_text())["findings"]
    assert findings
    assert all(finding in output.err for finding in findings)
    assert "Traceback" not in output.err
    assert "do-not-disclose-this-interceptor" not in output.out + output.err + report.read_text()
