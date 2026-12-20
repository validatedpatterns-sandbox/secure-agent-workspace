"""NetworkPolicy isolation and EgressFirewall port parity for each SAW."""

import ipaddress
import shutil
import subprocess
from pathlib import Path

import pytest
from helm_cache import run_helm
import yaml

ROOT = Path(__file__).resolve().parents[2]
CHART = ROOT / "charts/openshell-saw"
HELM = shutil.which("helm")
pytestmark = pytest.mark.skipif(not HELM, reason="helm is not installed")


# The hooks' API rule: the EgressFirewall narrows it to the control-plane nodes.
API_RULE = {"type": "Allow", "to": {"nodeSelector": {"matchLabels": {
    "node-role.kubernetes.io/control-plane": ""}}},
    "ports": [{"protocol": "TCP", "port": 6443}]}
HOOK_EGRESS = [{"to": [{"ipBlock": {"cidr": "0.0.0.0/0", "except": ["169.254.0.0/16"]}}],
                "ports": [{"protocol": "TCP", "port": 443}, {"protocol": "TCP", "port": 6443}]}]


def helm_template(*args):
    return run_helm(
        [HELM, "template", "saw-test", str(CHART), "-n", "saw-alice",
         "-f", str(ROOT / "tests/fixtures/credential-proxy-values.yaml"),
         "--set", "sandboxName=saw-test", *args],
        capture_output=True, text=True,
    )


def render(*args):
    result = helm_template(*args)
    assert result.returncode == 0, result.stderr
    return {(doc["kind"], doc["metadata"]["name"]): doc
            for doc in yaml.safe_load_all(result.stdout) if doc}


def rejected(tmp_path, value, message):
    path = tmp_path / "bad.yaml"
    path.write_text(yaml.safe_dump({"networkPolicy": value}))
    result = helm_template("-f", str(path))
    assert result.returncode != 0, value
    assert message in result.stderr, result.stderr


def policies(docs):
    return {name: doc for (kind, name), doc in docs.items() if kind == "NetworkPolicy"}


def by_port(rules, port, protocol="TCP"):
    return [rule for rule in rules if {"port": port, "protocol": protocol} in rule.get("ports", [])]


def only_peer(rule):
    assert len(rule["to"]) == 1
    return rule["to"][0]


@pytest.mark.ci_external
def test_default_deny_and_policy_scopes():
    docs = render()
    ps = policies(docs)
    assert set(ps) == {"saw-default-deny", "saw-vm", "saw-credential-proxy",
                       "saw-cdi-import", "saw-cleanup-hook", "saw-credential-proxy-ca-hook"}
    for doc in ps.values():
        assert doc["apiVersion"] == "networking.k8s.io/v1"
        assert "namespace" not in doc["metadata"]
        if doc["metadata"]["name"] != "saw-credential-proxy-ca-hook":
            assert doc["metadata"]["annotations"]["argocd.argoproj.io/sync-wave"] == "-1"
            assert doc["metadata"]["labels"]["app.kubernetes.io/part-of"] == "openshell-cnv-fedora"
    assert ps["saw-default-deny"]["spec"] == {
        "podSelector": {}, "policyTypes": ["Ingress", "Egress"]}
    vm_labels = docs[("VirtualMachine", "saw-test")]["spec"]["template"]["metadata"]["labels"]
    assert vm_labels["openshell.pattern/role"] == "gateway"
    assert ps["saw-vm"]["spec"]["podSelector"]["matchLabels"] == {
        "openshell.pattern/role": vm_labels["openshell.pattern/role"]}
    vm_ingress = ps["saw-vm"]["spec"]["ingress"]
    assert by_port(vm_ingress, 22) == [{"from": [{
        "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "openshift-cnv"}},
        "podSelector": {"matchLabels": {"kubevirt.io": "virt-api"}}}],
        "ports": [{"protocol": "TCP", "port": 22}]}]
    assert ps["saw-cdi-import"]["spec"]["podSelector"] == {
        "matchLabels": {"app": "containerized-data-importer"}}
    assert ps["saw-cleanup-hook"]["spec"]["podSelector"] == {
        "matchLabels": {"openshell.pattern/role": "cleanup"}}
    assert ps["saw-cleanup-hook"]["spec"]["policyTypes"] == ["Egress"]
    assert ps["saw-cleanup-hook"]["spec"]["egress"] == HOOK_EGRESS
    assert ps["saw-credential-proxy-ca-hook"]["spec"]["egress"] == HOOK_EGRESS
    proxy_egress = ps["saw-credential-proxy"]["spec"]["egress"]
    assert all(rule in proxy_egress for rule in HOOK_EGRESS)
    assert not by_port(proxy_egress, 18081)
    assert not by_port(ps["saw-vm"]["spec"]["egress"], 6443)
    assert docs[("Pod", "saw-test-cleanup")]["metadata"]["labels"]["openshell.pattern/role"] == "cleanup"
    assert docs[("Pod", "saw-test-cleanup")]["spec"]["activeDeadlineSeconds"] == 240
    script = docs[("Pod", "saw-test-cleanup")]["spec"]["containers"][0]["command"][-1]
    assert "--connect-timeout 5 --max-time 20" in script
    assert "returned HTTP" in script and "|| true" not in script.split("for pvc in")[1]
    shell = subprocess.run(["bash", "-n"], input=script, capture_output=True, text=True)
    assert shell.returncode == 0, shell.stderr


