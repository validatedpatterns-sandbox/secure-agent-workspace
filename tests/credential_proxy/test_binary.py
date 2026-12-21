"""Smoke-test the built serve command; Go tests cover fake upstream rewriting."""

import json
import os
from pathlib import Path
from ipaddress import ip_address
import socket
import ssl
import subprocess
import time
from datetime import datetime, timedelta, timezone
from http.client import HTTPResponse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from urllib.error import HTTPError
from urllib.request import urlopen

import pytest

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID


PROXY_SOURCE = Path(__file__).resolve().parents[2] / "credential-proxy"
GO = os.environ.get("GO", "go")


def _port():
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


def _ca(tmp_path):
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "proxy-test-ca")])
    now = datetime.now(timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ip_address("127.0.0.1"))]), critical=False)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
        .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(key.public_key()),
                       critical=False)
        .add_extension(x509.KeyUsage(digital_signature=True, content_commitment=False,
                                     key_encipherment=False, data_encipherment=False,
                                     key_agreement=False, key_cert_sign=True, crl_sign=True,
                                     encipher_only=False, decipher_only=False), critical=True)
        .sign(key, hashes.SHA256())
    )
    cert_path, key_path = tmp_path / "ca.crt", tmp_path / "ca.key"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(key.private_bytes(serialization.Encoding.PEM,
                                          serialization.PrivateFormat.TraditionalOpenSSL,
                                          serialization.NoEncryption()))
    return cert_path, key_path


def _health(port, path="readyz"):
    try:
        with urlopen(f"http://127.0.0.1:{port}/{path}", timeout=1) as response:
            return response.status, json.load(response)
    except HTTPError as exc:
        with exc:
            return exc.code, json.load(exc)


@pytest.fixture
def catalog_endpoint(tmp_path):
    class CatalogHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            if (self.path != "/api/v1/namespaces/governance/configmaps/governance-interceptor-profiles"
                    or self.headers.get("Authorization") != "Bearer smoke-test-token"):
                self.send_error(403)
                return
            body = json.dumps({
                "kind": "ConfigMap", "apiVersion": "v1",
                "metadata": {
                    "name": "governance-interceptor-profiles",
                    "namespace": "governance", "resourceVersion": "smoke-test",
                    "annotations": {"saw.redhat.com/shipped-provider-profiles": json.dumps(["nvidia"])},
                },
                "data": {"nvidia.yaml": "id: nvidia\ncredentials: [{name: api_key}]\n"
                                        "endpoints: [{host: api.example.test, port: 443}]\n"},
            }).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    identity = tmp_path / "api-identity"
    identity.mkdir()
    cert, key = _ca(identity)
    (identity / "ca.crt").write_bytes(cert.read_bytes())
    (identity / "token").write_text("smoke-test-token", encoding="utf-8")
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)
    with ThreadingHTTPServer(("127.0.0.1", 0), CatalogHandler) as server:
        server.socket = context.wrap_socket(server.socket, server_side=True)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield {"KUBERNETES_SERVICE_HOST": "127.0.0.1", "KUBERNETES_SERVICE_PORT": str(server.server_port),
                   "SAW_SERVICE_ACCOUNT_DIR": str(identity), "SAW_GOVERNANCE_NAMESPACE": "governance"}
        finally:
            server.shutdown()
            thread.join()


@pytest.mark.ci_external
def test_built_proxy_refuses_unknown_marker_and_unready_secret(tmp_path, catalog_endpoint):
    binary = tmp_path / "saw-credential-proxy"
    subprocess.run([GO, "build", "-o", str(binary), "./cmd/saw-credential-proxy"],
                   cwd=PROXY_SOURCE, check=True)
    cert, key = _ca(tmp_path)
    secrets = tmp_path / "secrets" / "inference"
    secrets.mkdir(parents=True)
    credential = secrets / "api_key"
    credential.write_text("real-test-key", encoding="utf-8")
    (secrets / "provider").write_text("nvidia", encoding="utf-8")
    policy = tmp_path / "config.json"
    policy.write_text(json.dumps({
        "markerPrefix": "saw-cred", "allowHosts": ["api.example.test"],
        "bindings": [{"secret": "inference", "key": "api_key", "providers": ["nvidia"]}],
    }), encoding="utf-8")
    proxy_port, health_port = _port(), _port()
    while health_port == proxy_port:
        health_port = _port()
    env = {**os.environ, **catalog_endpoint, "SAW_CONFIG": str(policy),
           "SAW_SECRETS": str(tmp_path / "secrets"),
           "SAW_CA_CERT": str(cert), "SAW_CA_KEY": str(key),
           "SAW_PROXY_ADDR": f"127.0.0.1:{proxy_port}",
           "SAW_HEALTH_ADDR": f"127.0.0.1:{health_port}"}
    process = subprocess.Popen([str(binary), "serve"], env=env,
                               stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    try:
        deadline = time.monotonic() + 10
        while True:
            if process.poll() is not None:
                raise AssertionError(f"proxy exited: {process.stderr.read().decode()}")
            try:
                status, health = _health(health_port)
                if status == 200:
                    assert health["catalogRevision"] == "smoke-test"
                    break
            except OSError:
                pass
            if time.monotonic() >= deadline:
                raise AssertionError("proxy health did not become ready")
            time.sleep(0.05)

        with socket.create_connection(("127.0.0.1", proxy_port), timeout=3) as raw:
            raw.sendall(b"CONNECT api.example.test:443 HTTP/1.1\r\n"
                        b"Host: api.example.test:443\r\n\r\n")
            response = b""
            while b"\r\n\r\n" not in response:
                chunk = raw.recv(4096)
                assert chunk, "proxy closed the CONNECT tunnel"
                response += chunk
            assert response.startswith(b"HTTP/1.1 200")
            context = ssl.create_default_context(cafile=str(cert))
            with context.wrap_socket(raw, server_hostname="api.example.test") as tunnel:
                tunnel.sendall(b"GET /v1 HTTP/1.1\r\nHost: api.example.test\r\n"
                               b"Authorization: Bearer saw-cred.unknown.api_key\r\n"
                               b"Connection: close\r\n\r\n")
                with HTTPResponse(tunnel) as response:
                    response.begin()
                    assert response.status == 502
                    assert response.read() == b"unknown or unbound credential marker\n"

        credential.unlink()
        assert _health(health_port)[0] == 503
        assert _health(health_port, "healthz")[0] == 200
    finally:
        process.terminate()
        try:
            process.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.communicate(timeout=5)
