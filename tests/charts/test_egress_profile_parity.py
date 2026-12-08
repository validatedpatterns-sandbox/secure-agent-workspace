"""Keep the shipped governance profiles and the VM's hostname allowlist aligned."""

import shutil
import subprocess
from pathlib import Path

import pytest
from helm_cache import run_helm
import yaml

ROOT = Path(__file__).resolve().parents[2]
PROFILES = ROOT / "charts/governance-policy/profiles"
SAW_COPIES = ROOT / "charts/openshell-saw/files/provider-profiles"
SAW_VALUES = ROOT / "charts/openshell-saw/values.yaml"
POLICY_CHART = ROOT / "charts/governance-policy"
SAW_CHART = ROOT / "charts/openshell-saw"
TOPOLOGY_FIXTURE = ROOT / "tests/fixtures/saw-network-topology.yaml"
HELM = shutil.which("helm")

REGISTRY_HOSTS = {
    "quay.io", "cdn.quay.io", "ghcr.io", "pkg-containers.githubusercontent.com",
    "registry.fedoraproject.org",
    *(f"cdn{i:02d}.quay.io" for i in range(1, 7)),
}
# The personal-assistant demo uses Gmail; its profile is not shipped here.
ALLOW_EXCEPTIONS = {"gmail.googleapis.com": "personal-assistant demo; its profile is not shipped here"}
UNEXPRESSIBLE_WILDCARDS = {"*-aiplatform.googleapis.com"}


def profile_endpoints():
    return {path.name: (yaml.safe_load(path.read_text()) or {}).get("endpoints") or []
            for path in sorted(PROFILES.glob("*.yaml"))}


def allowlist():
    return yaml.safe_load(SAW_VALUES.read_text())["egress"]["allow"]


@pytest.mark.ci_external
def test_profile_directory_is_not_empty():
    assert list(PROFILES.glob("*.yaml")), "governance profiles disappeared"


@pytest.mark.ci_external
def test_every_exact_profile_host_is_allowed():
    hosts = {endpoint["host"] for endpoints in profile_endpoints().values()
             for endpoint in endpoints if "*" not in endpoint["host"]}
    missing = hosts - set(allowlist())
    assert not missing, "add these profile hosts to charts/openshell-saw/values.yaml egress.allow: " + ", ".join(sorted(missing))