@pytest.mark.ci_external
def test_json_number_api_port_renders_as_integer():
    docs = render("--set-json", "kubernetesApi.port=6444")
    assert {**API_RULE, "ports": [{"protocol": "TCP", "port": 6444}]} in (
        docs[("EgressFirewall", "default")]["spec"]["egress"])
    hook = policies(docs)["saw-cleanup-hook"]["spec"]["egress"]
    assert hook[0]["ports"] == [{"protocol": "TCP", "port": 443}, {"protocol": "TCP", "port": 6444}]


@pytest.mark.ci_external
def test_cleanup_api_firewall_exception_survives_network_policy_rollback():
    def firewall_rules(*args):
        return render(*args)[("EgressFirewall", "default")]["spec"]["egress"]
    assert firewall_rules().count(API_RULE) == 1
    assert API_RULE in firewall_rules("--set", "networkPolicy.enabled=false")
    assert API_RULE in firewall_rules("--set", "cleanupOnDelete=false")


@pytest.mark.ci_external
def test_standalone_chart_needs_no_cluster_addresses(tmp_path):
    bare = run_helm([HELM, "template", "saw-test", str(CHART), "-n", "saw-alice",
                     "-f", str(ROOT / "tests/fixtures/credential-proxy-values.yaml")],
                    capture_output=True, text=True)
    assert bare.returncode == 0, bare.stderr
    assert "clusterNetworkCIDRs" not in bare.stdout and "cleanupApi" not in bare.stdout
    for overlay, error in (
        ({"kubernetesApi": {"to": []}}, "kubernetesApi.to must list"),
        ({"kubernetesApi": {"to": [{"dnsName": "api.example.net",
                                    "cidrSelector": "192.0.2.10/32"}]}}, "exactly one of"),
        ({"kubernetesApi": {"to": [{"podSelector": {}}]}}, "exactly one of"),
        ({"kubernetesApi": {"port": 65536}}, "is not a TCP port"),
    ):
        path = tmp_path / "api.yaml"
        path.write_text(yaml.safe_dump(overlay))
        result = helm_template("-f", str(path))
        assert result.returncode != 0 and error in result.stderr, (overlay, result.stderr)
    assert not policies(render("--set", "networkPolicy.enabled=false"))


