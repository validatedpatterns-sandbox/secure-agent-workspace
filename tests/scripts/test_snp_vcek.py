"""Public certificate chain, chip/TCB and collection boundary tests."""
from datetime import datetime, timedelta, timezone
import importlib.util
import json
from pathlib import Path
import subprocess
from types import SimpleNamespace

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID, ObjectIdentifier
import pytest

SPEC = importlib.util.spec_from_file_location("snp_vcek", Path(__file__).resolve().parents[2] / "tools/confidential/snp-vcek.py")
vcek = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(vcek)
HWID = "ab" * 64
URL = "https://kdsintf.amd.com/vcek/v1/Genoa/" + HWID + "?blSPL=1&teeSPL=2&snpSPL=128&ucodeSPL=240"


def chain(tmp_path, *, wrong_signer=False):
    now = datetime.now(timezone.utc)
    keys = [ec.generate_private_key(ec.SECP256R1()) for _ in range(3)]
    names = [x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)]) for name in ("test-root", "test-ask", "test-vcek")]
    certs = []
    for i in range(3):
        cert = (x509.CertificateBuilder().subject_name(names[i]).issuer_name(names[max(0, i-1)])
                .public_key(keys[i].public_key()).serial_number(x509.random_serial_number())
                .not_valid_before(now - timedelta(days=1)).not_valid_after(now + timedelta(days=1))
                .add_extension(x509.BasicConstraints(ca=i < 2, path_length=None), critical=True))
        if i == 2:
            # AMD 57230: HWID OCTET STRING and DER INTEGER SPL extensions.
            cert = cert.add_extension(x509.UnrecognizedExtension(ObjectIdentifier("1.3.6.1.4.1.3704.1.4"),
                                                               b"\x04\x40" + bytes.fromhex(HWID)), critical=False)
            for oid, value in ((1, b"\x02\x01\x01"), (2, b"\x02\x01\x02"),
                               (3, b"\x02\x02\x00\x80"), (8, b"\x02\x02\x00\xf0")):
                cert = cert.add_extension(x509.UnrecognizedExtension(
                    ObjectIdentifier("1.3.6.1.4.1.3704.1.3." + str(oid)), value), critical=False)
        certs.append(cert.sign(keys[i if wrong_signer and i == 2 else max(0, i-1)], hashes.SHA256()))
    root, ask = tmp_path / "root.pem", tmp_path / "ask.pem"
    for path, cert in ((root, certs[0]), (ask, certs[1])):
        path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    return certs[2].public_bytes(serialization.Encoding.DER), root, ask


def test_matching_chip_tcb_and_chain_are_required(tmp_path):
    der, root, ask = chain(tmp_path)
    _, hwid, tcb = vcek.parse_url(URL)
    vcek.validate_certificate(der, hwid, tcb, root, ask, tmp_path)
    with pytest.raises(ValueError, match="hardware ID"):
        vcek.validate_certificate(der, "cd" * 64, tcb, root, ask, tmp_path)
    with pytest.raises(ValueError, match="TCB"):
        vcek.validate_certificate(der, hwid, dict(tcb, snpSPL=127), root, ask, tmp_path)


def test_matching_extensions_cannot_rescue_an_invalid_signature(tmp_path):
    der, root, ask = chain(tmp_path, wrong_signer=True)
    _, hwid, tcb = vcek.parse_url(URL)
    with pytest.raises(subprocess.CalledProcessError):
        vcek.validate_certificate(der, hwid, tcb, root, ask, tmp_path)


@pytest.mark.parametrize("url", [URL.replace("https:", "http:"), URL.replace("kdsintf.amd.com", "evil.test"),
                                URL + "&blSPL=2", URL.replace("ucodeSPL=240", "ucodeSPL=256"), URL + "#fragment"])
def test_download_rejects_foreign_or_ambiguous_urls(url):
    with pytest.raises(ValueError): vcek.parse_url(url)


def test_collection_fails_when_a_second_socket_is_missing(tmp_path, monkeypatch):
    calls = []
    def output(command, **kwargs):
        calls.append(command)
        return json.dumps({"metadata": {"labels": {"amd.feature.node.kubernetes.io/snp": "true"}}}) if "get" in command else json.dumps({
            "schemaVersion": 1, "firmwareIdentityCount": 1, "urls": [URL]})
    monkeypatch.setattr(vcek.subprocess, "check_output", output)
    path = tmp_path / "urls"
    with pytest.raises(ValueError, match="chip count"):
        vcek.collect(SimpleNamespace(node=["selected-node"], expected_chips=2, output=path))
    assert not path.exists()
    assert calls[0] == ["oc", "get", "node", "selected-node", "-o", "json"]


def test_collection_reads_all_explicit_host_identities_without_host_install(tmp_path, monkeypatch):
    other = URL.replace(HWID, "cd" * 64)
    def output(command, **kwargs):
        if "get" in command:
            return json.dumps({"metadata": {"labels": {"amd.feature.node.kubernetes.io/snp": "true"}}})
        assert command[:8] == ["oc", "debug", "node/selected-node", "--", "chroot", "/host", "python3", "-c"]
        return json.dumps({"schemaVersion": 1, "firmwareIdentityCount": 2, "urls": [URL, other]})
    monkeypatch.setattr(vcek.subprocess, "check_output", output)
    path = tmp_path / "urls"
    vcek.collect(SimpleNamespace(node=["selected-node"], expected_chips=2, output=path))
    assert path.read_text().splitlines() == sorted([URL, other])


def test_packaging_rejects_modified_cache(tmp_path):
    (tmp_path / HWID).mkdir()
    (tmp_path / HWID / "vcek.der").write_bytes(b"tampered")
    (tmp_path / "manifest.json").write_text(json.dumps({"schemaVersion": 1, "chips": [
        {"hwid": HWID, "file": HWID + "/vcek.der", "sha256": "0" * 64}]}))
    with pytest.raises(ValueError, match="changed"):
        vcek.package(SimpleNamespace(directory=tmp_path, vault_prefix="hub/certificates",
                                     output=tmp_path / "values", vault_data=tmp_path / "vault"))
