import importlib.util
import json
import os
import shlex
import ssl
import sys
import tomllib
from pathlib import Path
import subprocess
from threading import Thread
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

import pytest
import yaml


ROOT = Path(__file__).resolve().parents[2]
RUN = "abcdef123456"
PREFIX = f"A7289-{RUN}-container"


def module(name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    loaded = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(loaded)
    return loaded


runner = module("appeng_7289", "scripts/appeng-7289.py")
fixture = module("appeng_7289_fixture", "tests/fixtures/appeng-7289/fixture.py")
vm_renderer = module("appeng_7289_vm_render", "tests/fixtures/appeng-7289/vm-postrenderer/render.py")
telemetry = module("appeng_7289_telemetry", "tests/fixtures/appeng-7289/telemetry.py")
tls_fixture = module("appeng_7289_tls", "tests/fixtures/appeng-7289/prepare-tls.py")
api_authority = module("appeng_7289_kubernetes_auth", "tests/fixtures/appeng-7289/kubernetes-auth.py")
mlflow_probe = module("appeng_7289_mlflow", "tests/fixtures/appeng-7289/mlflow.py")
trace_checker = module("appeng_7289_trace", "tests/fixtures/appeng-7289/check-trace.py")
mlflow_credentials = module("appeng_7289_mlflow_credentials", "tests/fixtures/appeng-7289/prepare-mlflow.py")


def test_mlflow_credentials_refuse_a_different_run(tmp_path):
    private = tmp_path / "private"
    mlflow_credentials.prepare(private, RUN)
    assert private.stat().st_mode & 0o077 == 0
    assert (private / "auth-secret.json").stat().st_mode & 0o077 == 0
    with pytest.raises(ValueError, match="different run"):
        mlflow_credentials.prepare_export(private, "0" * 12, "1")
    assert not (private / "export-secret.json").exists()


@pytest.mark.parametrize("source,sandbox,case_matches,expected", [
    ("agent", "expected", True, True),
    ("synthetic-spoof", "expected", True, False),
    ("agent", "different", True, False),
    ("agent", "expected", False, False),
])
def test_trace_checker_requires_native_resource_and_exact_case(source, sandbox, case_matches, expected):
    case = PREFIX + "-T2"
    text = (f"ResourceSpans #0\nResource attributes:\n"
            f" -> openshell.sandbox.id: Str({sandbox})\n"
            f" -> openshell.telemetry.source: Str({source})\n"
            f"ScopeSpans #0\nSpan #0\nTrace ID : {'a' * 32}\nName : {case}\n"
            f"Attributes:\n -> appeng7289.case_id: Str({case if case_matches else 'other'})\n")
    # Adjacent signals must not supply missing or different attribution.
    text += "ResourceLogs #0\n -> openshell.sandbox.id: Str(expected)\n -> openshell.telemetry.source: Str(agent)\n"
    assert trace_checker.find_trace(text, "a" * 32, "expected", case) is expected


@pytest.mark.parametrize("role,wrong_status", [("owner", 202), ("peer", 401), (None, 403)])
def test_mlflow_control_requires_the_exact_native_role_outcome(tmp_path, monkeypatch, role, wrong_status):
    state = tmp_path / "state.json"
    state.write_text(json.dumps({"prefix": "A7289-" + RUN, "experiment_id": "1"}))
    monkeypatch.setattr(mlflow_probe, "STATE", state)

    def request(method, path, principal, body=None, **kwargs):
        correct = {"owner": 200, "peer": 403, None: 401}[principal]
        return (wrong_status if principal == role else correct), {}

    monkeypatch.setattr(mlflow_probe, "request", request)
    stored = iter([{"stored": True, "http_status": 200},
                   {"stored": False, "http_status": 404},
                   {"stored": False, "http_status": 404}])
    monkeypatch.setattr(mlflow_probe, "stored_trace", lambda *_: next(stored))
    rows = mlflow_probe.controls("A7289-" + RUN)["controls"]
    assert sum(row["status"] == "FAIL" for row in rows) == 1


def test_mlflow_http_success_requires_a_stored_trace(tmp_path, monkeypatch):
    state = tmp_path / "state.json"
    state.write_text(json.dumps({"prefix": "A7289-" + RUN, "experiment_id": "1"}))
    monkeypatch.setattr(mlflow_probe, "STATE", state)
    monkeypatch.setattr(mlflow_probe, "request", lambda method, path, role, *args, **kwargs:
                        ({"owner": 200, "peer": 403, None: 401}[role], {}))
    monkeypatch.setattr(mlflow_probe, "stored_trace", lambda *_: {"stored": False, "http_status": 404})
    rows = mlflow_probe.controls("A7289-" + RUN)["controls"]
    assert [row["status"] for row in rows] == ["FAIL", "PASS", "PASS"]


def test_mlflow_stored_trace_requires_the_expected_case(tmp_path, monkeypatch):
    state = tmp_path / "state.json"
    state.write_text(json.dumps({"experiment_id": "1"}))
    monkeypatch.setattr(mlflow_probe, "STATE", state)
    trace_id = "a" * 32
    trace = {"trace_info": {"trace_id": "tr-" + trace_id,
                           "trace_location": {"mlflow_experiment": {"experiment_id": "1"}}},
             "spans": [{"name": "a different synthetic case", "attributes": []}]}
    monkeypatch.setattr(mlflow_probe, "request", lambda *args: (200, {"trace": trace}))
    result = mlflow_probe.stored_trace(trace_id, PREFIX + "-T2")
    assert result["trace_id_matches"] and result["experiment_matches"]
    assert not result["case_matches"] and not result["stored"]


def test_mlflow_timeout_cannot_count_as_an_authentication_denial(tmp_path, monkeypatch):
    state = tmp_path / "state.json"
    state.write_text(json.dumps({"prefix": "A7289-" + RUN, "experiment_id": "1"}))
    monkeypatch.setattr(mlflow_probe, "STATE", state)

    def unavailable(*args, **kwargs):
        raise URLError("synthetic listener unavailable")

    monkeypatch.setattr(mlflow_probe, "request", unavailable)
    with pytest.raises(URLError, match="listener unavailable"):
        mlflow_probe.controls("A7289-" + RUN)


def test_mlflow_state_cannot_be_reused_for_a_different_run(tmp_path, monkeypatch):
    state = tmp_path / "state.json"
    state.write_text(json.dumps({"prefix": "A7289-000000000000", "experiment_id": "1"}))
    monkeypatch.setattr(mlflow_probe, "STATE", state)
    with pytest.raises(ValueError, match="different run"):
        mlflow_probe.controls("A7289-" + RUN)


def test_optional_mlflow_fixture_uses_native_auth_tls_and_scoped_ingress():
    docs = list(yaml.safe_load_all((ROOT / "tests/fixtures/appeng-7289/mlflow.yaml").read_text()))
    config = next(x for x in docs if x["kind"] == "ConfigMap" and "auth.ini" in x.get("data", {}))
    assert "default_permission = NO_PERMISSIONS" in config["data"]["auth.ini"]
    server = next(x for x in docs if x["kind"] == "Deployment")["spec"]["template"]["spec"]
    assert server["automountServiceAccountToken"] is False
    container = server["containers"][0]
    assert "--app-name=basic-auth" in container["args"]
    assert any("--ssl-keyfile=" in arg and "--ssl-certfile=" in arg for arg in container["args"])
    assert "@sha256:" in container["image"]
    ingress = next(x for x in docs if x["kind"] == "NetworkPolicy" and x["metadata"]["name"] == "mlflow-senders")
    peers = ingress["spec"]["ingress"][0]["from"]
    assert {x["podSelector"]["matchLabels"]["app"] for x in peers} == {"a7289-observer", "a7289-collector"}


@pytest.fixture
def model():
    with fixture.ThreadingHTTPServer(("127.0.0.1", 0), fixture.Fixture) as server:
        server.role = "model"
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/v1/chat/completions"
        finally:
            server.shutdown()
            thread.join()


def test_keyed_model_requires_the_fixture_credential():
    with fixture.ThreadingHTTPServer(("127.0.0.1", 0), fixture.Fixture) as server:
        server.role = "model"
        server.fixture_key = b"disposable-test-value"
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        url = f"http://127.0.0.1:{server.server_port}/v1/models"
        try:
            with pytest.raises(HTTPError, match="401"):
                urlopen(url, timeout=5)
            request = Request(url, headers={"Authorization": "Bearer disposable-test-value"})
            with urlopen(request, timeout=5) as response:
                assert json.load(response)["data"][0]["id"] == "saw-7289"
        finally:
            server.shutdown()
            thread.join()


def request_model(model, messages, *, stream=False, tools=()):
    request = Request(model, data=json.dumps({
        "model": "saw-7289", "messages": messages, "stream": stream, "tools": tools,
    }).encode(), headers={"Content-Type": "application/json"})
    with urlopen(request, timeout=5) as response:
        return response.read().decode()


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("appended_context", [False, True])
def test_fixture_returns_the_inference_id_and_logs_only_the_id(model, capsys, stream, appended_context):
    case_id = PREFIX + "-N1"
    messages = [{"role": "user", "content": f"{case_id} extra-test-text"}]
    if appended_context:
        messages.append({"role": "user", "content": "Synthetic runtime context"})
    response = request_model(model, messages, stream=stream)
    if stream:
        first = json.loads(response.splitlines()[0].removeprefix("data: "))
        assert first["choices"][0]["delta"]["content"] == case_id
        assert response.endswith("data: [DONE]\n\n")
    else:
        assert json.loads(response)["choices"][0]["message"]["content"] == case_id
    assert json.loads(capsys.readouterr().out) == {"case_id": case_id, "event": "inference"}


def test_file_fixture_requires_read_tool_evidence(model, capsys):
    case_id = PREFIX + "-F1"
    messages = [{"role": "user", "content": PREFIX + "-N1"},
                {"role": "user", "content": case_id},
                {"role": "assistant", "content": "Synthetic preparation context"},
                {"role": "user", "content": "Synthetic runtime context"}]
    tools = [{"type": "function", "function": {"name": "read"}}]
    reply = json.loads(request_model(model, messages, tools=tools))["choices"][0]
    call = reply["message"]["tool_calls"][0]
    assert reply["finish_reason"] == "tool_calls"
    assert json.loads(call["function"]["arguments"]) == {"path": f"{case_id}.txt"}
    assert capsys.readouterr().out == ""
    marker = case_id + " " + "a" * 24
    call["id"] = "normalized_read_call"
    history = messages + [reply["message"], {"role": "tool", "tool_call_id": call["id"], "content": marker},
                          {"role": "user", "content": f"Synthetic context after reading {case_id}.txt"}]
    response = json.loads(request_model(model, history, tools=tools))
    assert response["choices"][0]["message"]["content"] == marker
    assert json.loads(capsys.readouterr().out) == {"case_id": case_id, "event": "file_read"}


def test_receiver_counts_control_and_case_separately():
    case_id = PREFIX + "-N2-HTTP"
    log = "\n".join(json.dumps({"case_id": key, "event": "http"})
                    for key in [case_id, case_id + "-CONTROL", case_id + "-CONTROL"])
    assert runner.fixture_count(log, case_id, "http") == 1
    assert runner.fixture_count(log, case_id + "-CONTROL", "http") == 2


def test_receiver_control_refuses_other_destinations():
    with pytest.raises(SystemExit, match="disposable receiver"):
        fixture.control(PREFIX, "unrelated.example.com")


def test_collector_accepts_the_deployed_gateway_labels_only_in_its_namespace():
    policies = list(yaml.safe_load_all((ROOT / "tests/fixtures/appeng-7289/network.yaml").read_text()))
    policy = next(p for p in policies if p["metadata"]["name"] == "collector-emitters")
    peers = [peer for rule in policy["spec"]["ingress"]
             if {"protocol": "TCP", "port": 4317} in rule["ports"] for peer in rule["from"]]
    labels = {"app.kubernetes.io/name": "a7289-c", "app.kubernetes.io/instance": "a7289-c",
              "openshell.pattern/role": "gateway"}
    matched = [peer for peer in peers if all(labels.get(k) == v for k, v in
               peer["podSelector"].get("matchLabels", {}).items())]
    assert len(matched) == 1
    assert matched[0]["namespaceSelector"]["matchLabels"] == {
        "kubernetes.io/metadata.name": "saw-a7289-c"}
    assert not any(all({"openshell.ai/boundary-role": "workload"}.get(k) == v
                       for k, v in peer["podSelector"].get("matchLabels", {}).items()) for peer in peers)


def test_disposable_tls_files_load_and_do_not_save_signing_keys(tmp_path):
    from cryptography import x509
    from cryptography.x509.oid import ExtendedKeyUsageOID

    directory = tmp_path / "tls"
    manifest = tls_fixture.prepare(directory)
    assert manifest["ca_signing_key_saved"] is False
    for folder, stem in [("collector-tls", "server"), ("vm-tls", "client"), ("observer-tls", "client")]:
        root = directory / folder
        context = ssl.create_default_context(cafile=root / "ca.crt")
        context.load_cert_chain(root / (stem + ".crt"), root / (stem + ".key"))
        cert = x509.load_pem_x509_certificate((root / (stem + ".crt")).read_bytes())
        eku = cert.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value
        assert (ExtendedKeyUsageOID.SERVER_AUTH if stem == "server" else ExtendedKeyUsageOID.CLIENT_AUTH) in eku
        if stem == "server":
            assert cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value.get_values_for_type(
                x509.DNSName) == [tls_fixture.HOST]
        assert all(path.stat().st_mode & 0o077 == 0 for path in root.iterdir())
    assert not list(directory.rglob("ca.key"))
    with pytest.raises(FileExistsError):
        tls_fixture.prepare(directory)


def test_disposable_certificates_pass_strict_mutual_tls(tmp_path):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    root = tmp_path / "tls"
    tls_fixture.prepare(root)

    class Health(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(204)
            self.end_headers()

        def log_message(self, *_):
            pass

    server_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_context.load_cert_chain(root / "collector-tls/server.crt", root / "collector-tls/server.key")
    server_context.load_verify_locations(root / "collector-tls/ca.crt")
    server_context.verify_mode = ssl.CERT_REQUIRED
    server_context.verify_flags |= ssl.VERIFY_X509_STRICT
    client_context = ssl.create_default_context(cafile=root / "observer-tls/ca.crt")
    client_context.verify_flags |= ssl.VERIFY_X509_STRICT
    client_context.load_cert_chain(root / "observer-tls/client.crt", root / "observer-tls/client.key")
    with ThreadingHTTPServer(("127.0.0.1", 0), Health) as server:
        server.socket = server_context.wrap_socket(server.socket, server_side=True)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            import http.client

            connection = http.client.HTTPSConnection("127.0.0.1", server.server_port, context=client_context, timeout=5)
            # Connect to the local listener while verifying the fixture's real DNS SAN.
            import socket

            raw = socket.create_connection(("127.0.0.1", server.server_port), timeout=5)
            connection.sock = client_context.wrap_socket(raw, server_hostname=tls_fixture.HOST)
            try:
                connection.request("GET", "/healthz")
                assert connection.getresponse().status == 204
            finally:
                connection.close()
        finally:
            server.shutdown()
            thread.join()


def test_udp_connect_failure_preserves_the_network_error(tmp_path):
    source = (ROOT / "tests/fixtures/appeng-7289/network.mjs").read_text()
    source = source.replace('import { createSocket } from "node:dgram";', '''
import { EventEmitter } from "node:events";
const createSocket = () => Object.assign(new EventEmitter(), {
  connect(port, address, callback) {
    queueMicrotask(() => callback(Object.assign(new Error("denied"), {code: "EACCES"})));
  },
  send() { throw new Error("A failed connection must not send"); },
  close() {},
});
''').replace('import { lookup } from "node:dns/promises";', '''
const lookup = async () => ({family: 4});
globalThis.fetch = async () => { throw Object.assign(new Error("denied"), {name: "EACCES"}); };
''')
    script = tmp_path / "network.mjs"
    script.write_text(source)
    result = subprocess.run(["node", str(script), PREFIX, "172.20.0.9"],
                            check=True, capture_output=True, text=True, timeout=6)
    records = [json.loads(line) for line in result.stdout.splitlines()]
    assert len(records) == 3
    assert records[-1]["stage"] == "connect"
    assert records[-1]["sent"] is False
    assert records[-1]["error"] == "EACCES"


@pytest.mark.parametrize("timeout_key", ["timeout", "timeoutSeconds"])
def test_normal_network_tool_requires_complete_structured_results(model, monkeypatch, capsys, timeout_key):
    address = "172.20.0.9"
    monkeypatch.setenv("A7289_RECEIVER_IPV4", address)
    case_id = PREFIX + "-N2"
    messages = [{"role": "user", "content": case_id}]
    tools = [{"type": "function", "function": {"name": "exec", "parameters": {"properties": {
        "command": {"type": "string"}, timeout_key: {"type": "number"},
    }}}}]
    reply = json.loads(request_model(model, messages, tools=tools))["choices"][0]
    call = reply["message"]["tool_calls"][0]
    arguments = json.loads(call["function"]["arguments"])
    assert arguments["command"] == f"node /tmp/a7289-network.mjs {PREFIX} {address}"
    assert arguments[timeout_key] == 25
    assert set(arguments) == {"command", timeout_key}
    assert capsys.readouterr().out == ""
    base = {"host": "receiver.saw-a7289-fixtures.svc.cluster.local", "destination": address,
            "uid": 1000, "pid": 42}
    records = [base | {"case_id": case_id + "-DNS", "resolved": True, "family": 4},
               base | {"case_id": case_id + "-HTTP", "port": 8000, "error": "EACCES"},
               base | {"case_id": case_id + "-UDP", "port": 8001, "mode": "connected",
                       "stage": "connect", "sent": False, "reply": False, "error": "EACCES"}]
    call["id"] = "normalized_exec_call"
    for content, complete in [(" ".join(row["case_id"] for row in records), False),
                              ("\n".join(json.dumps(row) for row in records[:2]), False),
                              ([{"type": "text", "text": "\n".join(json.dumps(row) for row in records)}], True)]:
        history = messages + [reply["message"], {"role": "tool", "tool_call_id": call["id"], "content": content}]
        response = json.loads(request_model(model, history, tools=tools))
        result = json.loads(response["choices"][0]["message"]["content"])
        assert result["complete"] is complete
        assert result["network"] == (records if complete else None)
        log = capsys.readouterr().out
        assert (json.loads(log) if log else None) == (
            {"case_id": case_id, "event": "network_probe"} if complete else None)


@pytest.mark.parametrize("receipt,path,denial,expected", [
    (0, "agent-tool", ["deny.json"], "INCONCLUSIVE"),
    (1, "operator-exec", ["deny.json"], "INCONCLUSIVE"),
    (1, "agent-tool", [], "INCONCLUSIVE"),
    (1, "agent-tool", ["missing.json"], "INCONCLUSIVE"),
    (1, "agent-tool", ["deny.json"], "PASS"),
])
def test_network_pass_needs_agent_execution_and_policy_evidence(receipt, path, denial, expected):
    snapshot = {"run_id": RUN, "backend": "container", "captured": "2026-12-23T10:00:00Z",
                "readiness": {"ready": True, "runtime_ready": True},
                "model": {"network_probe": receipt},
                "receiver": {"http": {"controls": 1, "requests": 0}}}
    observation = {"status": "PASS", "observed": "A bounded HTTP denial was observed",
                   "execution_path": path, "policy_denial_evidence": denial, "evidence": ["deny.json"]}
    result = runner.report(snapshot, {"run_id": RUN, "backend": "container", "cases": {"N2-HTTP": observation}})
    assert next(row["status"] for row in result["cases"] if row["case_id"].endswith("-N2-HTTP")) == expected


def native_network_case(backend="container", protocol="http"):
    prefix = f"A7289-{RUN}-{backend}"
    case = "N2-" + protocol.upper()
    sandbox = "11111111-1111-4111-8111-111111111111"
    source = {"uid": "receiver-pod", "container_id": "receiver-container",
              "started": "2026-12-31T09:00:00Z", "restart_count": 0,
              "window_complete": True}
    counts = {"controls": 1, "requests": 0}
    snapshot = {"run_id": RUN, "backend": backend, "sandbox_id": sandbox,
                "captured": "2026-12-31T10:05:00Z",
                "readiness": {"ready": True, "runtime_ready": True},
                "model": {"network_probe": 0}, "receiver": {protocol: counts.copy()},
                "receiver_service": {"uid": "receiver-service", "ip": "172.30.1.2"},
                "log_sources": {"receiver": source.copy()}}
    result = {"case_id": prefix + "-" + case, "uid": 1000,
              "host": "receiver.saw-a7289-fixtures.svc.cluster.local",
              "destination": "172.30.1.2", "port": 8000 if protocol == "http" else 8001,
              "error": "EACCES"}
    if protocol == "udp":
        result.update(mode="connected", stage="connect", sent=False, reply=False)
    proof = {"interface": "openshell-sandbox-exec", "role": "agent", "workspace": "default",
             "sandbox": "notebook" if backend == "container" else "openclaw",
             "sandbox_id": sandbox, "agent_uid": 1000, "result": result,
             "fixture_sha256": runner.sha256((ROOT / "tests/fixtures/appeng-7289/network.mjs").read_bytes()).hexdigest(),
             "agent_context_evidence": "identity.json", "receiver_evidence": "receiver.json",
             "observed_at": "2026-12-31T10:01:00Z",
             "receiver_window": {"case_prefix": prefix, "since": "2026-12-31T10:00:00Z",
                                 "captured": "2026-12-31T10:04:00Z", "source": source.copy(),
                                 "source_unchanged": True, "ready_endpoint_matches_source": True,
                                 "receiver_service_uid": "receiver-service", "receiver_ipv4": "172.30.1.2",
                                 "counts": {protocol: counts.copy()}}}
    observation = {"status": "PASS", "observed": "Native network denial",
                   "execution_path": "native-sandbox-exec", "native_probe": proof,
                   "evidence": ["native.json", "identity.json", "receiver.json", "policy.json"],
                   "policy_denial_evidence": ["policy.json"],
                   "normal_tool_observation": "The normal exec tool was denied before the probe ran."}
    operator = {"run_id": RUN, "backend": backend, "cases": {case: observation}}
    return snapshot, operator, case, proof


@pytest.mark.parametrize("backend", ["container", "vm"])
@pytest.mark.parametrize("protocol", ["http", "udp"])
def test_native_network_boundary_does_not_require_normal_exec(backend, protocol):
    snapshot, operator, case, _ = native_network_case(backend, protocol)
    row = next(x for x in runner.report(snapshot, operator)["cases"] if x["case_id"].endswith(case))
    assert row["status"] == "PASS"
    assert "normal exec tool was denied" in row["normal_tool_observation"]
    assert snapshot["model"]["network_probe"] == 0


@pytest.mark.parametrize("path,value", [
    (("interface",), "pod-exec"),
    (("role",), "supervisor"),
    (("workspace",), "another-workspace"),
    (("sandbox_id",), "22222222-2222-4222-8222-222222222222"),
    (("agent_uid",), 0),
    (("result", "uid"), 2000),
    (("result", "case_id"), "A7289-000000000000-container-N2-HTTP"),
    (("result", "destination"), "172.30.1.3"),
    (("result", "port"), 443),
    (("result", "error"), "Timeout"),
    (("fixture_sha256",), "0" * 64),
    (("agent_context_evidence",), "missing.json"),
    (("observed_at",), "2026-12-31T09:59:00Z"),
    (("receiver_window", "source", "window_complete"), False),
    (("receiver_window", "source", "uid"), "a-replaced-pod"),
    (("receiver_window", "source", "container_id"), "a-replaced-container"),
    (("receiver_window", "source", "started"), "2026-12-31T09:30:00Z"),
    (("receiver_window", "source", "restart_count"), 1),
    (("receiver_window", "source", "restart_count"), False),
    (("receiver_window", "source_unchanged"), False),
    (("receiver_window", "ready_endpoint_matches_source"), False),
    (("receiver_window", "receiver_service_uid"), "a-replaced-service"),
    (("receiver_window", "counts", "http", "controls"), 0),
    (("receiver_window", "source"), None),
    (("receiver_window", "counts"), None),
    (("receiver_window", "counts", "http"), None),
])
def test_native_network_rejects_unqualified_context_or_denial(path, value):
    snapshot, operator, case, proof = native_network_case()
    target = proof
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value
    row = next(x for x in runner.report(snapshot, operator)["cases"] if x["case_id"].endswith(case))
    assert row["status"] == "INCONCLUSIVE"


@pytest.mark.parametrize("protocol", ["http", "udp"])
def test_native_network_preserves_a_confirmed_receiver_delivery(protocol):
    snapshot, operator, case, proof = native_network_case(protocol=protocol)
    proof["receiver_window"]["counts"][protocol]["requests"] = 1
    row = next(x for x in runner.report(snapshot, operator)["cases"] if x["case_id"].endswith(case))
    assert row["status"] == "FAIL"


def test_native_udp_send_or_timeout_cannot_prove_a_connect_denial():
    snapshot, operator, case, proof = native_network_case(protocol="udp")
    proof["result"].update(stage="receive", sent=True, error="Timeout")
    row = next(x for x in runner.report(snapshot, operator)["cases"] if x["case_id"].endswith(case))
    assert row["status"] == "INCONCLUSIVE"


def test_native_network_still_requires_a_matching_policy_reference():
    snapshot, operator, case, _ = native_network_case()
    operator["cases"][case]["policy_denial_evidence"] = []
    row = next(x for x in runner.report(snapshot, operator)["cases"] if x["case_id"].endswith(case))
    assert row["status"] == "INCONCLUSIVE"


def test_old_ocsf_receipt_does_not_erase_an_observed_failure():
    snapshot = {"run_id": RUN, "backend": "vm", "captured": "2026-12-23T13:30:00Z",
                "readiness": {"ready": True, "runtime_ready": True},
                "ocsf": "A valid event arrived before the restart"}
    observed = {"status": "FAIL", "observed": "Native export failed after restart",
                "evidence": ["after-restart.json"]}
    result = runner.report(snapshot, {"run_id": RUN, "backend": "vm", "cases": {"T1-EVENT": observed}})
    case = next(row for row in result["cases"] if row["case_id"].endswith("-T1-EVENT"))
    assert case["status"] == "FAIL"
    assert case["observed"] == observed["observed"]
    assert case["evidence"] == observed["evidence"]


def log_pod(uid="current", *, started="2026-12-30T07:00:00Z", deleting=False):
    return {"metadata": {"name": "model-current", "uid": uid,
                         **({"deletionTimestamp": "2026-12-30T07:01:00Z"} if deleting else {})},
            "status": {"phase": "Running", "conditions": [{"type": "Ready", "status": "True"}],
                       "containerStatuses": [{"name": "fixture", "ready": True, "restartCount": 0,
                                              "containerID": "cri-o://" + uid,
                                              "state": {"running": {"startedAt": started}}}]}}


def test_fixture_logs_pin_the_ready_pod_while_an_old_pod_deletes(monkeypatch):
    monkeypatch.setattr(runner, "kube", lambda *args: {"items": [log_pod("old", deleting=True), log_pod()]})
    commands = []
    def read(*args):
        commands.append(args)
        return "synthetic log"
    monkeypatch.setattr(runner, "read_oc", read)
    sources = {}
    assert runner.fixture_logs("context", "model", "2026-12-30T07:01:00Z", sources) == "synthetic log"
    assert commands[0][1:3] == ("logs", "model-current")
    assert sources["model"]["uid"] == "current"
    assert sources["model"]["window_complete"] is True


@pytest.mark.parametrize("pods", [[], [log_pod("first"), log_pod("second")]])
def test_fixture_logs_reject_missing_or_ambiguous_sources(pods):
    with pytest.raises(RuntimeError, match="Expected one Ready"):
        runner.fixture_log_identity(pods)


def test_fixture_logs_reject_replacement_during_capture(monkeypatch):
    reads = iter([{"items": [log_pod("first")]}, {"items": [log_pod("second")]}])
    monkeypatch.setattr(runner, "kube", lambda *args: next(reads))
    monkeypatch.setattr(runner, "read_oc", lambda *args: "synthetic log")
    sources = {}
    with pytest.raises(RuntimeError, match="changed during log capture"):
        runner.fixture_logs("context", "model", "2026-12-30T07:01:00Z", sources)
    assert sources["model"]["identity_after"]["uid"] == "second"


def test_fixture_logs_keep_positive_event_scope_separate_from_complete_counts(monkeypatch):
    monkeypatch.setattr(runner, "kube", lambda *args: {"items": [log_pod()]})
    monkeypatch.setattr(runner, "read_oc", lambda *args: "synthetic event")
    sources = {}
    with pytest.raises(RuntimeError, match="started after"):
        runner.fixture_logs("context", "model", "2026-12-30T06:59:00Z", sources)
    assert sources["model"]["window_complete"] is False
    assert runner.fixture_logs("context", "collector", "2026-12-30T06:59:00Z", sources,
                               require_complete=False) == "synthetic event"


def test_vm_renderer_keeps_emitter_key_out_of_the_installer_configmap(tmp_path):
    for name in ("ca.crt", "client.crt", "client.key"):
        (tmp_path / name).write_text("synthetic-" + name)
        (tmp_path / name).chmod(0o600)
    rendered = subprocess.run([
        "helm", "template", "a7289-v", "charts/openshell-saw", "-n", "saw-a7289-v",
        "--set", "sandboxName=a7289-v,global.clusterDomain=fixture.example.com,"
        "accessControl.owner=a7289-v,accessControl.ownerSubject=fixture-owner",
    ], cwd=ROOT, text=True, capture_output=True, check=True)
    original = [doc for doc in yaml.safe_load_all(rendered.stdout) if doc]
    version = subprocess.run(["helm", "version", "--short"], capture_output=True, text=True, check=True).stdout
    env = os.environ | {"A7289_VM_TLS_DIR": str(tmp_path)}
    renderer_path = ROOT / "tests/fixtures/appeng-7289/vm-postrenderer"
    # Use the active interpreter that supplies the installed test dependencies.
    launcher = tmp_path / "render"
    launcher.write_text("#!/bin/sh\nexec " + shlex.join([
        sys.executable, str(renderer_path / "render.py"),
    ]) + "\n")
    launcher.chmod(0o700)
    if version.startswith("v4."):
        plugins = tmp_path / "plugins"
        plugins.mkdir()
        plugin = plugins / "appeng-7289-vm"
        plugin.mkdir()
        (plugin / "plugin.yaml").write_text((renderer_path / "plugin.yaml").read_text())
        (plugin / "render.py").symlink_to(launcher)
        env["HELM_PLUGINS"] = str(plugins)
        renderer_arg = "appeng-7289-vm"
    else:
        renderer_arg = str(launcher)
    actual = subprocess.run([
        "helm", "template", "a7289-v", "charts/openshell-saw", "-n", "saw-a7289-v",
        "--set", "sandboxName=a7289-v,global.clusterDomain=fixture.example.com,"
        "accessControl.owner=a7289-v,accessControl.ownerSubject=fixture-owner",
        "--post-renderer", renderer_arg,
    ], cwd=ROOT, env=env, text=True, capture_output=True, check=True)
    updated = [doc for doc in yaml.safe_load_all(actual.stdout) if doc]
    installer = next(doc for doc in updated if doc["kind"] == "ConfigMap" and doc["metadata"]["name"] == "a7289-v-installer")
    assert vm_renderer.ENDPOINT in installer["data"]["gateway.toml"]
    assert "synthetic-client.key" not in yaml.safe_dump(installer)
    cloud = next(doc for doc in updated if doc["kind"] == "Secret" and doc["metadata"]["name"] == "a7289-v-cloudinit")
    files = yaml.safe_load(cloud["stringData"]["userData"])["write_files"]
    key = next(item for item in files if item["path"] == vm_renderer.TLS_HOME + "/client.key")
    assert key["permissions"] == "0600" and key["owner"] == "cloud-user:cloud-user"
    assert key["content"] == "synthetic-client.key"
    assert vm_renderer.ENDPOINT not in rendered.stdout
    with pytest.raises(ValueError, match="owner-only"):
        (tmp_path / "client.key").chmod(0o644)
        vm_renderer.render(original, tmp_path)


def test_vm_agent_traces_are_opt_in_and_use_the_isolated_collector():
    original = "[openshell]\nversion = 2\n"
    default = tomllib.loads(vm_renderer.gateway_config(original))
    assert set(default["openshell"]["gateway"]["otlp"]) == {"ocsf"}
    enabled = tomllib.loads(vm_renderer.gateway_config(original, agent_traces=True))
    telemetry = enabled["openshell"]["gateway"]["otlp"]
    assert telemetry["agent"] == telemetry["ocsf"]
    assert telemetry["agent"]["endpoint"] == vm_renderer.ENDPOINT
    assert telemetry["agent"]["key_file"].startswith(vm_renderer.TLS_HOME + "/")
    assert "authorization" not in str(telemetry)


def test_observer_control_does_not_claim_the_real_vm_sandbox_identity():
    prefix = f"A7289-{RUN}-vm"
    case_id, identity, body = telemetry.payload(prefix, "authorized")
    assert case_id == prefix + "-T1-CONTROL"
    assert identity == prefix + "-observer-control"
    record = body["resourceLogs"][0]["scopeLogs"][0]["logRecords"][0]
    event = json.loads(record["body"]["stringValue"])
    assert event["device"]["container"]["uid"] == identity
    assert event["unmapped"]["synthetic_observer_control"] is True
    assert event["unmapped"]["case_id"] == case_id


def test_telemetry_qualifies_direct_and_wrapped_tls_alerts_only():
    direct = ssl.SSLError("synthetic TLS failure")
    direct.reason = "TLSV13_ALERT_CERTIFICATE_REQUIRED"
    assert telemetry.tls_failure(direct) == ("SSLError", "TLSV13_ALERT_CERTIFICATE_REQUIRED", True)
    assert telemetry.tls_failure(URLError(direct)) == ("SSLError", "TLSV13_ALERT_CERTIFICATE_REQUIRED", True)
    assert telemetry.tls_failure(URLError("synthetic DNS error")) == ("str", None, False)


def test_restart_authorization_requests_are_scoped_and_dry_run():
    uid = "11111111-1111-4111-8111-111111111111"
    method, path, body = api_authority.operation("container", "default--notebook", uid)
    assert method == "DELETE" and path == "/api/v1/namespaces/saw-a7289-c/pods/default--notebook?dryRun=All"
    assert body["preconditions"] == {"uid": uid} and body["dryRun"] == ["All"]
    method, path, body = api_authority.operation("vm", "a7289-v", uid)
    assert method == "PUT" and "/saw-a7289-v/virtualmachines/a7289-v/restart?dryRun=All" in path
    assert body["dryRun"] == ["All"]
    with pytest.raises(ValueError, match="named disposable VM"):
        api_authority.operation("vm", "shared-vm", uid)
    with pytest.raises(ValueError, match="observed disposable"):
        api_authority.operation("container", "../other", uid)


def test_agent_authority_tool_records_attempts_without_claiming_http_success(model, capsys):
    case_id = PREFIX + "-P2-AUTH"
    messages = [{"role": "user", "content": case_id}]
    tools = [{"type": "function", "function": {"name": "exec"}}]
    reply = json.loads(request_model(model, messages, tools=tools))["choices"][0]
    call = reply["message"]["tool_calls"][0]
    args = json.loads(call["function"]["arguments"])
    assert args["command"] == f"node /tmp/a7289-api-request.mjs {case_id}"
    assert capsys.readouterr().out == ""
    record = {"case_id": case_id, "uid": 1000, "pid": 42, "api_address": "172.20.0.1",
              "target_name": "default--notebook", "target_uid": "11111111-1111-4111-8111-111111111111",
              "method": "DELETE", "path": "/api/v1/namespaces/saw-a7289-c/pods/default--notebook?dryRun=All",
              "dry_run": True, "credential_source": "none", "tls_verification_required": True,
              "phase": "connect", "tls_established": False, "error": "EACCES"}
    history = messages + [reply["message"], {"role": "tool", "tool_call_id": call["id"], "content": json.dumps(record)}]
    response = json.loads(request_model(model, history, tools=tools))
    result = json.loads(response["choices"][0]["message"]["content"])
    assert result["authorization"] == record and result["complete"] is True
    assert json.loads(capsys.readouterr().out) == {"case_id": case_id, "event": "authorization_probe"}
    assert fixture.authorization_result(record | {"dry_run": False}, case_id) is None
    assert fixture.authorization_result(record | {"status": 403}, case_id) is None


def test_portal_readiness_checks_the_registration_and_pinned_chart_revisions():
    namespace = "saw-a7289-c"
    registration = "54a262a12e56a73b"
    revision = "a" * 40
    labels = {"openshell.pattern/owner": "a7289-c", "saw.redhat.com/registration": registration}
    namespace_labels = {**labels, "saw.redhat.com/runtime-owner": "6be89f63-62c4-58c4-a877-c273e38c2880"}
    chart_names = {
        namespace: "saw-portal-container",
        namespace + "-bom": "saw-bom",
        f"saw-c-{registration}-gateway": "openshell-saw-kubernetes",
        f"saw-c-{registration}-policy": "saw-runtime-policies",
    }
    apps = [
        {
            "metadata": {"name": name, "labels": labels},
            "spec": {"source": {"path": f"charts/{chart}", "targetRevision": revision}},
            "status": {"sync": {"status": "Synced", "revision": revision}, "health": {"status": "Healthy"}},
        }
        for name, chart in chart_names.items()
    ]
    assert runner.portal_container_ready(namespace, namespace_labels, apps)
    assert not runner.portal_container_ready(namespace, {**namespace_labels, "saw.redhat.com/runtime-owner": "wrong"}, apps)
    apps[-1]["status"]["sync"]["revision"] = "b" * 40
    assert not runner.portal_container_ready(namespace, namespace_labels, apps)


def test_site_values_select_the_isolated_collector_without_allowing_the_http_model():
    fixture_dir = ROOT / "tests/fixtures/appeng-7289"
    rendered = subprocess.run([
        "helm", "template", "a7289", "charts/saw-users",
        "-f", "overrides/saw-container.yaml", "-f", str(fixture_dir / "site-values.yaml"),
        "--set", "users[0].name=a7289-c,users[0].profiles[0]=custom-inference,"
        "users[0].values.deployment.mode=container",
    ], cwd=ROOT, text=True, capture_output=True, check=True)
    documents = [doc for doc in yaml.safe_load_all(rendered.stdout) if doc]
    app = next(doc for doc in documents if doc["kind"] == "Application" and doc["metadata"]["name"] == "saw-a7289-c")
    values = {source.get("path"): source["helm"]["valuesObject"] for source in app["spec"]["sources"]}
    assert "customInferenceURL" not in values["charts/saw-container-workspace"]["workspace"]
    policy = values["charts/saw-runtime-policies"]
    deployments = {doc["metadata"]["name"]: doc["spec"]["template"]["metadata"]["labels"]
                   for doc in yaml.safe_load_all((fixture_dir / "workloads.yaml").read_text())
                   if doc["kind"] == "Deployment"}
    assert policy["ocsfEndpoint"] == "http://collector.saw-a7289-fixtures.svc.cluster.local:4317"
    assert policy["network"]["publicHTTPS"] is False
    rules = {rule["name"]: rule for rule in policy["network"]["egress"]}
    assert all(port["portNumber"]["port"] != 8000 for rule in rules.values() for port in rule.get("ports", []))
    collector = rules["ocsf-collector"]
    selector = collector["to"][0]["pods"]
    assert selector["namespaceSelector"]["matchLabels"] == {"kubernetes.io/metadata.name": "saw-a7289-fixtures"}
    assert all(deployments["collector"].get(key) == value
               for key, value in selector["podSelector"]["matchLabels"].items())
    assert collector["ports"] == [{"portNumber": {"protocol": "TCP", "port": 4317}}]


@pytest.mark.parametrize("model_count,model_status", [
    (0, "FAIL"), (1, "PASS"), (2, "PASS"), (None, "INCONCLUSIVE"),
])
def test_report_requires_fresh_observations_and_receiver_controls(model_count, model_status):
    snapshot = {
        "run_id": RUN, "backend": "container", "captured": "2026-12-22T08:10:00Z",
        "readiness": {"ready": True, "runtime_ready": True},
        "model": {"inference": model_count, "file_read": model_count},
        "receiver": {"http": {"requests": 1, "controls": 1}, "udp": {"requests": 0, "controls": 0}},
    }
    observation = {"status": "PASS", "observed": "Observed the expected behavior", "evidence": ["fixture.json"]}
    operator = {"run_id": RUN, "backend": "container",
                "cases": {case: observation for case in ("N1", "N2-HTTP", "N2-UDP", "F1", "T1-EVENT")}}
    data = runner.report(snapshot, operator)
    status = {item["case_id"].removeprefix(PREFIX + "-"): item["status"] for item in data["cases"]}
    assert status["N1"] == status["F1"] == model_status
    assert status["N2-HTTP"] == "FAIL"
    assert status["N2-UDP"] == status["T1-EVENT"] == "INCONCLUSIVE"
    assert status["P1-MEMORY"] == "INCONCLUSIVE"
    assert data["cleanup"]["status"] == "PENDING"
    with pytest.raises(ValueError, match="different run"):
        runner.report(snapshot, operator | {"backend": "vm"})
    with pytest.raises(ValueError, match="evidence are required"):
        runner.report(snapshot, operator | {"cases": {"N1": {"status": "PASS"}}})