@pytest.mark.ci_external
def test_hosted_api_on_tcp_443_is_exactly_scoped(tmp_path):
    path = tmp_path / "hosted.yaml"
    path.write_text(yaml.safe_dump({"kubernetesApi": {
        "port": 443, "to": [{"cidrSelector": "198.51.100.20/32"}]},
        "source": {"httpURL": "https://images.example.net/disk.qcow2"}}))
    docs = render("-f", str(path))
    firewall = docs[("EgressFirewall", "default")]["spec"]["egress"]
    assert {"type": "Allow", "to": {"cidrSelector": "198.51.100.20/32"},
            "ports": [{"protocol": "TCP", "port": 443}]} in firewall
    assert not any(rule["to"].get("nodeSelector", {}).get("matchLabels", {}).get(
        "node-role.kubernetes.io/control-plane") == "" for rule in firewall[1:])
    assert policies(docs)["saw-cleanup-hook"]["spec"]["egress"][0]["ports"] == [
        {"protocol": "TCP", "port": 443}]


def tcp(*ports):
    return [{"portNumber": {"protocol": "TCP", "port": port}} for port in ports]


@pytest.mark.ci_external
def test_admin_network_policy_denies_other_pods_without_cluster_addresses(tmp_path):
    path = tmp_path / "extra.yaml"
    path.write_text(yaml.safe_dump({"networkPolicy": {"extraEgress": [
        {"to": [{"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "models"}},
                 "podSelector": {"matchLabels": {"app": "vllm"}}}],
         "ports": [{"port": 8000, "protocol": "TCP"}]},
        {"to": [{"podSelector": {"matchLabels": {"app": "mirror"}}}],
         "ports": [{"port": 8080, "endPort": 8090}, {"port": "http"}, {"protocol": "UDP"}]},
        {"to": [{"namespaceSelector": {"matchLabels": {"team": "data"}}}]},
        {"to": [{"ipBlock": {"cidr": "10.0.0.0/8", "except": ["10.1.0.0/16"]}}]}]}}))
    docs = render("-f", str(path))
    anp = docs[("AdminNetworkPolicy", "saw-vm-saw-alice")]
    assert anp["apiVersion"] == "policy.networking.k8s.io/v1alpha1"
    assert anp["metadata"]["annotations"]["argocd.argoproj.io/sync-wave"] == "-30"
    spec = anp["spec"]
    assert spec["priority"] == 72
    assert spec["subject"] == {"namespaces": {"matchLabels": {
        "kubernetes.io/metadata.name": "saw-alice"}}}
    *passed, denied = spec["egress"]
    assert denied == {"name": "other-pods", "action": "Deny", "to": [{"namespaces": {}}]}
    assert all(rule["action"] == "Pass" for rule in passed)
    rules = {rule["name"]: rule for rule in passed}
    # Every passed peer carries the NetworkPolicy's ports for it, so it can't
    # also be reached through the outside rule on 443/80.
    assert rules["credential-proxy"]["to"] == [{"pods": {
        "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "saw-alice"}},
        "podSelector": {"matchLabels": {"openshell.pattern/role": "credential-proxy"}}}}]
    assert rules["credential-proxy"]["ports"] == tcp(3128, 8081)
    assert rules["dns"]["ports"] == [{"portNumber": {"protocol": "UDP", "port": 5353}},
                                     {"portNumber": {"protocol": "TCP", "port": 5353}}]
    assert rules["registry"]["ports"] == tcp(5000)
    assert rules["ingress-controller"]["ports"] == tcp(443, 80)
    assert rules["governance"]["to"] == [{"namespaces": {"matchLabels": {
        "kubernetes.io/metadata.name": "openshell-agents"}}}]
    assert rules["governance"]["ports"] == tcp(18081)
    assert rules["extra-egress-0"]["ports"] == tcp(8000)
    assert rules["extra-egress-1"]["to"] == [{"pods": {
        "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "saw-alice"}},
        "podSelector": {"matchLabels": {"app": "mirror"}}}}]
    assert rules["extra-egress-1"]["ports"] == [
        {"portRange": {"protocol": "TCP", "start": 8080, "end": 8090}},
        {"namedPort": "http"},
        {"portRange": {"protocol": "UDP", "start": 1, "end": 65535}}]
    # No ports on the NetworkPolicy rule means every port, as there.
    assert "ports" not in rules["extra-egress-2"]
    # An ipBlock is never passed: no rule with networks, so its except can't be lost.
    assert "extra-egress-3" not in rules
    assert not any("networks" in peer for rule in passed for peer in rule["to"])
    # The namespace as a whole is not passed, only the credential proxy in it.
    assert {"namespaces": {"matchLabels": {"kubernetes.io/metadata.name": "saw-alice"}}} not in [
        peer for rule in passed for peer in rule["to"]]
    # Peers the NetworkPolicy does not name are never passed.
    trimmed = render("--set", "networkPolicy.allow.dns=false",
                     "--set", "networkPolicy.allow.internalRegistry=false",
                     "--set", "networkPolicy.allow.ingressController=false",
                     "--set", "networkPolicy.allow.governanceInterceptor=false")
    assert [rule["name"] for rule in trimmed[("AdminNetworkPolicy", "saw-vm-saw-alice")]["spec"]["egress"]] == [
        "credential-proxy", "other-pods"]
    direct = render("--set", "credentialProxy.enabled=false",
                    "--set", "networkPolicy.allow.dns=false",
                    "--set", "networkPolicy.allow.internalRegistry=false",
                    "--set", "networkPolicy.allow.ingressController=false",
                    "--set", "networkPolicy.allow.governanceInterceptor=false")
    assert [rule["name"] for rule in direct[("AdminNetworkPolicy", "saw-vm-saw-alice")]["spec"]["egress"]] == [
        "other-pods"]
    assert not any(kind == "AdminNetworkPolicy"
                   for kind, _ in render("--set", "networkPolicy.enabled=false"))
    for bad in ("100", "-1", "x"):
        result = helm_template("--set-string", f"adminNetworkPolicy.priority={bad}")
        assert result.returncode != 0 and "adminNetworkPolicy.priority" in result.stderr
    # 0 and 99 are the ends of the valid range; 0 must not fall back to "unset".
    for good in (0, 99):
        docs = render("--set", f"adminNetworkPolicy.priority={good}")
        assert docs[("AdminNetworkPolicy", "saw-vm-saw-alice")]["spec"]["priority"] == good
    result = helm_template("--set", "adminNetworkPolicy=null")
    assert result.returncode != 0 and "adminNetworkPolicy.priority" in result.stderr


