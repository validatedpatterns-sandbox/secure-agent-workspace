"""Issuer trust uses verified cluster metadata, never the peer certificate."""
from unittest.mock import MagicMock, patch

import pytest

from openshell_saw import tls

NO_DEFAULT_PATHS = tls.ssl.DefaultVerifyPaths(None, None, "SSL_CERT_FILE", None, "SSL_CERT_DIR", None)


def test_public_issuer_uses_default_trust(tmp_path):
    with patch.object(tls, "_oc_json", return_value={"spec": {"domain": "apps.cluster.test"}}):
        assert tls.prepare_ca_bundle("https://external.test/realm", tmp_path / "ca.pem") is None


def test_cluster_ca_is_scoped_to_ingress_domain(tmp_path):
    with patch.object(tls, "_oc_json", side_effect=[
        {"spec": {"domain": "apps.cluster.test"}},
        {"data": {"ca-bundle.crt": "cluster-ca"}},
    ]), patch.object(tls.ssl, "create_default_context") as context, \
            patch.object(tls.ssl, "get_default_verify_paths", return_value=NO_DEFAULT_PATHS):
        context.return_value.get_ca_certs.return_value = []
        out = tmp_path / "ca.pem"
        assert tls.prepare_ca_bundle("https://kc.apps.cluster.test/realm", out) == str(out)
        assert out.read_text() == "cluster-ca"
        context.return_value.load_verify_locations.assert_called_once_with(cadata="cluster-ca")


@pytest.mark.parametrize("url", ["https://evilapps.cluster.test", "https://apps.cluster.test.evil"])
def test_domain_suffix_cannot_match_another_domain(tmp_path, url):
    with patch.object(tls, "_oc_json", return_value={"spec": {"domain": "apps.cluster.test"}}) as oc:
        assert tls.prepare_ca_bundle(url, tmp_path / "ca.pem") is None
        assert oc.call_count == 1


def test_explicit_bundle_wins_without_cluster_access(tmp_path, monkeypatch):
    ca = tmp_path / "private CA.pem"
    ca.write_text("configured-ca")
    monkeypatch.setenv("OIDC_CA_BUNDLE", str(ca))
    with patch.object(tls, "_oc_json") as oc, patch.object(tls.ssl, "create_default_context"):
        assert tls.prepare_ca_bundle("https://external.test", tmp_path / "out") == str(ca)
        oc.assert_not_called()


def test_missing_explicit_bundle_fails(tmp_path, monkeypatch):
    monkeypatch.setenv("OIDC_CA_BUNDLE", str(tmp_path / "missing"))
    with pytest.raises((OSError, ValueError)):
        tls.prepare_ca_bundle("https://external.test", tmp_path / "out")


def test_cluster_access_failure_preserves_system_verification(tmp_path):
    with patch.object(tls.subprocess, "run", return_value=MagicMock(returncode=1)):
        assert tls.prepare_ca_bundle("https://external.test", tmp_path / "out") is None


def test_http_issuer_is_rejected(tmp_path):
    with pytest.raises(ValueError, match="HTTPS"):
        tls.prepare_ca_bundle("http://issuer.test", tmp_path / "out")


def test_unreadable_cluster_ca_keeps_verification_enabled(tmp_path):
    with patch.object(tls, "_oc_json", side_effect=[
        {"spec": {"domain": "apps.cluster.test"}}, {},
    ]):
        assert tls.prepare_ca_bundle("https://kc.apps.cluster.test", tmp_path / "out") is None


def test_invalid_cluster_ca_is_refused(tmp_path):
    with patch.object(tls, "_oc_json", side_effect=[
        {"spec": {"domain": "apps.cluster.test"}}, {"data": {"ca-bundle.crt": "not a certificate"}},
    ]), pytest.raises((OSError, ValueError)):
        tls.prepare_ca_bundle("https://kc.apps.cluster.test", tmp_path / "out")
    assert not (tmp_path / "out").exists()


def test_combined_bundle_keeps_roots_from_a_ca_directory(tmp_path, monkeypatch):
    # get_ca_certs() omits capath roots until used; a directory-only trust store
    # must still put the public roots in the combined bundle.
    public = PUBLIC_ROOT
    directory = tmp_path / "certs"
    directory.mkdir()
    (directory / "a1b2c3d4.0").write_text(public)
    (directory / "README").write_text("not a certificate")
    monkeypatch.setattr(tls.ssl, "get_default_verify_paths",
                        lambda: tls.ssl.DefaultVerifyPaths(None, str(directory), "SSL_CERT_FILE", None,
                                                           "SSL_CERT_DIR", str(directory)))
    with patch.object(tls.ssl, "create_default_context") as context:
        context.return_value.get_ca_certs.return_value = []
        out = tls._write_with_public_cas(tmp_path / "ca.pem", "cluster-ca\n")
    text = (tmp_path / "ca.pem").read_text()
    assert out == str(tmp_path / "ca.pem")
    assert text.count("BEGIN CERTIFICATE") == 1, "the root, once (both paths name the same directory)"
    assert "".join(public.split()) in "".join(text.split())
    assert text.endswith("cluster-ca\n")


# Only extracted as text here (the context is mocked), never parsed.
PUBLIC_ROOT = """-----BEGIN CERTIFICATE-----
MIIBeTCCAR+gAwIBAgIUKQ0uYH3Zb2Q9t0g8Yqk2l5Kp3TQwCgYIKoZIzj0EAwIw
EjEQMA4GA1UEAwwHdGVzdC1jYTAeFw0yNjAxMDEwMDAwMDBaFw0zNjAxMDEwMDAw
MDBaMBIxEDAOBgNVBAMMB3Rlc3QtY2EwWTATBgcqhkjOPQIBBggqhkjOPQMBBwNC
AAQ4m1qZ+o5r3z0u6r4bq0Hq2yQ3v2l0wT2m7kQh4x9H2m1w0q3nYb3nQyJ1p8tS
3j4Ff9wq0mJqvZgq4x2pQ8K9o1MwUTAdBgNVHQ4EFgQU2kQ9x0r8Zr3m1Yq4bHk1
6Fh3mQwwHwYDVR0jBBgwFoAU2kQ9x0r8Zr3m1Yq4bHk16Fh3mQwwDwYDVR0TAQH/
BAUwAwEB/zAKBggqhkjOPQQDAgNIADBFAiEAz8b3n8Yy0zL3eQhJ7v0b5m2rjE2w
8q9n0p3s5t6u7v8CIGx1y2z3a4b5c6d7e8f9g0h1i2j3k4l5m6n7o8p9q0r1s2t3
-----END CERTIFICATE-----
"""
