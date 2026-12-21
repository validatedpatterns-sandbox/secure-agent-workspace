"""Verify the per-workspace APF credentials with a stubbed gateway SSH command."""

import base64
import hashlib
import importlib.util
import json
import os
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest
import yaml
from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, ed25519

SCRIPT = Path(__file__).resolve().parents[2] / "scripts/apf-workspace-inputs.py"
SPEC = importlib.util.spec_from_file_location("apf_workspace_inputs", SCRIPT)
inputs = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(inputs)


def public_pem(key):
    return key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode()


def stub_ssh(monkeypatch, kid, pem, returncode=0):
    def run(command, *, env, capture_output, text, check):
        assert Path(command[0]).name == "openshell-saw-vm-ssh.sh"
        assert env["SAW_NS"] == "saw-alice" and env["VM_NAME"] == "alice"
        return subprocess.CompletedProcess(command, returncode, f"{kid}\n{pem}", "")

    monkeypatch.setattr(inputs.subprocess, "run", run)


@pytest.mark.parametrize(("kid", "key_type", "returncode", "error"), [
    ("kid has spaces", "ed25519", 0, "Invalid OpenShell gateway signing key ID"),
    ("gateway-1", "invalid", 0, "Invalid OpenShell gateway public key"),
    ("gateway-1", "ec", 0, "requires an Ed25519 public key"),
    ("gateway-1", "invalid", 1, "Could not read the gateway public identity"),
])
def test_gateway_identity_rejects_bad_ssh_result(monkeypatch, kid, key_type, returncode, error):
    pem = {
        "ed25519": lambda: public_pem(ed25519.Ed25519PrivateKey.generate()),
        "ec": lambda: public_pem(ec.generate_private_key(ec.SECP256R1())),
        "invalid": lambda: "not a public key",
    }[key_type]()
    stub_ssh(monkeypatch, kid, pem, returncode)
    with pytest.raises(SystemExit, match=error):
        inputs.gateway_identity("alice")


@pytest.fixture
def workspace_inputs(monkeypatch, tmp_path):
    output = tmp_path / "inputs"
    pem = public_pem(ed25519.Ed25519PrivateKey.generate())
    stub_ssh(monkeypatch, "gateway-1", pem)
    monkeypatch.setattr(sys, "argv", [str(SCRIPT), "alice", str(output)])
    previous_mask = os.umask(0o077)
    try:
        inputs.main()
        yield output, pem
    finally:
        os.umask(previous_mask)


def test_generated_listener_trust_and_credentials(workspace_inputs):
    output, pem = workspace_inputs
    ca = x509.load_pem_x509_certificate((output / "ca.pem").read_bytes())
    assert ca.extensions.get_extension_for_class(x509.BasicConstraints).value.ca
    listener_keys = []
    expected_fields = {"document_signing_seed", "token"}
    for name, surface in [("admission", "interceptor"), ("egress", "middleware")]:
        expected_fields.update(f"{name}_{field}" for field in ("key", "cert", "trust"))
        trust = tomllib.loads((output / f"{name}_trust").read_text())
        assert trust["issuer"] == "openshell-gateway:alice"
        assert trust["audience"] == f"urn:openshell:extension:{surface}:alice"
        assert trust["kid"] == "gateway-1" and trust["public_key_pem"] == pem
        cert = x509.load_pem_x509_certificate((output / f"{name}_cert").read_bytes())
        cert.verify_directly_issued_by(ca)
        names = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        assert names.get_values_for_type(x509.DNSName) == ["saw-apf.saw-alice.svc.cluster.local"]
        key = serialization.load_pem_private_key((output / f"{name}_key").read_bytes(), password=None)
        assert key.public_key() == cert.public_key()
        listener_keys.append(public_pem(key))
    assert len(set(listener_keys)) == 2

    signing_seed = (output / "document_signing_seed").read_bytes().strip()
    seed_has_prefix = signing_seed.startswith(b"ed25519:")
    seed_size = len(base64.b64decode(signing_seed.removeprefix(b"ed25519:"), validate=True))
    assert seed_has_prefix and seed_size == 32
    assert (output / "token").stat().st_size > 32
    assert output.stat().st_mode & 0o777 == 0o700
    for name in expected_fields:
        assert (output / name).stat().st_mode & 0o777 == 0o600
    entry, = yaml.safe_load((output / "values-secret.yaml").read_text())["secrets"]
    assert entry["name"] == "apf-runtime" and entry["vaultPrefixes"] == ["hub/saw-alice"]
    assert {field["name"]: Path(field["path"]) for field in entry["fields"]} == {
        name: output / name for name in expected_fields
    }


