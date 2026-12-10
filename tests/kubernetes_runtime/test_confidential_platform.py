"""CPU preflight is read-only and cannot substitute for attestation."""
import pytest

from saw_kubernetes.confidential import ConfidentialError, platform, settings


def node(vendor="AMD"):
    return {"metadata": {"name": "cpu-node", "labels": {
        "feature.node.kubernetes.io/cpu-model.vendor_id": vendor,
        "amd.feature.node.kubernetes.io/snp": "true"}}, "spec": {}, "status": {
        "nodeInfo": {"architecture": "amd64"}, "conditions": [{"type": "Ready", "status": "True"}]}}


def conf(hardware="amd-snp"):
    return {"enabled": True, "hardware": hardware, "airgap": False}


def test_opt_in_is_required_and_configured_values_can_be_disabled():
    assert settings({}, {})["enabled"] is False
    assert settings({"global": {"confidential": conf()}}, {"INSTALL_WITH_TRUSTEE": "false"})["enabled"] is False
    with pytest.raises(ConfidentialError, match="hardware selector"):
        settings({}, {"INSTALL_WITH_TRUSTEE": "true"})


def test_environment_and_values_have_the_same_contract():
    assert settings({}, {"INSTALL_WITH_TRUSTEE": "true", "CONFIDENTIAL_HARDWARE": "intel-tdx",
                         "CONFIDENTIAL_AIRGAP": "true"}) == conf("intel-tdx") | {"airgap": True}


@pytest.mark.parametrize("version", [None, "4.21.24", "not-a-version"])
def test_preflight_refuses_old_or_unknown_versions_without_mutating(version):
    with pytest.raises(ConfidentialError, match="4.22"):
        platform(conf(), version, [node()])


def test_wrong_cpu_or_architecture_cannot_pass_the_profile():
    with pytest.raises(ConfidentialError, match="no Ready"):
        platform(conf("intel-tdx"), "4.22.24", [node()])
    n = node(); n["status"]["nodeInfo"]["architecture"] = "arm64"
    with pytest.raises(ConfidentialError, match="no Ready"):
        platform(conf(), "4.22.24", [n])


@pytest.mark.parametrize("handler", ["kata", "runc", "kata-tdx"])
def test_a_misnamed_runtime_cannot_pass_as_snp(handler):
    with pytest.raises(ConfidentialError, match="RuntimeClass"):
        platform(conf(), "4.22.24", [node()], [{"metadata": {"name": "kata-cc"}, "handler": handler}], ready=True)


def test_successful_preflight_is_explicitly_not_attestation_qualification():
    result = platform(conf(), "4.22.24", [node()],
                      [{"metadata": {"name": "kata-cc"}, "handler": "kata-snp"}], ready=True)
    assert result["candidateNodes"] == ["cpu-node"]
    assert result["attestationQualified"] is False