@pytest.mark.ci_external
def test_hosted_api_is_allowed_only_for_proxy_and_hooks(tmp_path):
    hosted = tmp_path / "hosted.yaml"
    hosted.write_text(yaml.safe_dump({"cleanupOnDelete": True, "kubernetesApi": {
        "port": 443, "to": [{"cidrSelector": "192.0.2.10/32"}]}}))
    docs = render("-f", str(hosted))
    nps = policies(docs)
    outside = [rule for rule in nps["saw-vm"]["spec"]["egress"]
               if rule["to"][0].get("ipBlock", {}).get("cidr") == "0.0.0.0/0"]
    assert outside and all("192.0.2.10/32" in rule["to"][0]["ipBlock"]["except"] for rule in outside)
    api_rule = nps["saw-cleanup-hook"]["spec"]["egress"][0]
    assert "192.0.2.10/32" not in api_rule["to"][0]["ipBlock"]["except"]
    assert api_rule in nps["saw-credential-proxy"]["spec"]["egress"]
    firewall = docs[("EgressFirewall", "default")]["spec"]["egress"]
    assert {"type": "Allow", "to": {"cidrSelector": "192.0.2.10/32"},
            "ports": [{"protocol": "TCP", "port": 443}]} in firewall
    # A name or node selector can't be excepted, so it is refused on an outside port.
    for entry in ({"dnsName": "api.example.com"},
                  {"nodeSelector": {"matchLabels": {"node-role.kubernetes.io/control-plane": ""}}}):
        bad = tmp_path / "bad.yaml"
        bad.write_text(yaml.safe_dump({"cleanupOnDelete": True,
                                       "kubernetesApi": {"port": 443, "to": [entry]}}))
        result = helm_template("-f", str(bad))
        assert result.returncode != 0 and "cidrSelector" in result.stderr, entry
    # On the API's own port (not an outside port) a name is fine.
    ok = tmp_path / "ok.yaml"
    ok.write_text(yaml.safe_dump({"cleanupOnDelete": True,
                                  "kubernetesApi": {"port": 6443, "to": [{"dnsName": "api.example.com"}]}}))
    assert helm_template("-f", str(ok)).returncode == 0


