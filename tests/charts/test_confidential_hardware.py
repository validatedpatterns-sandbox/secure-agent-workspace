"""Exercise real hardware renders: default-off, native, TDX offline, and Azure."""
from pathlib import Path
import base64
import subprocess
import tomllib

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]


def render(hardware, *options, enabled="true"):
    result = subprocess.run(["helm", "template", "saw-kata", str(ROOT / "charts/saw-kata"),
                             "--namespace", "openshift-sandboxed-containers-operator",
                             "--set", "global.confidential.enabled=" + enabled,
                             "--set-string", "global.confidential.hardware=" + hardware, *options],
                            capture_output=True, text=True)
    return result, [d for d in yaml.safe_load_all(result.stdout) if d]


@pytest.mark.parametrize("hardware", ["amd-snp", "intel-tdx", "azure-peerpods"])
def test_disabled_hardware_does_not_activate_any_component(hardware):
    result, docs = render(hardware, enabled="false")
    assert result.returncode == 0, result.stderr
    assert docs == []


@pytest.mark.parametrize("hardware", ["amd-snp", "intel-tdx"])
def test_native_profile_uses_local_eligible_nodes_and_keeps_workload_class(hardware):
    result, docs = render(hardware)
    assert result.returncode == 0, result.stderr
    config, = [d for d in docs if d["kind"] == "KataConfig"]
    assert config["spec"]["enablePeerPods"] is False
    assert config["spec"]["checkNodeEligibility"] is True
    assert next(d for d in docs if d["kind"] == "RuntimeClass")["handler"] == "kata"
    assert any(d["kind"] == "NodeFeatureDiscovery" for d in docs)
    rules = next(d for d in docs if d["kind"] == "NodeFeatureRule")
    assert {r["name"] for r in rules["spec"]["rules"]} >= {"runtime.kata", "amd.sev-snp", "intel.tdx"}
    assert not any(d["kind"] == "ConfigMap" and d["metadata"]["name"] == "peer-pods-cm" for d in docs)
    # The operator owns the actual confidential runtime. A fake alias must not
    # turn a non-confidential handler into kata-cc.
    assert not any(d["kind"] == "RuntimeClass" and d["metadata"]["name"] == "kata-cc" for d in docs)


def test_snp_has_no_intel_services_or_intel_kernel_arguments():
    result, docs = render("amd-snp")
    assert result.returncode == 0, result.stderr
    assert not any(d["kind"] in {"SgxDevicePlugin", "TdxQuoteGenerationService", "ExternalSecret"} for d in docs)
    machine, = [d for d in docs if d["kind"] == "MachineConfig"]
    assert "kernelArguments" not in machine["spec"]
    assert "kvm_intel" not in str(machine)
    files = machine["spec"]["config"]["storage"]["files"]
    assert len(files) == 2
    assert base64.b64decode(files[0]["contents"]["source"].split(",")[1]) == b"vhost_vsock\n"


@pytest.mark.parametrize("hardware,runtime", [("amd-snp", "kata-snp"), ("intel-tdx", "kata-tdx")])
def test_native_guest_pull_has_a_bounded_container_creation_window(hardware, runtime):
    result, docs = render(hardware)
    assert result.returncode == 0, result.stderr
    machine, = [d for d in docs if d["kind"] == "MachineConfig"]
    files = machine["spec"]["config"]["storage"]["files"]
    timeout, = [f for f in files if f["path"] ==
                f"/etc/kata-containers/{runtime}/config.d/95-saw-container-create-timeout"]
    assert timeout["mode"] == 0o644
    config = tomllib.loads(base64.b64decode(timeout["contents"]["source"].split(",")[1]).decode())
    assert config == {"runtime": {"create_container_timeout": 900}}
    assert not any("kata-snp-nvidia-gpu" in f["path"] for f in files)


@pytest.mark.parametrize("airgap", ["true", "false"])
def test_tdx_platform_registration_and_offline_secret_gating(airgap):
    result, docs = render("intel-tdx", "--set", "global.confidential.airgap=" + airgap)
    assert result.returncode == 0, result.stderr
    service = next(d for d in docs if d["kind"] == "TdxQuoteGenerationService")
    assert "namespace" not in service["metadata"]  # cluster-scoped operator API
    assert set(service["spec"]["platformRegistration"]) == ({"Offline"} if airgap == "true" else {"Online"})
    assert sum(d["kind"] == "ExternalSecret" for d in docs) == int(airgap == "false")
    machine = next(d for d in docs if d["kind"] == "MachineConfig")
    assert "kvm_intel.tdx=1" in machine["spec"]["kernelArguments"]
    dropin = machine["spec"]["config"]["storage"]["files"][1]
    assert b"tdx_quote_generation_service_socket_port=0" in base64.b64decode(dropin["contents"]["source"].split(",")[1])
    binding = next(d for d in docs if d["kind"] == "RoleBinding")
    assert binding["metadata"]["namespace"] == binding["subjects"][0]["namespace"] == "intel-dcap-operator-system"
    assert binding["subjects"][0]["name"] == "intel-tdx-dcap-qgs"


