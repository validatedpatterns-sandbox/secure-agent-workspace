"""Measured initdata must match the actual hardware register/verifier claim."""
import hashlib
import importlib.util
from pathlib import Path
import ssl

import pytest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("confidential_initdata", ROOT / "scripts/confidential-initdata.py")
initdata = importlib.util.module_from_spec(spec)
spec.loader.exec_module(initdata)


@pytest.mark.parametrize("hardware,width", [("amd-snp", 32), ("intel-tdx", 48), ("azure-peerpods", 32)])
def test_manifest_matches_platform_register(hardware, width):
    ca = ssl.DER_cert_to_PEM_cert(ssl.create_default_context().get_ca_certs(binary_form=True)[0])
    policy = 'package agent_policy\ndefault CreateContainerRequest := false\n'
    raw, manifest = initdata.generate(hardware, "https://kbs.example.test", ca, policy,
                                     hashlib.sha256(policy.encode()).hexdigest())
    digest = hashlib.sha256(raw).digest()
    claim = bytes.fromhex(manifest["initData"])
    assert len(claim) == width
    if hardware == "amd-snp":
        assert claim == digest
    elif hardware == "intel-tdx":
        assert claim[:32] == digest
        assert claim[32:] == bytes(16)
    else:
        assert claim == hashlib.sha256(bytes(32) + digest).digest()