@pytest.mark.ci_external
def test_apf_ports_only_reach_the_workspace_apf_pod():
    expected = {"podSelector": {"matchLabels": {
        "app.kubernetes.io/name": "apf", "app.kubernetes.io/instance": "saw-apf"}}}
    docs = render("--namespace", "saw-saw-test", "--set", "governance.engine=apf",
                  "--set", "credentialProxy.enabled=false",
                  "--set-string", "governance.apf.caBundle=-----BEGIN CERTIFICATE-----fixture")
    vm = policies(docs)["saw-vm"]["spec"]
    for port in (18081, 9099):
        assert only_peer(by_port(vm["egress"], port)[0]) == expected
    policy = docs[("AdminNetworkPolicy", "saw-vm-saw-saw-test")]["spec"]
    rule = next(rule for rule in policy["egress"] if rule["name"] == "apf")
    assert rule["to"][0]["pods"]["podSelector"] == expected["podSelector"]


@pytest.mark.ci_external
@pytest.mark.parametrize("source,expected", [
    ({}, None),
    ({"httpURL": "http://images.example.net:8081/disk.qcow2"}, ("images.example.net", 8081)),
    ({"registryURL": "docker://images.example.net:5443/disk:1", "pullMethod": "node"}, None),
    ({"registryURL": "docker://images.example.net:5443/disk:1", "pullMethod": "pod"},
     ("images.example.net", 5443)),
    ({"dataSource": "openshell-gateway"}, None),
    ({"goldenImageURL": "https://images.example.net/disk.qcow2"}, ("images.example.net", 443)),
])
def test_cdi_outside_rule_follows_selected_disk_source(tmp_path, source, expected):
    path = tmp_path / "source.yaml"
    path.write_text(yaml.safe_dump({"source": source}))
    docs = render("-f", str(path))
    firewall = docs[("EgressFirewall", "default")]["spec"]["egress"]
    cdi = policies(docs)["saw-cdi-import"]["spec"]
    outside = [rule for rule in cdi["egress"]
               if rule["to"][0].get("ipBlock", {}).get("cidr") == "0.0.0.0/0"]
    if expected is None:
        assert not outside
    else:
        host, port = expected
        assert len(outside) == 1
        assert outside[0]["ports"] == [{"protocol": "TCP", "port": port}]
        assert {"type": "Allow", "to": {"dnsName": host},
                "ports": [{"protocol": "TCP", "port": port}]} in firewall


@pytest.mark.ci_external
@pytest.mark.parametrize("namespace", ["openshell-agents", "saw-alice"])
def test_host_assisted_clone_allows_only_source_cdi_pods(namespace):
    ps = policies(render("--set", "source.dataSource=gpu-golden",
                         "--set", f"source.dataSourceNamespace={namespace}"))
    expected = {"from": [{
        "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": namespace}},
        "podSelector": {"matchLabels": {"cdi.kubevirt.io": "cdi-clone-source"}}}],
        "ports": [{"protocol": "TCP", "port": 8443}]}
    assert by_port(ps["saw-cdi-import"]["spec"]["ingress"], 8443) == [expected]
    assert not by_port(ps["saw-vm"]["spec"]["ingress"], 8443)
    assert not by_port(ps["saw-vm"]["spec"]["egress"], 8443)


@pytest.mark.ci_external
@pytest.mark.parametrize("args", [
    (),
    ("--set", "source.dataSource=gpu-golden", "--set", "source.registryURL=docker://images.example.net/disk:1"),
    ("--set", "source.dataSource=gpu-golden", "--set", "source.httpURL=https://images.example.net/disk.qcow2"),
])
def test_non_clone_disk_sources_do_not_open_upload_port(args):
    assert not by_port(policies(render(*args))["saw-cdi-import"]["spec"]["ingress"], 8443)


