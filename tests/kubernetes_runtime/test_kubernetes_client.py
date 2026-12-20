import io
from urllib.error import HTTPError

import pytest

from saw_kubernetes.adapters import ApiError, KubernetesClient, MAX_BODY, _NoRedirect


CONFIGMAP = "/api/v1/namespaces/saw-owner/configmaps/saw-workspace-desired"


@pytest.fixture
def https_client(tmp_path, monkeypatch):
    token = tmp_path / "token"
    token.write_text("token-one")
    requests = []
    monkeypatch.setattr("saw_kubernetes.adapters.ssl.create_default_context", lambda **_: "verified-context")

    def opener(request, **kwargs):
        requests.append((request, kwargs))
        return io.BytesIO(b'{"kind":"ConfigMap"}')

    client = KubernetesClient("https://api.example.test:6443", "/test/ca", token, opener=opener)
    return client, token, requests


def test_https_reads_rotated_projected_token_for_every_request(https_client):
    client, token, requests = https_client
    assert client.request("GET", CONFIGMAP) == {"kind": "ConfigMap"}
    token.write_text("token-two")
    client.request("GET", CONFIGMAP)
    assert [request.headers["Authorization"] for request, _ in requests] == ["Bearer token-one", "Bearer token-two"]
    assert all(kwargs["context"] == "verified-context" and kwargs["timeout"] <= 45 for _, kwargs in requests)
    assert _NoRedirect().redirect_request(None, None, 302, None, None, "https://elsewhere") is None


def test_https_errors_and_oversized_responses_do_not_expose_content(https_client):
    client, _, _ = https_client

    def denied(*args, **kwargs):
        raise HTTPError("https://private.example.test", 403, "private-details", {}, io.BytesIO(b"credentials"))

    client.opener = denied
    with pytest.raises(ApiError, match=r"^Kubernetes API failure \(403\)$"):
        client.request("GET", CONFIGMAP)
    client.opener = lambda *args, **kwargs: io.BytesIO(b"x" * (MAX_BODY + 1))
    with pytest.raises(ApiError):
        client.request("GET", CONFIGMAP)