@pytest.mark.parametrize("changed", ["kid", "public_key"])
def test_existing_inputs_reject_a_changed_gateway(monkeypatch, workspace_inputs, changed, capsys):
    output, pem = workspace_inputs
    original_key = (output / "admission_key").read_bytes()
    inputs.main()
    reused_identity = (output / "admission_key").read_bytes() == original_key
    assert reused_identity
    if changed == "kid":
        stub_ssh(monkeypatch, "gateway-2", pem)
    else:
        stub_ssh(monkeypatch, "gateway-1", public_pem(ed25519.Ed25519PrivateKey.generate()))
    with pytest.raises(SystemExit) as error:
        inputs.main()
    assert error.value.code == 2
    assert "APF inputs trust a different gateway identity" in capsys.readouterr().err
    preserved_identity = (output / "admission_key").read_bytes() == original_key
    assert preserved_identity


@pytest.fixture
def projected_gateway(monkeypatch):
    key = ed25519.Ed25519PrivateKey.generate()
    der = key.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    obj = {
        "kind": "ConfigMap", "immutable": True,
        "metadata": {"namespace": "saw-alice", "name": "saw-alice-gateway-apf-jwt-public",
                     "labels": {"saw.redhat.com/gateway-pki": "saw-alice-gateway"}},
        "data": {"kid": hashlib.sha256(der).hexdigest()[:32], "public.pem": public_pem(key)},
    }

    def run(command, *, capture_output, text, check, timeout):
        assert command == ["oc", "get", "configmap", "saw-alice-gateway-apf-jwt-public", "-n", "saw-alice", "-o", "json"]
        return subprocess.CompletedProcess(command, 0, json.dumps(obj), "")

    monkeypatch.setattr(inputs.subprocess, "run", run)
    return obj


def test_kubernetes_inputs_bind_listener_trust_to_exact_gateway(monkeypatch, tmp_path, projected_gateway):
    output = tmp_path / "inputs"
    monkeypatch.setattr(sys, "argv", [str(SCRIPT), "alice", str(output), "--runtime", "kubernetes"])
    previous_mask = os.umask(0o077)
    try:
        inputs.main()
    finally:
        os.umask(previous_mask)
    for listener, kind in inputs.LISTENERS.items():
        trust = tomllib.loads((output / f"{listener}_trust").read_text())
        assert trust["issuer"] == "openshell-gateway:saw-alice-gateway"
        assert trust["audience"] == f"urn:openshell:extension:{kind}:saw-alice-gateway"
        assert trust["kid"] == projected_gateway["data"]["kid"]
        assert trust["public_key_pem"] == projected_gateway["data"]["public.pem"]


@pytest.mark.parametrize("change", [
    lambda obj: obj.update(immutable=False),
    lambda obj: obj["metadata"].update(namespace="saw-other"),
    lambda obj: obj["data"].update({"signing.pem": "unexpected"}),
    lambda obj: obj["data"].update(kid="0" * 32),
])
def test_kubernetes_identity_rejects_invalid_projection(projected_gateway, change):
    change(projected_gateway)
    with pytest.raises(SystemExit):
        inputs.kubernetes_gateway_identity("alice")


def test_uses_operator_issued_listener_ca(monkeypatch, tmp_path):
    key = ec.generate_private_key(ec.SECP256R1())
    cert = inputs.certificate("APF test CA", key, None, key, True)
    ca_path = tmp_path / "ca.pem"
    ca_path.write_bytes(cert)
    key_path = tmp_path / "ca-key.pem"
    key_path.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                         serialization.NoEncryption()))
    pem = public_pem(ed25519.Ed25519PrivateKey.generate())
    monkeypatch.setattr(inputs, "kubernetes_gateway_identity", lambda workspace: ("gateway-1", pem))
    output = tmp_path / "inputs"
    monkeypatch.setattr(sys, "argv", [str(SCRIPT), "alice", str(output), "--runtime", "kubernetes",
                                      "--listener-ca-cert", str(ca_path), "--listener-ca-key", str(key_path)])
    previous_mask = os.umask(0o077)
    try:
        inputs.main()
    finally:
        os.umask(previous_mask)
    assert (output / "ca.pem").read_bytes() == cert
    leaf = x509.load_pem_x509_certificate((output / "admission_cert").read_bytes())
    leaf.verify_directly_issued_by(x509.load_pem_x509_certificate(cert))
    assert not (output / key_path.name).exists()