@pytest.mark.ci_external
def test_vm_egress_is_exact_and_cdi_import_has_minimum_peers():
    ps = policies(render())
    vm = ps["saw-vm"]["spec"]
    assert vm["policyTypes"] == ["Ingress", "Egress"]
    egress = vm["egress"]
    assert by_port(egress, 5353, "UDP") == by_port(egress, 5353, "TCP")
    assert only_peer(by_port(egress, 5353, "UDP")[0]) == {
        "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "openshift-dns"}}}
    assert only_peer(by_port(egress, 18081)[0]) == {
        "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "openshell-agents"}},
        "podSelector": {"matchLabels": {"app.kubernetes.io/name": "governance-interceptor"}}}
    registry = {"namespaceSelector": {"matchLabels": {
        "kubernetes.io/metadata.name": "openshift-image-registry"}},
        "podSelector": {"matchLabels": {"docker-registry": "default"}}}
    assert only_peer(by_port(egress, 5000)[0]) == registry
    assert not by_port(egress, 8443)
    assert not by_port(egress, 8080)
    router = {"namespaceSelector": {"matchLabels": {
        "policy-group.network.openshift.io/ingress": ""}}}
    assert any(router == only_peer(r) for r in by_port(egress, 443) if "ipBlock" not in only_peer(r))
    cdi = ps["saw-cdi-import"]["spec"]
    assert cdi["ingress"] == [{"from": [{"namespaceSelector": {"matchLabels": {
        "kubernetes.io/metadata.name": "openshift-cnv"}}}]}]
    assert only_peer(by_port(cdi["egress"], 5000)[0]) == registry
    assert by_port(cdi["egress"], 5353, "UDP")
    assert not any("ipBlock" in peer for rule in cdi["egress"] for peer in rule["to"])


@pytest.mark.ci_external
def test_no_high_risk_allow_peers_or_ports():
    for spec in (policies(render())[name]["spec"] for name in ("saw-vm", "saw-cdi-import")):
        for direction, peer_key in (("egress", "to"), ("ingress", "from")):
            for rule in spec.get(direction, []):
                assert rule.get(peer_key), (direction, rule)
                assert all(peer for peer in rule[peer_key])
                assert all(port["port"] != 6443 for port in rule.get("ports", []))
                for peer in rule[peer_key]:
                    ns = peer.get("namespaceSelector", {}).get("matchLabels", {})
                    selected_ns = str(ns.get("kubernetes.io/metadata.name", ""))
                    assert not selected_ns.startswith("saw-") or selected_ns == "saw-keycloak"
                    assert peer.get("namespaceSelector") != {}
                    if "ipBlock" in peer:
                        block = peer["ipBlock"]
                        assert block["cidr"] == "0.0.0.0/0"
                        assert block["except"]
                        for excluded in ("169.254.0.0/16",):
                            assert ipaddress.ip_network(excluded).subnet_of(
                                ipaddress.ip_network(block["cidr"]))
                            assert excluded in block["except"]
        assert not by_port(spec["egress"], 6443)
    cleanup = policies(render())["saw-cleanup-hook"]["spec"]["egress"]
    assert cleanup and all(rule.get("to") and rule.get("ports") for rule in cleanup)
    assert cleanup == HOOK_EGRESS


@pytest.mark.ci_external
def test_route_ingress_ports_match_service_and_sandbox_ui(tmp_path):
    path = tmp_path / "ui.yaml"
    path.write_text(yaml.safe_dump({"sandboxUi": [
        {"workspace": "default", "sandbox": "notebook", "proxyPort": 4201, "forwardPort": 14201}]}))
    docs = render("-f", str(path))
    vm = policies(docs)["saw-vm"]["spec"]
    [router_rule] = by_port(vm["ingress"], 17670)
    assert router_rule["from"] == [
        {"namespaceSelector": {"matchLabels": {
            "policy-group.network.openshift.io/ingress": ""}}},
        {"namespaceSelector": {"matchLabels": {
            "policy-group.network.openshift.io/host-network": ""}}},
    ]
    ports = {p["port"] for p in router_rule["ports"]}
    service = docs[("Service", "saw-test-gateway")]["spec"]
    names = {p["name"]: p["port"] for p in service["ports"]}
    routes = [d for (kind, _), d in docs.items() if kind == "Route"]
    assert ports == {names[r["spec"]["port"]["targetPort"]] for r in routes}
    assert ports == {17670, 18789, 8080, 4201}
    assert 22 not in ports


@pytest.mark.ci_external
def test_proxy_api_destinations_without_egress_firewall():
    flag = ("--set", "egress.enabled=false")
    for targets in (None, '[{"dnsName":"api.example.com"}]', '[{"cidrSelector":"0.0.0.0/0"}]'):
        args = flag if targets is None else (*flag, "--set-json", f"kubernetesApi.to={targets}")
        result = helm_template(*args)
        assert result.returncode != 0 and "as /32 cidrSelector entries" in result.stderr

    targets = ["172.30.0.1/32", "192.0.2.10/32"]
    docs = render(*flag, "--set", "kubernetesApi.port=6444",
                  "--set", f"kubernetesApi.to[0].cidrSelector={targets[0]}",
                  "--set", f"kubernetesApi.to[1].cidrSelector={targets[1]}")
    assert not any(kind == "EgressFirewall" for kind, _ in docs)
    proxy, vm = (policies(docs)[name]["spec"]["egress"] for name in ("saw-credential-proxy", "saw-vm"))
    assert by_port(proxy, 6444) == [{"to": [{"ipBlock": {"cidr": cidr}} for cidr in targets],
                                    "ports": [{"protocol": "TCP", "port": 443},
                                              {"protocol": "TCP", "port": 6444}]}]
    assert not by_port(vm, 6444)
    for rules in (proxy, vm):
        outside = [peer["ipBlock"] for rule in by_port(rules, 443) for peer in rule.get("to", [])
                   if peer.get("ipBlock", {}).get("cidr") == "0.0.0.0/0"]
        assert outside and all(set(targets) <= set(peer["except"]) for peer in outside)


@pytest.mark.ci_external
def test_toggles_and_custom_namespaces():
    assert not policies(render("--set", "networkPolicy.enabled=false"))
    assert "saw-cleanup-hook" not in policies(render("--set", "cleanupOnDelete=false"))
    assert ("Pod", "saw-test-cleanup") not in render("--set", "cleanupOnDelete=false")
    for flag, port in (("dns", 5353), ("governanceInterceptor", 18081),
                       ("internalRegistry", 5000)):
        vm = policies(render("--set", f"networkPolicy.allow.{flag}=false"))["saw-vm"]["spec"]
        assert not by_port(vm["egress"], port, "UDP" if port == 5353 else "TCP"), flag
    vm = policies(render("--set", "networkPolicy.allow.ingressController=false"))["saw-vm"]["spec"]
    assert len(vm["ingress"]) == 1 and by_port(vm["ingress"], 22)
    assert not any("namespaceSelector" in p and "policy-group.network.openshift.io/ingress" in
                   p["namespaceSelector"].get("matchLabels", {})
                   for rule in vm["egress"] for p in rule["to"])
    vm = policies(render("--set", "governance.namespace=policy-system"))["saw-vm"]["spec"]
    assert only_peer(by_port(vm["egress"], 18081)[0])["namespaceSelector"]["matchLabels"] == {
        "kubernetes.io/metadata.name": "policy-system"}
    vm = policies(render("--set-string", "oidc.issuerUrl=https://id.example.net/realms/x"))["saw-vm"]["spec"]
    assert not by_port(vm["egress"], 8443)


@pytest.mark.ci_external
@pytest.mark.parametrize("value,message", [
    ({"extraBlockedCIDRs": ["not-a-cidr"]}, "must be an IPv4 CIDR"),
    ({"extraBlockedCIDRs": ["10.999.0.0/14"]}, "octet above 255"),
    ({"extraBlockedCIDRs": ["172.30.0.0/33"]}, "invalid prefix"),
    ({"extraEgress": {}}, "extraEgress must be a list"),
    ({"extraIngress": {}}, "extraIngress must be a list"),
    ({"extraEgress": [{}]}, "non-empty to list"),
    ({"extraIngress": [{"from": [{}]}]}, "empty allow-all peer"),
    ({"extraEgress": [{"to": [{"namespaceSelector": {}}]}]}, "empty namespaceSelector"),
    ({"extraEgress": [{"to": [{"namespaceSelector": {"matchLabels": {}}}]}]}, "empty namespaceSelector"),
    ({"extraIngress": [{"from": [{"namespaceSelector": {"matchExpressions": []}}]}]}, "empty namespaceSelector"),
    ({"extraEgress": [{"to": [{"ipBlock": {"cidr": "0.0.0.0/0"}}]}]},
     "allow-all ipBlock without except"),
    ({"extraIngress": [{"from": [{"ipBlock": {"cidr": "::/0"}}]}]},
     "allow-all ipBlock without except"),
    ({"externalPorts": [65536]}, "invalid TCP port"),
])
def test_render_guards(tmp_path, value, message):
    rejected(tmp_path, value, message)


@pytest.mark.ci_external
def test_extra_rules_and_blocked_cidrs_render(tmp_path):
    path = tmp_path / "safe.yaml"
    path.write_text(yaml.safe_dump({"networkPolicy": {
        "extraBlockedCIDRs": ["100.64.0.0/10"],
        "extraEgress": [{"to": [{"namespaceSelector": {"matchLabels": {
            "kubernetes.io/metadata.name": "models"}},
            "podSelector": {"matchLabels": {"app": "vllm"}}}],
            "ports": [{"port": 8000, "protocol": "TCP"}]}],
        "extraIngress": [{"from": [{"podSelector": {"matchLabels": {"app": "test"}}}],
                          "ports": [{"port": 8080, "protocol": "TCP"}]}],
        "externalPorts": [8443]}}))
    vm = policies(render("-f", str(path)))["saw-vm"]["spec"]
    assert by_port(vm["egress"], 8000)
    assert len(vm["ingress"]) == 3
    outside = next(r for r in vm["egress"] if "ipBlock" in r["to"][0])
    assert set(outside["to"][0]["ipBlock"]["except"]) == {"169.254.0.0/16", "100.64.0.0/10"}
    assert {p["port"] for p in outside["ports"]} == {443, 80, 8443}


@pytest.mark.ci_external
@pytest.mark.parametrize("args", [
    (),
    ("--set-string", "oidc.issuerUrl=https://id.example.net:8443/realms/x"),
    ("--set-string", "source.httpURL=http://images.example.net:8081/disk.qcow2"),
    ("--set-string", "source.registryURL=docker://images.example.net:5443/disk:1",
     "--set", "source.pullMethod=pod"),
])
def test_firewall_ports_are_in_network_policy_outside_rule(args):
    docs = render(*args)
    firewall = docs[("EgressFirewall", "default")]["spec"]["egress"]
    firewall_ports = {p["port"] for rule in firewall if rule["type"] == "Allow"
                      and rule != API_RULE
                      for p in rule["ports"]}
    vm = policies(docs)["saw-vm"]["spec"]
    outside = next(r for r in vm["egress"] if "ipBlock" in r["to"][0])
    np_ports = {p["port"] for p in outside["ports"]}
    assert firewall_ports <= np_ports, f"EgressFirewall ports {firewall_ports - np_ports} missing from networkPolicy outside rule"


@pytest.mark.ci_external
@pytest.mark.parametrize("cleanup", [True, False])
def test_direct_mode_policies_and_api_firewall_exception(cleanup):
    docs = render("--set", "credentialProxy.enabled=false", "--set", f"cleanupOnDelete={str(cleanup).lower()}")
    ps = policies(docs)
    assert not any("credential-proxy" in name for name in ps)
    assert "credential-proxy" not in str(ps)
    firewall = docs[("EgressFirewall", "default")]
    allows = [r for r in firewall["spec"]["egress"] if r["type"] == "Allow"]
    api = [r for r in allows if r == API_RULE]
    assert bool(api) is cleanup
    assert firewall["metadata"]["annotations"]["argocd.argoproj.io/sync-wave"] == "-30"
