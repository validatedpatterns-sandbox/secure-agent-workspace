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
    """The credential proxy's copy of every shipped profile (the hosts it binds
    each key to at render time), as exact copies kept by scripts/saw-profile-catalog.py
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
def test_one_configmap_serves_the_shipped_and_the_deployment_profiles():
    """The governance-policy chart is the only place a profile is defined:
    profiles/*.yaml and the deploymentProfiles value, in one ConfigMap."""
    result = run_helm([HELM, "template", "policy-test", str(POLICY_CHART)],
                      capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    config = next(doc for doc in yaml.safe_load_all(result.stdout)
                  if doc and doc["kind"] == "ConfigMap"
                  and doc["metadata"]["name"] == "governance-interceptor-profiles")
    values = yaml.safe_load((POLICY_CHART / "values.yaml").read_text())
    expected = ({path.name for path in PROFILES.glob("*.yaml")}
                | {f"{pid}.yaml" for pid in values["deploymentProfiles"]})
    assert set(config["data"]) == expected
    served = yaml.safe_load(config["data"]["custom-inference.yaml"])
    assert served == values["deploymentProfiles"]["custom-inference"]


@pytest.mark.ci_external
def test_deployment_profiles_are_complete_and_do_not_shadow_shipped_ones():
    shipped = {p.stem for p in PROFILES.glob("*.yaml")}
    values = yaml.safe_load((POLICY_CHART / "values.yaml").read_text())
    overrides = yaml.safe_load((ROOT / "overrides/governance-profiles.yaml").read_text())
    new = {pid: doc for pid, doc in overrides["deploymentProfiles"].items()
           if pid not in values["deploymentProfiles"]}
    for pid, doc in {**values["deploymentProfiles"], **new}.items():
        assert doc["id"] == pid and pid not in shipped, pid
        assert doc["endpoints"] and all(
            {"host", "port", "protocol", "enforcement"} <= set(e) for e in doc["endpoints"]), pid
        assert all(c.get("env_vars") for c in doc["credentials"]), (
            f"{pid}: each credential needs env_vars (the installer passes the key through it)")
    # The default stays a placeholder: no real host ships with the chart.
    assert values["deploymentProfiles"]["custom-inference"]["endpoints"][0]["host"] == \
        "api.inference.example.com"


@pytest.mark.ci_external
@pytest.mark.skipif(not HELM, reason="helm is not installed")
@pytest.mark.parametrize("args, error", [
    (["--set", "deploymentProfiles.slack.id=slack",
      "--set", "deploymentProfiles.slack.endpoints[0].host=x"], "a shipped profile has this id"),
    (["--set", "deploymentProfiles.mine.id=other",
      "--set", "deploymentProfiles.mine.endpoints[0].host=x"], 'its id must be "mine"'),
    (["--set", "deploymentProfiles.mine.id=mine"], "endpoints are required"),
    (["--set", "deploymentProfiles.Bad.id=Bad",
      "--set", "deploymentProfiles.Bad.endpoints[0].host=x"], "not a valid profile id"),
    # A host alone: port, protocol and enforcement are required too.
    (["--set", "deploymentProfiles.mine.id=mine",
      "--set", "deploymentProfiles.mine.endpoints[0].host=x"],
     "deploymentProfiles.mine.endpoints[0]: port is required"),
    (["--set", "deploymentProfiles.mine.id=mine",
      "--set", "deploymentProfiles.mine.endpoints[0].host=x",
      "--set", "deploymentProfiles.mine.endpoints[0].port=443",
      "--set", "deploymentProfiles.mine.endpoints[0].protocol=rest"],
     "deploymentProfiles.mine.endpoints[0]: enforcement is required"),
    # 20 characters: the installer allows 19 (OPENSHELL_NAME_LIMIT).
    (["--set", "deploymentProfiles.production-inference.id=production-inference",
      "--set", "deploymentProfiles.production-inference.endpoints[0].host=x"],
     '"production-inference" is 20 characters; a profile id is at most 19'),
])
def test_a_bad_deployment_profile_fails_the_render(args, error):
    result = run_helm([HELM, "template", "policy-test", str(POLICY_CHART), *args],
                      capture_output=True, text=True)
    assert result.returncode != 0 and error in result.stderr


@pytest.mark.ci_external
@pytest.mark.skipif(not HELM, reason="helm is not installed")
def test_a_profile_id_at_the_installer_limit_renders():
    pid = "prod-inference-1234"
    assert len(pid) == 19
    endpoint = f"deploymentProfiles.{pid}.endpoints[0]"
    result = run_helm([HELM, "template", "policy-test", str(POLICY_CHART),
                       "--set", f"deploymentProfiles.{pid}.id={pid}",
                       "--set", f"{endpoint}.host=x", "--set", f"{endpoint}.port=443",
                       "--set", f"{endpoint}.protocol=rest", "--set", f"{endpoint}.enforcement=enforce"],
                      capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert f"{pid}.yaml:" in result.stdout


def test_the_chart_id_limit_is_the_installers():
    """Helm and the installer refuse the same ids, and every shipped profile
    fits too."""
    import re
    core = (ROOT / "charts/openshell-saw/files/installer/saw_core.py").read_text()
    limit = int(re.search(r"^OPENSHELL_NAME_LIMIT = (\d+)$", core, re.M).group(1))
    template = (POLICY_CHART / "templates/configmap.yaml").read_text()
    assert f"{{{{- $idLimit := {limit} }}}}" in template
    assert all(len(p.stem) <= limit for p in PROFILES.glob("*.yaml"))


@pytest.mark.ci_external
def test_nothing_else_defines_or_mounts_profiles():
    """No overrides directory, no second ConfigMap, no extra application: the
    deployment's own profiles are values of the governance-policy chart."""
    assert not (ROOT / "overrides/governance-profiles").is_dir()
    assert not (PROFILES / "examples").exists()
    deployment = (ROOT / "charts/governance-interceptor/templates/deployment.yaml").read_text()
    assert "governance-interceptor-profiles" in deployment and "projected:" not in deployment
    apps = yaml.safe_load((ROOT / "values-prod.yaml").read_text())["clusterGroup"]["applications"]
    assert "governance-extra-profiles" not in apps
    assert apps["governance-policy"]["extraValueFiles"] == ["/overrides/governance-profiles.yaml"]
    overrides = yaml.safe_load((ROOT / "overrides/governance-profiles.yaml").read_text())
    assert set(overrides) == {"deploymentProfiles"}


@pytest.mark.ci_external
@pytest.mark.skipif(not HELM, reason="helm is not installed")
def test_the_deployment_values_file_renders_with_the_chart():
    """What Argo CD renders: the chart's values plus overrides/governance-profiles.yaml."""
    result = run_helm([HELM, "template", "policy-test", str(POLICY_CHART),
                       "-f", str(ROOT / "overrides/governance-profiles.yaml")],
                      capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    docs = [d for d in yaml.safe_load_all(result.stdout) if d]
    served = next(d for d in docs if d["metadata"]["name"] == "governance-interceptor-profiles")["data"]
    overrides = yaml.safe_load((ROOT / "overrides/governance-profiles.yaml").read_text())
    for pid in overrides["deploymentProfiles"]:
        assert yaml.safe_load(served[f"{pid}.yaml"])["id"] == pid
    assert "custom-inference.yaml" in served