def test_single_node_reuses_nfd_and_targets_only_master_pool():
    result, docs = render("amd-snp", "-f", str(ROOT / "overrides/confidential-single-node.example.yaml"))
    assert result.returncode == 0, result.stderr
    assert not any(d["kind"] == "NodeFeatureDiscovery" for d in docs)
    config = next(d for d in docs if d["kind"] == "KataConfig")
    assert config["spec"]["kataConfigPoolSelector"] == {"matchLabels": {"node-role.kubernetes.io/master": ""}}
    runtime = next(d for d in docs if d["kind"] == "RuntimeClass")
    assert "node-role.kubernetes.io/master" in runtime["scheduling"]["nodeSelector"]
    assert "node-role.kubernetes.io/kata-oc" not in runtime["scheduling"]["nodeSelector"]
    machine, = [d for d in docs if d["kind"] == "MachineConfig"]
    assert machine["metadata"]["labels"]["machineconfiguration.openshift.io/role"] == "master"


@pytest.mark.parametrize("setting", ["peerPods.initdata=synthetic-initdata", "peerPods.perPodInitdata=true"])
def test_azure_remains_peer_pods_and_preserves_uploaded_image_id(setting):
    result, docs = render("azure-peerpods", "--set", setting,
                          "--set", "peerPods.azure.resourceGroup=example", "--set", "peerPods.azure.region=westus",
                          "--set", "peerPods.azure.subnetID=/example/subnet", "--set", "peerPods.azure.nsgID=/example/nsg",
                          "--set", "peerPods.azure.imageID=/example/image")
    assert result.returncode == 0, result.stderr
    config = next(d for d in docs if d["kind"] == "KataConfig")
    assert config["spec"]["enablePeerPods"] is True
    assert not any(d["kind"] in {"MachineConfig", "NodeFeatureDiscovery", "NodeFeatureRule", "SgxDevicePlugin"} for d in docs)
    peer = next(d for d in docs if d["kind"] == "ConfigMap" and d["metadata"]["name"] == "peer-pods-cm")
    assert peer["data"]["CLOUD_PROVIDER"] == "azure"
    assert peer["data"]["DISABLECVM"] == "false"
    assert peer["data"]["AZURE_IMAGE_ID"] == "/example/image"
    if setting == "peerPods.perPodInitdata=true":
        assert "INITDATA" not in peer["data"]
    else:
        assert peer["data"]["INITDATA"] == "synthetic-initdata"


@pytest.mark.parametrize("options", [[], ["--set", "peerPods.perPodInitdata=true,peerPods.initdata=other"]])
def test_azure_requires_an_unambiguous_initdata_source(options):
    result, _ = render("azure-peerpods", "--set", "peerPods.azure.resourceGroup=example,peerPods.azure.region=westus",
                       "--set", "peerPods.azure.subnetID=/example/subnet,peerPods.azure.nsgID=/example/nsg", *options)
    assert result.returncode != 0
    assert "select exactly one" in result.stderr


@pytest.mark.parametrize("hardware", ["gpu", "AMD", "unknown"])
def test_unknown_hardware_is_rejected(hardware):
    result, _ = render(hardware)
    assert result.returncode != 0


def test_peerpods_cannot_bypass_the_global_opt_in():
    result, _ = render("amd-snp", "--set", "peerPods.enabled=true")
    assert result.returncode != 0
    assert "peerPods requires" in result.stderr


@pytest.mark.parametrize("hardware", ["amd-snp", "intel-tdx", "azure-peerpods"])
def test_scoped_hardware_overlay_has_only_required_operator_graph(hardware):
    doc = yaml.safe_load((ROOT / f"overrides/values-confidential-{hardware}.yaml").read_text())
    assert "enabled" not in doc
    group = doc["clusterGroup"]
    operators = group.get("subscriptions", {})
    assert ("nfd" in operators) == (hardware != "azure-peerpods")
    assert ("intel-tdx-dcap" in operators) == (hardware == "intel-tdx")
    assert not any("gpu" in key for key in operators)
    for app in group["applications"].values():
        assert {p["name"] for p in app["overrides"]} == {
            "global.confidential.enabled", "global.confidential.hardware", "global.confidential.airgap"}