@pytest.mark.ci_external
@pytest.mark.skipif(not HELM, reason="helm is not installed")
def test_profile_ports_match_firewall_and_network_policy():
    result = run_helm(
        [HELM, "template", "saw-test", str(SAW_CHART), "-n", "saw-test",
         "-f", str(TOPOLOGY_FIXTURE),
         "-f", str(ROOT / "tests/fixtures/credential-proxy-values.yaml")], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    rendered = [doc for doc in yaml.safe_load_all(result.stdout) if doc]
    firewall = next(doc for doc in rendered if doc["kind"] == "EgressFirewall")
    vm_policy = next(doc for doc in rendered if doc["kind"] == "NetworkPolicy"
                     and doc["metadata"]["name"] == "saw-vm")
    host_ports = {(rule["to"]["dnsName"], port["port"])
                  for rule in firewall["spec"]["egress"]
                  if rule["type"] == "Allow" and "dnsName" in rule["to"]
                  for port in rule["ports"]}
    outside = next(rule for rule in vm_policy["spec"]["egress"]
                   if rule["to"][0].get("ipBlock", {}).get("cidr") == "0.0.0.0/0")
    outside_ports = {port["port"] for port in outside["ports"]}
    bad = [(name, endpoint["host"], endpoint.get("port"))
           for name, endpoints in profile_endpoints().items() for endpoint in endpoints
           if "*" not in endpoint["host"] and
           ((endpoint["host"], endpoint.get("port")) not in host_ports or
            endpoint.get("port") not in outside_ports)]
    assert not bad, ("profile endpoints must match rendered EgressFirewall hostname ports "
                     "and the VM outside NetworkPolicy ports: " + repr(bad))


@pytest.mark.ci_external
def test_wildcards_are_reviewed_explicitly():
    wild = {endpoint["host"] for endpoints in profile_endpoints().values()
            for endpoint in endpoints if "*" in endpoint["host"]}
    assert wild == UNEXPRESSIBLE_WILDCARDS, (
        "review wildcard profile hosts in tests/charts/test_egress_profile_parity.py and "
        "list each concrete hostname in charts/openshell-saw/values.yaml egress.extraAllow: "
        + repr(sorted(wild ^ UNEXPRESSIBLE_WILDCARDS)))
    assert not any("*" in host for host in allowlist())


@pytest.mark.ci_external
def test_allowlist_has_no_unexplained_reverse_drift():
    hosts = {endpoint["host"] for endpoints in profile_endpoints().values()
             for endpoint in endpoints if "*" not in endpoint["host"]}
    allowed = allowlist()
    assert len(allowed) == len(set(allowed)), "remove duplicate hosts from charts/openshell-saw/values.yaml egress.allow"
    unexplained = set(allowed) - hosts - REGISTRY_HOSTS - ALLOW_EXCEPTIONS.keys()
    assert not unexplained, (
        "remove these hosts from charts/openshell-saw/values.yaml egress.allow or "
        "document why they are needed in ALLOW_EXCEPTIONS: " + ", ".join(sorted(unexplained)))


@pytest.mark.ci_external
def test_installer_profile_copies_mirror_governance_policy():
    """The installer ships every governance profile (the gateway's catalog
    with governance off), as exact copies kept by scripts/saw-profile-catalog.py
    (`make catalog`; the pre-commit hook and the Profile catalog workflow run
    it). A hand-maintained subset left github and web-search out (found in
    review)."""
    copies = {p.name: p.read_text() for p in SAW_COPIES.glob("*.yaml")}
    shipped = {p.name: p.read_text() for p in PROFILES.glob("*.yaml")}
    assert set(copies) == set(shipped), "run `make catalog`"
    for name, text in shipped.items():
        assert copies[name] == text, f"run `make catalog` ({name} differs)"
    assert not (SAW_COPIES / "examples").exists()


@pytest.mark.ci_external
@pytest.mark.skipif(not HELM, reason="helm is not installed")
def test_profile_configmap_keys_match_files():
    result = run_helm([HELM, "template", "policy-test", str(POLICY_CHART)],
                            capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    config = next(doc for doc in yaml.safe_load_all(result.stdout)
                  if doc and doc["kind"] == "ConfigMap"
                  and doc["metadata"]["name"] == "governance-interceptor-profiles")
    expected = {path.name for path in PROFILES.glob("*.yaml")}
    assert set(config["data"]) == expected, (
        "charts/governance-policy/templates/configmap.yaml must include exactly "
        f"charts/governance-policy/profiles/*.yaml: expected {sorted(expected)}, "
        f"got {sorted(config['data'])}")


# --- a deployment's own profiles (overrides/governance-profiles) -------------

EXTRA_DIR = ROOT / "overrides/governance-profiles"
INTERCEPTOR_DEPLOYMENT = ROOT / "charts/governance-interceptor/templates/deployment.yaml"


def extra_profiles():
    """The profiles a deployment publishes through its kustomization."""
    kustomization = yaml.safe_load((EXTRA_DIR / "kustomization.yaml").read_text()) or {}
    gens = kustomization.get("configMapGenerator") or []
    files = []
    for gen in gens:
        assert gen["name"] == "governance-interceptor-extra-profiles"
        files += gen.get("files") or []
    files = files or [p.name for p in EXTRA_DIR.glob("*.yaml") if p.name != "kustomization.yaml"]
    return {name: yaml.safe_load((EXTRA_DIR / name).read_text()) for name in files}


@pytest.mark.ci_external
def test_the_shipped_kustomization_publishes_the_custom_inference_profile():
    kustomization = yaml.safe_load((EXTRA_DIR / "kustomization.yaml").read_text()) or {}
    generator, = kustomization["configMapGenerator"]
    assert generator["name"] == "governance-interceptor-extra-profiles"
    # custom-inference first; a deployment adds its own profiles after it.
    assert generator["files"][0] == "custom-inference.yaml"
    assert all((EXTRA_DIR / name).is_file() for name in generator["files"])


@pytest.mark.ci_external
def test_extra_profiles_are_complete_and_do_not_shadow_shipped_ones():
    shipped = {p.stem for p in PROFILES.glob("*.yaml")}
    for name, doc in extra_profiles().items():
        assert doc["id"] == Path(name).stem, f"{name}: the file is named after its id"
        assert doc["id"] not in shipped, f"{name}: a shipped profile has this id"
        assert doc["endpoints"] and all(
            {"host", "port", "protocol", "enforcement"} <= set(e) for e in doc["endpoints"]), name
        assert all(c.get("env_vars") for c in doc["credentials"]), (
            f"{name}: each credential needs env_vars (the installer passes the key through it)")


@pytest.mark.ci_external
def test_the_interceptor_mounts_the_extra_profiles_next_to_the_shipped_ones():
    text = INTERCEPTOR_DEPLOYMENT.read_text()
    assert "projected:" in text and "governance-interceptor-profiles" in text
    assert "{{ .Values.extraProfilesConfigMap }}" in text and "optional: true" in text
    values = yaml.safe_load((ROOT / "charts/governance-interceptor/values.yaml").read_text())
    assert values["extraProfilesConfigMap"] == "governance-interceptor-extra-profiles"


@pytest.mark.ci_external
def test_the_pattern_deploys_the_extra_profiles_directory():
    apps = yaml.safe_load((ROOT / "values-prod.yaml").read_text())["clusterGroup"]["applications"]
    app = apps["governance-extra-profiles"]
    assert app["path"] == "overrides/governance-profiles" and app["kustomize"] is True
    assert app["namespace"] == "openshell-agents"


EXAMPLES = PROFILES / "examples"


@pytest.mark.ci_external
def test_the_chart_example_profile_is_not_vended_but_is_what_overrides_copies():
    example = yaml.safe_load((EXAMPLES / "custom-inference.yaml").read_text())
    assert example["id"] == "custom-inference" and example["endpoints"][0]["host"]
    # Not part of the shipped catalog: the template globs profiles/*.yaml only.
    assert "examples" not in {p.parent.name for p in PROFILES.glob("*.yaml")}
    template = (POLICY_CHART / "templates/configmap.yaml").read_text()
    assert 'Files.Glob "profiles/*.yaml"' in template
    # The deployment copy differs from the example only in where it points.
    copy = yaml.safe_load((EXTRA_DIR / "custom-inference.yaml").read_text())
    strip = lambda d: {k: v for k, v in d.items() if k != "endpoints"}
    assert strip(copy) == strip(example)
    assert [sorted(e) for e in copy["endpoints"]] == [sorted(e) for e in example["endpoints"]]
