"""Render the openshell-saw and saw-bom charts and check what the VM receives.

Needs `helm` on PATH (CI installs it). The tests also cross-check the two
charts: the rendered installer ConfigMap and profile ConfigMap are laid out
as the VM would mount them, and the shipped installer validates them.
"""

import base64
import importlib.util
import json
import re
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest
from helm_cache import run_helm
import yaml

ROOT = Path(__file__).resolve().parents[2]
CHART = ROOT / "charts" / "openshell-saw"
BOM_CHART = ROOT / "charts" / "saw-bom"
HELM = shutil.which("helm")

pytestmark = pytest.mark.skipif(not HELM, reason="helm is not installed")


def helm_template(chart=CHART, *args, release="saw-test", namespace="saw-alice"):
    topology = (["-f", str(ROOT / "tests/fixtures/credential-proxy-values.yaml")]
                if Path(chart) == CHART else [])
    return run_helm([HELM, "template", release, str(chart), "--namespace", namespace,
                           *topology, *args],
                          capture_output=True, text=True)


def _pattern_saw_settings():
    """The openshell-saw values the saw-users chart gives every user
    (defaults.openshellSaw) plus alice as owner, as --set flags, so these
    tests follow the chart instead of a copy of it."""
    defaults = yaml.safe_load((ROOT / "charts/saw-users/values.yaml").read_text())["defaults"]["openshellSaw"]

    def flatten(prefix, value):
        if isinstance(value, dict):
            for k, v in value.items():
                yield from flatten(f"{prefix}.{k}" if prefix else k, v)
        elif isinstance(value, list):
            # Empty topology lists match openshell-saw defaults. Keep them as
            # lists rather than converting `[]` into a string via --set.
            if value:
                yield "--set-json", f"{prefix}={json.dumps(value)}"
        else:
            yield "--set", f"{prefix}={str(value).lower() if isinstance(value, bool) else value}"

    flags = [f for pair in flatten("", defaults) for f in pair]
    return (*flags, "--set", "accessControl.owner=alice")


PATTERN_SAW_SETTINGS = _pattern_saw_settings()


def render(*args, **kwargs):
    result = helm_template(CHART, "--set", "sandboxName=saw-test", *args, **kwargs)
    assert result.returncode == 0, result.stderr
    docs = [d for d in yaml.safe_load_all(result.stdout) if d]
    return {(d["kind"], d["metadata"]["name"]): d for d in docs}


def render_error(*args):
    result = helm_template(CHART, "--set", "sandboxName=saw-test", *args)
    assert result.returncode != 0, "render was expected to fail"
    return result.stderr


@pytest.mark.ci_external
def test_release_notes_do_not_advertise_dashboard_route():
    notes = (CHART / "templates/NOTES.txt").read_text()
    assert "Dashboard URL" not in notes
    assert not any("oc get route" in line and "-dashboard" in line
                   for line in notes.splitlines())


def test_install_notes_use_current_make_and_cli_commands():
    saw_notes = (CHART / "templates/NOTES.txt").read_text()
    assert "make saw-configure" in saw_notes
    assert "make saw-tui" in saw_notes
    assert "make saw-gui" in saw_notes
    assert "make tui " not in saw_notes and "make gui " not in saw_notes

    cli_notes = (ROOT / "image-builder-charts/helm/nemoclaw-cli-imagestream/templates/NOTES.txt").read_text()
    assert "oc start-build" in cli_notes
    assert "oc logs -f bc/" in cli_notes
    assert "make build-cli" not in cli_notes
    assert "make build-cli-follow" not in cli_notes


def cloud_config(docs, name="saw-test"):
    user_data = docs[("Secret", f"{name}-cloudinit")]["stringData"]["userData"]
    assert user_data.startswith("#cloud-config\n")
    return yaml.safe_load(user_data)


def written(cfg, path):
    return next(f["content"] for f in cfg["write_files"] if f["path"] == path)


def installer_data(docs, name="saw-test"):
    return docs[("ConfigMap", f"{name}-installer")]["data"]


@pytest.mark.ci_external
def test_registry_config_mounts_pull_secret_without_exposing_token():
    host = "image-registry.openshift-image-registry.svc.cluster.local:5000"
    docs = render("--set-string", f"registry.host={host}",
                  "--set-string", "registry.authSecret=registry-pull")
    config = json.loads(installer_data(docs)["config.json"])
    assert config["registry"] == {"host": host, "caBundle": "",
                                  "authSecret": "registry-pull"}
    assert "registry-pull" in config["secrets"]
    assert "REGISTRY_AUTH_FILE=/home/cloud-user/.config/openshell/registry-auth.json" in \
        written(cloud_config(docs), "/etc/openshell/gateway.env")


    volumes = docs[("VirtualMachine", "saw-test")]["spec"]["template"]["spec"]["volumes"]
    sources = {v["secret"]["secretName"] for v in volumes if "secret" in v}
    assert {"registry-pull", "inference-meta", "web-search-meta"} <= sources
    assert not {"registry-pull-meta", "inference", "web-search"} & sources


@pytest.mark.ci_external
@pytest.mark.parametrize("name", ["inference", "web-search", "inference-meta"])
def test_registry_pull_secret_cannot_alias_a_provider_secret(name):
    assert "dedicated pull-token Secret" in render_error(
        "--set-string", "registry.host=registry.example.test:5000",
        "--set-string", f"registry.authSecret={name}")


@pytest.mark.ci_external
def test_registry_ca_bundle_base64_decodes_for_installer():
    host = "image-registry.openshift-image-registry.svc.cluster.local:5000"
    pem = "-----BEGIN CERTIFICATE-----\nMIIB\n-----END CERTIFICATE-----"
    encoded = base64.b64encode(pem.encode()).decode("ascii")
    docs = render("--set-string", f"registry.host={host}",
                  "--set-string", f"registry.caBundleBase64={encoded}")
    config = json.loads(installer_data(docs)["config.json"])
    assert config["registry"] == {"host": host, "caBundle": pem, "authSecret": ""}


@pytest.fixture(scope="module")
def ab():
    spec = importlib.util.spec_from_file_location(
        "apply_bom_chart", CHART / "files" / "installer" / "apply_bom.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def default_docs():
    return render()


# -- no SSH provisioning --------------------------------------------------------

@pytest.mark.ci_external
def test_no_setup_job_and_no_ssh_provisioning(default_docs):
    kinds = {k for k, _ in default_docs}
    assert not [k for k, _ in default_docs if k in ("Job", "CronJob")], "nothing runs in the namespace but the VM"
    # The proxy has a tokenless identity; only hooks have API credentials.
    assert [n for (k, n), d in default_docs.items() if k == "ServiceAccount"
            and "helm.sh/hook" not in (d["metadata"].get("annotations") or {})] == ["saw-test-credential-proxy"]
    assert "VirtualMachine" in kinds
    text = yaml.safe_dump(list(default_docs.values()))
    for forbidden in ("virtctl", "guest_ssh", "guest_scp", "portforward", "openshell-aap-ssh"):
        assert forbidden not in text, forbidden


def assert_gateway_service_ports(docs, extra=()):
    service = docs[("Service", "saw-test-gateway")]
    ports = service["spec"]["ports"]
    assert {(p["port"], p["targetPort"]) for p in ports} == {
        (17670, 17670), (18789, 18789), (8080, 8080), *extra
    }
    assert all(p["port"] != 22 and p["targetPort"] != 22 for p in ports)


@pytest.mark.ci_external
def test_gateway_service_has_application_ports_without_ssh(default_docs):
    assert_gateway_service_ports(default_docs)
    vm = default_docs[("VirtualMachine", "saw-test")]
    ports = vm["spec"]["template"]["spec"]["domain"]["devices"]["interfaces"][0]["ports"]
    assert {"name": "ssh", "port": 22, "protocol": "TCP"} in ports


@pytest.mark.ci_external
def test_pattern_settings_gateway_service_has_no_ssh():
    docs = render(*PATTERN_SAW_SETTINGS)
    assert_gateway_service_ports(docs)






# -- VM wiring -------------------------------------------------------------

@pytest.mark.ci_external
def test_vm_attaches_inputs_as_serial_disks(default_docs):
    spec = default_docs[("VirtualMachine", "saw-test")]["spec"]["template"]["spec"]
    disks = {d["name"]: d.get("serial") for d in spec["domain"]["devices"]["disks"]}
    volumes = {v["name"]: v for v in spec["volumes"]}
    assert disks["saw-installer"] == "saw-installer"
    assert volumes["saw-installer"]["configMap"] == {"name": "saw-test-installer"}
    assert volumes["saw-profiles"]["configMap"] == {"name": "saw-bom-profiles", "optional": True}
    secret_volumes = {v["secret"]["secretName"]: n for n, v in volumes.items() if "secret" in v}
    assert secret_volumes == {"inference-meta": "saw-sec-0", "web-search-meta": "saw-sec-1"}
    for name in secret_volumes.values():
        assert disks[name] == name
        # Required, so virt-launcher waits for the Secret. An optional iso9660
        # disk is frozen empty when the VM starts first, and apply never sees
        # the keys without a restart.
        assert "optional" not in volumes[name]["secret"]
    assert set(disks) == set(volumes)
    assert volumes["cloudinitdisk"]["cloudInitNoCloud"]["secretRef"]["name"] == "saw-test-cloudinit"


@pytest.mark.ci_external
def test_unlisted_provider_secrets_are_not_attached():
    """Quickstart omits a Secret it did not create, so the VM does not wait for it."""
    docs = render("--set", "inference.secretName=", "--set", "additionalProviderSecrets=null")
    volumes = docs[("VirtualMachine", "saw-test")]["spec"]["template"]["spec"]["volumes"]
    assert [v["name"] for v in volumes if v["name"].startswith("saw-sec")] == []


@pytest.mark.ci_external
def test_duplicate_secret_names_attach_once():
    docs = render("--set", "inference.secretName=web-search")
    volumes = docs[("VirtualMachine", "saw-test")]["spec"]["template"]["spec"]["volumes"]
    assert [v["secret"]["secretName"] for v in volumes if "secret" in v] == ["web-search-meta"]


@pytest.mark.ci_external
def test_cloud_init_ships_the_guest_files_unchanged(default_docs):
    cfg = cloud_config(default_docs)
    guest = CHART / "files" / "guest"
    assert written(cfg, "/usr/local/sbin/saw-mount-inputs") == (guest / "saw-mount-inputs.sh").read_text()
    assert written(cfg, "/etc/systemd/system/saw-install.service") == (guest / "saw-install.service").read_text()
    assert written(cfg, "/etc/systemd/system/saw-apply.service") == (guest / "saw-apply.service").read_text()


@pytest.mark.ci_external
def test_cloud_init_does_not_depend_on_the_secret_list(default_docs):
    """cloud-init runs once per VM; the Secret list must come from the
    installer disk (re-read every boot), not from cloud-init."""
    other = render("--set", "inference.secretName=", "--set", "additionalProviderSecrets[0]=other")
    assert cloud_config(default_docs) == cloud_config(other)


@pytest.mark.ci_external
def test_secret_disk_order_matches_config_json(default_docs):
    spec = default_docs[("VirtualMachine", "saw-test")]["spec"]["template"]["spec"]
    by_disk = {v["name"]: v["secret"]["secretName"] for v in spec["volumes"] if "secret" in v}
    config = json.loads(installer_data(default_docs)["config.json"])
    assert by_disk == {f"saw-sec-{i}": name + "-meta" for i, name in enumerate(config["secrets"])}


@pytest.mark.ci_external
def test_gateway_files_identical_on_cloud_init_and_installer_disk(default_docs):
    cfg, data = cloud_config(default_docs), installer_data(default_docs)
    assert written(cfg, "/etc/openshell/gateway.env").strip() == data["gateway.env"].strip()
    assert written(cfg, "/etc/openshell/gateway.toml").strip() == data["gateway.toml"].strip()


@pytest.mark.ci_external
def test_runcmd_is_valid_bash_and_enables_units_first(default_docs, tmp_path):
    run = cloud_config(default_docs)["runcmd"][0]
    path = tmp_path / "runcmd.sh"
    path.write_text(run)
    assert subprocess.run(["bash", "-n", str(path)]).returncode == 0
    assert run.index("systemctl enable saw-install.service saw-apply.service") < \
        run.index("systemctl start openshell-gateway-setup.service")
    assert "|| echo" in run.split("openshell-gateway-setup.service", 1)[1].splitlines()[0] + \
        run.split("openshell-gateway-setup.service", 1)[1].splitlines()[1]
    assert "set -e" not in run.replace("set -uo", "")


@pytest.mark.ci_external
def test_installer_units_run_install_then_apply(default_docs, tmp_path):
    cfg = cloud_config(default_docs)
    install = written(cfg, "/etc/systemd/system/saw-install.service")
    apply = written(cfg, "/etc/systemd/system/saw-apply.service")
    assert "Wants=saw-install.service" in apply
    assert ("ExecStart=/usr/local/sbin/saw-with-lock /usr/bin/python3 "
            "/var/lib/saw/verified/installer/apply_bom.py install "
            "--installer-dir /var/lib/saw/verified/installer" in install)
    assert ("ExecStart=/usr/local/sbin/saw-with-lock /usr/bin/python3 "
            "/var/lib/saw/verified/installer/apply_bom.py apply "
            "--installer-dir /var/lib/saw/verified/installer" in apply)
    assert "saw-install.service" in unit_deps(apply)["After"]
    for unit in (install, apply):
        assert "ExecStartPre=/usr/local/sbin/saw-mount-inputs" in unit
        # apply_bom.py always runs from the staged, verified copy, never the
        # live mount (PR #54 review, 2).
        assert "ExecStartPre=/usr/local/sbin/saw-stage-installer" in unit
        assert unit.index("saw-stage-installer") < unit.index("ExecStart=/usr/local/sbin/saw-with-lock")
        assert "StandardOutput=journal+console" in unit      # visible in guest-console-log
        assert "StartLimitBurst=" in unit                     # retries are bounded
        assert "ConditionPathExists=/var/lib/openshell-gateway-setup.done" in unit
    run = cfg["runcmd"][0]
    assert "systemctl start --no-block saw-install.service saw-apply.service" in run
    if shutil.which("systemd-analyze"):
        for name, text in (("saw-install.service", install), ("saw-apply.service", apply)):
            (tmp_path / name).write_text(text)
        result = subprocess.run(["systemd-analyze", "verify", *(str(tmp_path / n) for n in
                                 ("saw-install.service", "saw-apply.service"))],
                                capture_output=True, text=True)
        assert "Unknown" not in result.stderr and "Invalid" not in result.stderr, result.stderr


def unit_deps(text):
    deps = {}
    for line in text.splitlines():
        key, sep, value = line.strip().partition("=")
        if sep and key in ("After", "Before", "WantedBy", "DefaultDependencies"):
            deps.setdefault(key, []).extend(value.split())
    return deps


def golden_image_setup_unit():
    """openshell-gateway-setup.service as the golden image build writes it."""
    build = (ROOT / "image-builder-charts" / "helm" / "openshell-gateway-image" /
             "templates" / "buildconfig.yaml").read_text()
    body = build.split("cat > /build/openshell-gateway-setup.service <<'UNIT'\n", 1)[1].split("UNIT\n", 1)[0]
    return "\n".join(line.strip() for line in body.splitlines())


def ordering_cycle(units):
    """Find a boot ordering cycle the way systemd sees it. A target gets an
    implicit After= on every unit it wants (WantedBy=), unless that unit is
    already ordered after the target or has DefaultDependencies=no; that
    implicit edge is what turns 'After=<unit ordered after the target>' into
    a cycle that makes systemd delete the job at boot."""
    before = {}                                   # a -> {b}: a starts before b

    def edge(a, b):
        before.setdefault(a, set()).add(b)
    for name, deps in units.items():
        for other in deps.get("After", []):
            edge(other, name)
        for other in deps.get("Before", []):
            edge(name, other)
    for name, deps in units.items():
        if deps.get("DefaultDependencies", ["yes"])[-1] == "no":
            continue
        for target in deps.get("WantedBy", []):
            if target not in deps.get("After", []):
                edge(name, target)

    def visit(node, path):
        if node in path:
            return path[path.index(node):] + [node]
        for nxt in sorted(before.get(node, ())):
            found = visit(nxt, path + [node])
            if found:
                return found
        return None
    for start in sorted(before):
        found = visit(start, [])
        if found:
            return found
    return None


@pytest.mark.ci_external
def test_ordering_cycle_detector_catches_the_live_boot_failure():
    """The units as first shipped: systemd deleted saw-install at boot."""
    units = {
        "openshell-gateway-setup.service": unit_deps(golden_image_setup_unit()),
        "saw-install.service": unit_deps("After=network-online.target openshell-gateway-setup.service\n"
                                         "WantedBy=multi-user.target"),
    }
    assert ordering_cycle(units)


@pytest.mark.ci_external
def test_installer_units_have_no_boot_ordering_cycle(default_docs):
    """Live bug: saw-install was After= the golden image's setup unit, which
    is After=multi-user.target, while WantedBy=multi-user.target made the
    target wait for saw-install. systemd broke the cycle by deleting the
    saw-install and saw-apply jobs, so nothing ran after a reboot."""
    cfg = cloud_config(default_docs)
    units = {
        "openshell-gateway-setup.service": unit_deps(golden_image_setup_unit()),
        "saw-install.service": unit_deps(written(cfg, "/etc/systemd/system/saw-install.service")),
        "saw-apply.service": unit_deps(written(cfg, "/etc/systemd/system/saw-apply.service")),
    }
    assert units["openshell-gateway-setup.service"]["After"] == ["multi-user.target"]
    assert ordering_cycle(units) is None
    # Still runs after the golden image's first-boot setup, install before apply.
    assert "openshell-gateway-setup.service" in units["saw-install.service"]["After"]
    assert "saw-install.service" in units["saw-apply.service"]["After"]


@pytest.mark.ci_external
def test_readiness_probe_is_opt_in(default_docs):
    assert "readinessProbe" not in default_docs[("VirtualMachine", "saw-test")]["spec"]["template"]["spec"]
    docs = render("--set", "vm.readinessProbe=true")
    probe = docs[("VirtualMachine", "saw-test")]["spec"]["template"]["spec"]["readinessProbe"]
    assert probe["exec"]["command"] == ["test", "-f", "/var/lib/saw/ready"]


@pytest.mark.ci_external
def test_bom_change_changes_vm_template(default_docs):
    before = default_docs[("VirtualMachine", "saw-test")]["spec"]["template"]["metadata"]["annotations"]
    docs = render("--set", "bom.metadata.name=openshell-next")
    after = docs[("VirtualMachine", "saw-test")]["spec"]["template"]["metadata"]["annotations"]
    assert before["openshell.pattern/installer-checksum"] != after["openshell.pattern/installer-checksum"]


# -- gateway configuration -------------------------------------------------------

def gateway_files(docs):
    cfg = cloud_config(docs)
    env = written(cfg, "/etc/openshell/gateway.env")
    toml = tomllib.loads(written(cfg, "/etc/openshell/gateway.toml"))
    return env, toml


@pytest.mark.ci_external
def test_gateway_uses_mtls_and_bom_supervisor(default_docs):
    env, toml = gateway_files(default_docs)
    assert "OPENSHELL_ENABLE_MTLS_AUTH=true" in env
    assert "OPENSHELL_GATEWAY_CONFIG=/home/cloud-user/.config/openshell/gateway.toml" in env
    assert "OPENSHELL_CONFIG_FILE" not in env      # not read by OpenShell 0.1.x
    values = yaml.safe_load((CHART / "values.yaml").read_text())
    assert toml["openshell"]["drivers"]["podman"]["supervisor_image"] == \
        values["bom"]["spec"]["openshell"]["supervisor"]["image"]
    assert toml["openshell"]["drivers"]["podman"]["proxy_ca_bundle"] == \
        "/home/cloud-user/.config/openshell/credential-proxy-ca.pem"
    assert "oidc" not in toml["openshell"].get("gateway", {})   # no issuer configured
    jwt = toml["openshell"]["gateway"]["gateway_jwt"]
    assert jwt == {
        "signing_key_path": "/home/cloud-user/.local/state/openshell/tls/jwt/signing.pem",
        "public_key_path": "/home/cloud-user/.local/state/openshell/tls/jwt/public.pem",
        "kid_path": "/home/cloud-user/.local/state/openshell/tls/jwt/kid",
    }


@pytest.mark.ci_external
def test_gateway_config_is_schema_v2_for_openshell_01(default_docs):
    """OpenShell 0.1.x rejects a gateway.toml without version 2 and wants the
    compute driver and the sandbox runtime image named."""
    env, toml = gateway_files(default_docs)
    values = yaml.safe_load((CHART / "values.yaml").read_text())
    assert toml["openshell"]["version"] == 2
    assert toml["openshell"]["gateway"]["compute_driver"] == "podman"
    assert toml["openshell"]["drivers"]["podman"]["sandbox_runtime_image"] == \
        values["bom"]["spec"]["openshell"]["sandbox"]["image"]
    assert "OPENSHELL_COMPUTE_DRIVER=podman" in env
    assert "OPENSHELL_DRIVERS" not in env


@pytest.mark.ci_external
def test_driver_config_is_on_for_agent_gate_mounts(default_docs):
    """Every agent sandbox needs the trusted gate and audit volume mounts."""
    _, toml = gateway_files(default_docs)
    assert toml["openshell"]["drivers"]["podman"]["allow_driver_config"] is True


@pytest.mark.ci_external
def test_gateway_allows_caller_driver_config_for_agent_mounts():
    """0.1.x refuses --driver-config-json unless allow_driver_config is set;
    resource admission and the bind-mount switch keep their safe defaults."""
    _, toml = gateway_files(render())
    podman = toml["openshell"]["drivers"]["podman"]
    assert podman["allow_driver_config"] is True
    assert "resource_admission" not in podman
    assert "enable_bind_mounts" not in podman


@pytest.mark.ci_external
def test_gateway_oidc_for_users_with_roles():
    docs = render("--set", "oidc.issuerUrl=https://kc.example.com/realms/openshell")
    env, toml = gateway_files(docs)
    oidc = toml["openshell"]["gateway"]["oidc"]
    assert oidc == {"issuer": "https://kc.example.com/realms/openshell", "audience": "openshell-cli",
                    "roles_claim": "realm_access.roles", "admin_role": "openshell-admin",
                    "user_role": "openshell-user"}
    assert toml["openshell"]["gateway"]["auth"]["allow_unauthenticated_users"] is False
    assert "OPENSHELL_ENABLE_MTLS_AUTH=true" in env      # installer still uses mTLS


@pytest.mark.ci_external
@pytest.mark.parametrize("issuer", ["", "https://id.example.test/realms/test"])
def test_disabled_oidc_cannot_be_restored_by_chart_defaults(issuer):
    docs = render("--set", "oidc.enabled=false", "--set",
                  "global.clusterDomain=example.test", "--set-string",
                  f"oidc.issuerUrl={issuer}", "--set",
                  "oidc.clusterCaSecret=saw-ingress-ca")
    config = json.loads(installer_data(docs)["config.json"])
    assert config["oidcIssuer"] == ""
    assert config["caBundleSecret"] == ""
    assert "saw-ingress-ca" not in config["secrets"]
    _, toml = gateway_files(docs)
    assert "oidc" not in toml["openshell"]["gateway"]
    assert not any(kind == "Route" and (name.endswith("-dashboard") or
                   name.endswith("-webui")) for kind, name in docs)


@pytest.mark.ci_external
def test_disabled_oidc_suppresses_sandbox_ui_routes(tmp_path):
    values = tmp_path / "ui.yaml"
    values.write_text(yaml.safe_dump({"sandboxUi": [{"workspace": "default",
        "sandbox": "notebook", "proxyPort": 18791, "forwardPort": 18789}]}))
    docs = render("-f", str(values), "--set", "oidc.enabled=false")
    assert not any(kind == "Route" and name.endswith("-notebook-ui")
                   for kind, name in docs)
    config = json.loads(installer_data(docs)["config.json"])
    assert config["sandboxUi"] == []
    assert config["dashboard"]["enabled"] is False


@pytest.mark.ci_external
def test_the_gateway_always_takes_profiles_from_the_interceptor(default_docs):
    """Governance is always on: no setting drops the interceptor."""
    _, toml = gateway_files(default_docs)
    gateway = toml["openshell"]["gateway"]
    assert gateway["provider_profile_sources"] == [{"type": "interceptor", "name": "governance"}]
    assert gateway["interceptors"][0]["name"] == "governance"
    values = yaml.safe_load((ROOT / "charts/openshell-saw/values.yaml").read_text())
    assert "enabled" not in values["governance"]


@pytest.mark.ci_external
def test_governance_endpoint_is_the_shared_namespace(default_docs):
    # The SAW runs in saw-alice; the interceptor stays in openshell-agents.
    _, toml = gateway_files(default_docs)
    [interceptor] = toml["openshell"]["gateway"]["interceptors"]
    assert interceptor["grpc_endpoint"] == \
        "http://governance-interceptor.openshell-agents.svc.cluster.local:18081"
    _, toml = gateway_files(render("--set", "governance.namespace=gov"))
    assert toml["openshell"]["gateway"]["interceptors"][0]["grpc_endpoint"] == \
        "http://governance-interceptor.gov.svc.cluster.local:18081"


@pytest.mark.ci_external
def test_cluster_domain_fills_routes_issuer_and_dashboard():
    docs = render("--set", "global.clusterDomain=example.com")
    config = json.loads(installer_data(docs)["config.json"])
    # Keycloak lives in its own namespace (default "saw-keycloak").
    assert config["oidcIssuer"] == \
        "https://openshell-keycloak-ingress-saw-keycloak.apps.example.com/realms/openshell"
    assert config["dashboard"]["redirectUrl"] == \
        "https://saw-test-webui-saw-alice.apps.example.com/oauth2/callback"
    assert config["sandboxDashboardRoute"] == "saw-test-dashboard-saw-alice.apps.example.com"
    # The installer turns routeHost into the gateway certificate SAN drop-in.
    assert config["routeHost"] == "saw-test-gateway-saw-alice.apps.example.com"
    assert "OPENSHELL_ROUTE_FQDN=saw-test-gateway-saw-alice.apps.example.com" in \
        installer_data(docs)["gateway.env"]


DEFAULT_EGRESS_HOSTS = [
    "quay.io",
    "cdn.quay.io",
    "cdn01.quay.io",
    "cdn02.quay.io",
    "cdn03.quay.io",
    "cdn04.quay.io",
    "cdn05.quay.io",
    "cdn06.quay.io",
    "ghcr.io",
    "pkg-containers.githubusercontent.com",
    "registry.fedoraproject.org",
    "integrate.api.nvidia.com",
    "api.search.brave.com",
    "api.openai.com",
    "api.anthropic.com",
    "api.tavily.com",
    "registry.npmjs.org",
    "opencode.ai",
    "github.com",
    "api.github.com",
    "api-1.github.com",
    "slack.com",
    "generativelanguage.googleapis.com",
    "cloudcode-pa.googleapis.com",
    "accounts.google.com",
    "oauth2.googleapis.com",
    "www.googleapis.com",
    "iamcredentials.googleapis.com",
    "gmail.googleapis.com",
]
NODE_ALLOW_PORTS = [
    {"protocol": "TCP", "port": 443},
    {"protocol": "TCP", "port": 80},
]


def _egress_names(docs):
    firewalls = [d for (kind, _), d in docs.items() if kind == "EgressFirewall"]
    assert len(firewalls) == 1
    assert firewalls[0]["metadata"]["name"] == "default"
    assert firewalls[0]["apiVersion"] == "k8s.ovn.org/v1"
    rules = firewalls[0]["spec"]["egress"]
    return rules, [r["to"]["dnsName"] for r in rules if r["to"].get("dnsName")]


def _assert_safe_order(rules):
    """Allows come first. Both IP families are denied, and nothing is an allow-all."""
    types = [r["type"] for r in rules]
    assert types[0] == "Allow"
    assert "Deny" in types
    assert types[types.index("Deny"):] == ["Deny", "Deny"]
    assert rules[-2] == {"type": "Deny", "to": {"cidrSelector": "0.0.0.0/0"}}
    assert rules[-1] == {"type": "Deny", "to": {"cidrSelector": "::/0"}}
    for rule in rules:
        assert set(rule["to"]) <= {"dnsName", "cidrSelector", "nodeSelector"}
        assert len(rule["to"]) == 1
        if rule["type"] == "Allow" and "cidrSelector" in rule["to"]:
            assert rule["to"]["cidrSelector"] not in {"0.0.0.0/0", "::/0"}


@pytest.mark.ci_external
def test_egress_firewall_denies_undeclared_hosts(default_docs):
    rules, allowed = _egress_names(default_docs)
    _assert_safe_order(rules)
    assert rules[0]["to"]["nodeSelector"]["matchLabels"] == {"kubernetes.io/os": "linux"}
    assert rules[0]["ports"] == NODE_ALLOW_PORTS
    assert allowed == DEFAULT_EGRESS_HOSTS
    assert all(r["ports"] == [{"protocol": "TCP", "port": 443}] for r in rules if "dnsName" in r["to"])
    assert all(h.strip() and "*" not in h and "/" not in h for h in allowed)


@pytest.mark.ci_external
def test_egress_firewall_allows_keycloak_and_extra_hosts():
    docs = render("--set", "global.clusterDomain=example.com",
                  "--set-string", "egress.extraAllow[0]=vllm.example.net")
    rules, allowed = _egress_names(docs)
    _assert_safe_order(rules)
    assert "vllm.example.net" in allowed
    assert "openshell-keycloak-ingress-saw-keycloak.apps.example.com" in allowed
    assert "example.com" not in allowed


@pytest.mark.ci_external
def test_egress_keycloak_host_is_taken_from_the_issuer_and_not_repeated():
    host = "openshell-keycloak-ingress-saw-keycloak.apps.example.com"
    docs = render("--set", "global.clusterDomain=example.com",
                  "--set-string", f"egress.extraAllow[0]={host}")
    _, allowed = _egress_names(docs)
    assert allowed.count(host) == 1

    docs = render("--set-string", "oidc.issuerUrl=https://id.example.net/realms/openshell")
    rules, allowed = _egress_names(docs)
    assert "id.example.net" in allowed
    assert not any("://" in h or "/" in h or ":" in h for h in allowed)
    keycloak = next(r for r in rules if r["to"].get("dnsName") == "id.example.net")
    assert keycloak["ports"] == [{"protocol": "TCP", "port": 443}]


def _host_ports(rules):
    return [(r["to"]["dnsName"], r["ports"][0]["port"]) for r in rules if "dnsName" in r["to"]]


@pytest.mark.ci_external
def test_egress_allows_an_external_golden_image_url():
    docs = render("--set-string", "source.goldenImageURL=https://images.example.net/disk.qcow2")
    rules, _ = _egress_names(docs)
    assert ("images.example.net", 443) in _host_ports(rules)

    docs = render("--set-string", "source.httpURL=http://images.example.net:8080/disk.qcow2")
    rules, _ = _egress_names(docs)
    assert ("images.example.net", 8080) in _host_ports(rules)
    assert ("images.example.net", 80) not in _host_ports(rules)


@pytest.mark.ci_external
def test_egress_does_not_repeat_a_disk_host_already_allowed():
    docs = render("--set-string", "source.httpURL=https://quay.io/openshell-gateway.qcow2")
    rules, _ = _egress_names(docs)
    assert _host_ports(rules).count(("quay.io", 443)) == 1

    docs = render("--set-string", "source.goldenImageURL=https://vllm.example.net/disk.qcow2",
                  "--set-string", "egress.extraAllow[0]=vllm.example.net")
    rules, _ = _egress_names(docs)
    assert _host_ports(rules).count(("vllm.example.net", 443)) == 1

    docs = render("--set-string", "source.httpURL=http://quay.io:8080/disk.qcow2")
    rules, _ = _egress_names(docs)
    ports = _host_ports(rules)
    assert ports.count(("quay.io", 443)) == 1
    assert ("quay.io", 8080) in ports

    docs = render("--set-string", "source.goldenImageURL=docker://quay.io/x/old:1")
    rules, _ = _egress_names(docs)
    assert _host_ports(rules).count(("quay.io", 443)) == 1

    docs = render("--set-string",
                  "source.goldenImageURL=https://image-registry.openshift-image-registry.svc:5000/ns/img")
    _, allowed = _egress_names(docs)
    assert not any("image-registry" in host for host in allowed)


@pytest.mark.ci_external
def test_egress_keeps_a_custom_keycloak_port_when_the_host_is_already_listed():
    """allow and extraAllow are TCP 443. Skipping on hostname alone would drop 8443."""
    docs = render("--set-string", "oidc.issuerUrl=https://id.example.net:8443/realms/openshell",
                  "--set-string", "egress.extraAllow[0]=id.example.net")
    rules, _ = _egress_names(docs)
    ports = _host_ports(rules)
    assert ("id.example.net", 443) in ports
    assert ("id.example.net", 8443) in ports

    docs = render("--set-string", "oidc.issuerUrl=https://id.example.net/realms/openshell",
                  "--set-string", "egress.extraAllow[0]=id.example.net")
    rules, _ = _egress_names(docs)
    assert _host_ports(rules).count(("id.example.net", 443)) == 1


@pytest.mark.ci_external
def test_egress_keycloak_port_comes_from_the_issuer():
    docs = render("--set-string", "oidc.issuerUrl=https://id.example.net:8443/realms/openshell")
    rules, allowed = _egress_names(docs)
    assert "id.example.net" in allowed
    assert "id.example.net:8443" not in allowed
    keycloak = next(r for r in rules if r["to"].get("dnsName") == "id.example.net")
    assert keycloak["ports"] == [{"protocol": "TCP", "port": 8443}]


@pytest.mark.ci_external
def test_egress_covers_every_bom_and_profile_image(default_docs):
    """Guest pulls must work with harness bundles disabled."""
    values = yaml.safe_load((CHART / "values.yaml").read_text())
    allowed = set(values["egress"]["allow"])
    _, rendered = _egress_names(default_docs)
    images = []

    def collect(node):
        if isinstance(node, dict):
            for key, value in node.items():
                if key in {"image", "cliImage"} and isinstance(value, str):
                    images.append(value)
                else:
                    collect(value)
        elif isinstance(node, list):
            for value in node:
                collect(value)

    collect(values["bom"])
    for path in (ROOT / "charts/saw-bom/profiles").rglob("*.yaml"):
        collect(yaml.safe_load(path.read_text()))
    # `base` is an installer alias for the BOM sandbox image, not a registry.
    registries = {image.split("/", 1)[0] for image in images if image != "base"}
    assert registries <= allowed, f"image registries missing from egress.allow: {registries - allowed}"
    assert registries <= set(rendered)
    assert "pkg-containers.githubusercontent.com" in allowed


@pytest.mark.ci_external
def test_egress_without_an_issuer_adds_no_empty_hostname(default_docs):
    rules, allowed = _egress_names(default_docs)
    assert all(allowed)
    assert not any(rule["to"] == {} for rule in rules)


@pytest.mark.ci_external
def test_egress_custom_allow_list_cannot_drop_the_deny():
    # Refresh issuers are required even with a custom allowlist.
    docs = render("--set-json", 'egress.allow=["only.example.net","oauth2.googleapis.com","slack.com"]')
    rules, allowed = _egress_names(docs)
    _assert_safe_order(rules)
    assert "only.example.net" in allowed


@pytest.mark.ci_external
def test_egress_firewall_can_be_disabled():
    docs = render("--set", "egress.enabled=false", "--set", "kubernetesApi.to[0].cidrSelector=192.0.2.10/32")
    assert not any(kind == "EgressFirewall" for kind, _ in docs)
    assert any(kind == "VirtualMachine" for kind, _ in docs)


@pytest.mark.ci_external
@pytest.mark.parametrize("host", [
    "*.quay.io",
    "quay.io.*",
    "cdn.*.quay.io",
    "*",
    "https://example.com",
    "example.com:443",
    "example.com/v1",
    "Example.COM",
    "1.2.3.4",
    "10.0.0.0/8",
    "localhost",
    "user@example.com",
    "-bad.example.com",
    "example..com",
    " example.com",
])
def test_egress_rejects_unsafe_hosts(host):
    result = helm_template(CHART, "--set", "sandboxName=saw-test",
                           "--set-string", f"egress.extraAllow[0]={host}")
    assert result.returncode != 0, host
    assert "egress host" in result.stderr


# -- installer ConfigMap -----------------------------------------------------

@pytest.mark.parametrize("settings", [(), PATTERN_SAW_SETTINGS], ids=["standalone", "multi-user"])
@pytest.mark.parametrize("skip", [None, True], ids=["secure-default", "explicit-override"])
def test_rendered_proxies_verify_issuer_tls_by_default(settings, skip):
    override = ("--set", "dashboard.insecureSkipIssuerTlsVerify=true") if skip else ()
    config = json.loads(installer_data(render(*settings, *override))["config.json"])
    for proxy in ("dashboard", "sandboxUiProxy"):
        assert config[proxy]["insecureSkipTlsVerify"] is bool(skip)


def test_installer_configmap_ships_the_real_files(default_docs, ab):
    data = installer_data(default_docs)
    source = (CHART / "files" / "installer" / "apply_bom.py").read_text()
    for name in ("core", "admin", "ui_limit"):
        shared = (CHART / "files/installer" / ("saw_"+name+".py")).read_bytes()
        field = "_SAW_"+name.upper()+"_EMBEDDED_B64"
        marker = field+' = "__SAW_'+name.upper()+'_SOURCE_BASE64__"'
        assert source.count(marker) == 1
        source = source.replace(marker, field+' = "'+base64.b64encode(shared).decode("ascii")+'"')
        assert "saw_"+name+".py" not in data
    assert data["apply_bom.py"] == source
    assert data["setup-dashboard.sh"] == (CHART / "files" / "installer" / "setup-dashboard.sh").read_text()
    bom = yaml.safe_load(data["installer-bom.yaml"])
    assert ab.validate_bom(bom)
    config = json.loads(data["config.json"])
    assert config["vmName"] == "saw-test" and config["mtlsGateway"] == "saw-installer"
    assert config["runtimeUser"] == "cloud-user" and config["secrets"] == ["inference", "web-search"]


@pytest.mark.ci_external
def test_owner_subject_is_passed_to_installer():
    docs = render("--set", "accessControl.ownerSubject=3f2c-subject")
    assert json.loads(installer_data(docs)["config.json"])["ownerSubject"] == "3f2c-subject"


def test_pattern_override_renders_with_nemoclaw(ab):
    docs = render(*PATTERN_SAW_SETTINGS)
    bom = yaml.safe_load(installer_data(docs)["installer-bom.yaml"])
    assert bom["spec"]["nemoclaw"]["cliImage"].startswith("ghcr.io/validatedpatterns-sandbox/nemoclaw-cli")
    assert ab.validate_bom(bom)["spec"]["openshell"]["gateway"]


# -- render-time guards ---------------------------------------------------------

@pytest.mark.ci_external
def test_tag_pinned_bom_fails_at_render():
    err = render_error("--set", "bom.spec.openshell.gateway.image=quay.io/x/gateway:v1")
    assert "must be pinned by digest" in err


@pytest.mark.ci_external
def test_docker_runtime_is_rejected():
    assert "podman only" in render_error("--set", "containerRuntime=docker")


@pytest.mark.ci_external
def test_long_sandbox_name_is_rejected():
    assert "19-character" in render_error("--set", "sandboxName=a-very-long-sandbox-name")


@pytest.mark.ci_external
def test_invalid_secret_name_is_rejected():
    assert "invalid secret name" in render_error("--set", "inference.secretName=Bad_Name")


# -- saw-bom chart and cross-chart contract -------------------------------------

def render_bom_chart():
    result = helm_template(BOM_CHART)
    assert result.returncode == 0, result.stderr
    [cm] = [d for d in yaml.safe_load_all(result.stdout) if d]
    return cm


@pytest.mark.ci_external
def test_saw_bom_chart_ships_data_only_no_executables():
    cm = render_bom_chart()
    assert cm["metadata"]["name"] == "saw-bom-profiles"
    assert "apply_bom.py" not in cm["data"]
    profile_re = r"profiles__[^_]+(?:-[^_]+)*__[a-z0-9-]+__(workspace|providers|sandbox)\.yaml"
    harness_re = r"harness__[^_]+(?:-[^_]+)*__.+|harness-index\.yaml"
    assert all(re.fullmatch(profile_re, k) or re.fullmatch(harness_re, k)
               for k in cm["data"]), list(cm["data"])


def test_rendered_inputs_validate_in_the_shipped_installer(tmp_path, default_docs):
    """Lay out /run/saw exactly as saw-mount-inputs would from the two charts,
    then run the installer that the chart ships: `validate` must pass."""
    docs = render(*PATTERN_SAW_SETTINGS)
    run_saw = tmp_path / "run-saw"
    for key, value in installer_data(docs).items():
        (run_saw / "installer").mkdir(parents=True, exist_ok=True)
        (run_saw / "installer" / key).write_text(value)
    for key, value in render_bom_chart()["data"].items():
        (run_saw / "profiles").mkdir(exist_ok=True)
        (run_saw / "profiles" / key).write_text(value)
    for secret, data in {"inference": {"provider": "build"},
                         "web-search": {"provider": "brave"}}.items():
        (run_saw / "secrets" / secret).mkdir(parents=True)
        for key, value in data.items():
            (run_saw / "secrets" / secret / key).write_text(value)
    result = subprocess.run([sys.executable, str(run_saw / "installer" / "apply_bom.py"),
                             "validate", "--inputs", str(run_saw)], capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "inputs are valid" in result.stdout
    assert "2 workspace(s) ['cuda-dev', 'default']" in result.stdout
    assert "3 credential(s)" in result.stdout


# -- per-SAW namespaces ----------------------------------------------------------

def all_docs(*args, namespace="saw-alice"):
    result = helm_template(CHART, "--set", "sandboxName=saw-test", *args, namespace=namespace)
    assert result.returncode == 0, result.stderr
    return [d for d in yaml.safe_load_all(result.stdout) if d]


def root_source(docs):
    vm = next(d for d in docs if d["kind"] == "VirtualMachine")
    return vm["spec"]["dataVolumeTemplates"][0]["spec"]


@pytest.mark.ci_external
def test_the_root_disk_is_imported_from_the_golden_image_by_default():
    """No Job bootstraps a DataSource: the VM's disk template imports the
    golden image from the internal registry, which the namespace may pull."""
    # A generated release candidate pins source.releaseGatewayImage; clear it
    # so this test exercises the internal-registry default it asserts.
    docs = all_docs("--set-string", "source.releaseGatewayImage=")
    assert root_source(docs)["source"] == {"registry": {
        "url": "docker://image-registry.openshift-image-registry.svc:5000/openshell-agents/openshell-gateway:latest",
        "pullMethod": "node"}}
    shared = [d for d in docs if d["metadata"].get("namespace") == "openshell-agents"]
    assert {(d["kind"], d["roleRef"]["name"]) for d in shared} == {
        ("RoleBinding", "system:image-puller"), ("RoleBinding", "governance-provider-profile-reader")}
    puller = next(d for d in shared if d["roleRef"]["name"] == "system:image-puller")
    assert puller["metadata"]["name"] == "saw-test-saw-alice-golden-image-puller"
    assert puller["subjects"] == [{"apiGroup": "rbac.authorization.k8s.io", "kind": "Group",
                                   "name": "system:serviceaccounts:saw-alice"}]


@pytest.mark.ci_external
def test_a_registry_image_needs_no_disk_resources_in_the_shared_namespace():
    docs = all_docs("--set", "source.registryURL=docker://quay.io/x/disk@sha256:" + "a" * 64,
                    "--set", "source.pullMethod=pod")
    assert root_source(docs)["source"]["registry"] == {"url": "docker://quay.io/x/disk@sha256:" + "a" * 64,
                                                       "pullMethod": "pod"}
    shared = [d for d in docs if d["metadata"].get("namespace") == "openshell-agents"]
    assert [(d["kind"], d["roleRef"]["name"]) for d in shared] == [
        ("RoleBinding", "governance-provider-profile-reader")]
    docs = all_docs("--set", "source.goldenImageURL=docker://quay.io/x/old:1")
    assert root_source(docs)["source"]["registry"]["url"] == "docker://quay.io/x/old:1"


@pytest.mark.ci_external
def test_release_gateway_image_is_only_a_fallback_disk_source():
    """The weekly release pin never overrides an explicit disk source, and the
    GPU Podman disk keeps its own golden image."""
    pin = "docker://ghcr.io/validatedpatterns-sandbox/openshell-gateway@sha256:" + "b" * 64
    docs = all_docs("--set", "source.releaseGatewayImage=" + pin)
    assert root_source(docs)["source"]["registry"]["url"] == pin
    docs = all_docs("--set", "source.releaseGatewayImage=" + pin,
                    "--set", "source.registryURL=docker://quay.io/x/disk:1")
    assert root_source(docs)["source"]["registry"]["url"] == "docker://quay.io/x/disk:1"
    docs = all_docs("--set", "source.releaseGatewayImage=" + pin,
                    "--set", "source.goldenImageURL=docker://quay.io/x/old:1")
    assert root_source(docs)["source"]["registry"]["url"] == "docker://quay.io/x/old:1"
    docs = all_docs("--set", "source.releaseGatewayImage=" + pin,
                    "--set", "source.httpURL=https://example.com/disk.qcow2")
    assert root_source(docs)["source"]["http"] == {"url": "https://example.com/disk.qcow2"}
    docs = all_docs("--set", "source.releaseGatewayImage=" + pin,
                    "--set", "source.dataSource=openshell-gateway")
    assert root_source(docs)["sourceRef"]["kind"] == "DataSource"
    docs = all_docs("--set", "source.releaseGatewayImage=" + pin,
                    "--set", "vm.gpu.enabled=true", "--set", "vm.gpu.deviceName=example.com/gpu")
    assert root_source(docs)["source"]["registry"]["url"] == (
        "docker://image-registry.openshift-image-registry.svc:5000/"
        "openshell-agents/openshell-gateway-gpu:latest")


@pytest.mark.ci_external
def test_a_datasource_is_cloned_when_named():
    docs = all_docs("--set", "source.dataSource=openshell-gateway")
    assert root_source(docs)["sourceRef"] == {"kind": "DataSource", "name": "openshell-gateway",
                                              "namespace": "openshell-agents"}
    role = next(d for d in docs if d["kind"] == "Role" and d["metadata"]["name"].endswith("golden-image"))
    binding = next(d for d in docs if d["kind"] == "RoleBinding" and d["metadata"]["name"].endswith("golden-image"))
    assert role["metadata"]["namespace"] == binding["metadata"]["namespace"] == "openshell-agents"
    # KubeVirt clones the root disk as the namespace's default SA; CDI needs
    # create on datavolumes/source in the source namespace for it. Nothing
    # else may create there.
    assert binding["subjects"] == [{"kind": "ServiceAccount", "name": "default", "namespace": "saw-alice"}]
    assert {"apiGroups": ["cdi.kubevirt.io"], "resources": ["datavolumes/source"],
            "verbs": ["create"]} in role["rules"]
    assert [r for r in role["rules"] if "create" in r["verbs"]] == [
        {"apiGroups": ["cdi.kubevirt.io"], "resources": ["datavolumes/source"], "verbs": ["create"]}]


@pytest.mark.ci_external
def test_nothing_in_another_namespace_when_sharing_the_golden_namespace():
    for args in ((), ("--set", "source.dataSource=openshell-gateway")):
        docs = all_docs(*args, namespace="openshell-agents")
        assert not [d for d in docs if "golden-image" in d["metadata"]["name"]]
    docs = all_docs("--set", "source.httpURL=https://example.com/disk.qcow2")
    assert root_source(docs)["source"] == {"http": {"url": "https://example.com/disk.qcow2"}}
    assert not [d for d in docs if "golden-image" in d["metadata"]["name"]]


@pytest.mark.ci_external
def test_no_user_namespace_gets_keycloak_admin_access():
    """The redirect registrar in Keycloak's namespace registers the web UI
    callbacks; this chart grants nothing outside its own namespace for it and
    no pod in the namespace sees Keycloak credentials."""
    for docs in (all_docs(), all_docs("--set", "oidc.keycloakNamespace=sso")):
        assert not [d for d in docs if "keycloak" in d["metadata"]["name"]]
        assert not [d for d in docs if d["metadata"].get("namespace") in ("saw-keycloak", "sso")]
        assert "initial-admin" not in json.dumps(docs)


@pytest.mark.ci_external
def test_the_webui_route_asks_for_its_redirect_uri():
    route = next(d for d in all_docs() if d["kind"] == "Route" and d["metadata"]["name"] == "saw-test-webui")
    assert route["metadata"]["labels"]["saw.redhat.com/oidc-redirect"] == "true"
    route = next(d for d in all_docs("--set", "dashboard.enabled=false")
                 if d["kind"] == "Route" and d["metadata"]["name"] == "saw-test-webui")
    assert "saw.redhat.com/oidc-redirect" not in route["metadata"]["labels"]


@pytest.mark.ci_external
def test_cluster_scoped_names_include_the_namespace():
    """Two SAWs with the same name in different namespaces must not collide."""
    def names(ns, *args):
        return {(d["kind"], d["metadata"].get("namespace"), d["metadata"]["name"])
                for d in all_docs(*args, namespace=ns)
                if d["kind"].startswith("Cluster") or d["metadata"].get("namespace") not in (None, ns)}
    for args in ((), ("--set", "source.dataSource=openshell-gateway")):
        names_a, names_b = names("saw-a", *args), names("saw-b", *args)
        assert names_a and not names_a & names_b
    # Nothing cluster-wide: no prepare Job, no SCC or registry grants for it.
    assert not [d for d in all_docs() if d["kind"].startswith("Cluster")]


GOV_CHART = ROOT / "charts" / "governance-interceptor"


@pytest.mark.ci_external
def test_governance_interceptor_admits_labelled_saw_namespaces():
    result = run_helm([HELM, "template", "gov", str(GOV_CHART), "--namespace", "openshell-agents"],
                            capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    policy = next(d for d in yaml.safe_load_all(result.stdout) if d and d["kind"] == "NetworkPolicy")
    sources = policy["spec"]["ingress"][0]["from"]
    assert {"podSelector": {"matchLabels": {"kubevirt.io": "virt-launcher"}}} in sources
    assert {"namespaceSelector": {"matchLabels": {"openshell.pattern/saw": "true"}},
            "podSelector": {"matchLabels": {"kubevirt.io": "virt-launcher"}}} in sources


@pytest.mark.ci_external
def test_pattern_puts_keycloak_and_each_saw_in_their_own_namespaces():
    values = yaml.safe_load((ROOT / "values-prod.yaml").read_text())["clusterGroup"]
    namespaces, apps, subs = values["namespaces"], values["applications"], values["subscriptions"]
    assert "keycloak" not in namespaces   # left to a platform Keycloak, if any
    assert namespaces["saw-keycloak"]["targetNamespaces"] == ["saw-keycloak"]
    assert subs["rhbk"]["namespace"] == "saw-keycloak"
    assert apps["openshell-keycloak"]["namespace"] == "saw-keycloak"
    saw = yaml.safe_load((ROOT / "charts/openshell-saw/values.yaml").read_text())
    assert saw["oidc"]["keycloakNamespace"] == "saw-keycloak"
    # Per-user namespaces and apps come from the saw-users chart, not this file.
    assert "saw-alice" not in namespaces
    for gone in ("openshell-saw", "saw-bom", "pattern-secrets"):
        assert gone not in apps, gone
    users_app = apps["saw-users"]
    assert users_app["namespace"] == "openshell-agents"
    assert users_app["path"] == "charts/saw-users"
    # Shared container settings first, then the users.
    assert users_app["extraValueFiles"] == ["/overrides/saw-container.yaml",
                                            "/overrides/saw-users.yaml"]
    assert not (ROOT / "overrides/saw-container-demo.yaml").exists()
    assert users_app["syncPolicy"]["automated"]["prune"] is True
    listed = yaml.safe_load((ROOT / "overrides/saw-users.yaml").read_text())["users"]
    assert listed == []
    for app in ("governance-interceptor", "governance-policy"):
        assert apps[app]["namespace"] == "openshell-agents", app

    users = [{"name": "alice"},
             {"name": "bob", "values": {"deployment": {"mode": "container"}}},
             {"name": "carol", "values": {"deployment": {"mode": "kata"}}}]
    value_files = [flag for file in users_app["extraValueFiles"]
                   for flag in ("-f", str(ROOT / file.lstrip("/")))]
    result = helm_template(ROOT / users_app["path"], *value_files,
                           "--set-json", f"users={json.dumps(users)}",
                           release="saw-users", namespace=users_app["namespace"])
    assert result.returncode == 0, result.stderr
    docs = [doc for doc in yaml.safe_load_all(result.stdout) if doc]
    assert {doc["metadata"]["name"] for doc in docs if doc["kind"] == "Namespace"} == {
        "saw-alice", "saw-bob", "saw-carol",
    }
    user_apps = {doc["metadata"]["name"]: doc["spec"] for doc in docs if doc["kind"] == "Application"}
    assert user_apps["saw-alice"]["source"]["path"] == "charts/openshell-saw"
    for user, runtime_class in (("bob", ""), ("carol", "saw-kata")):
        namespace = f"saw-{user}"
        assert {name for name, spec in user_apps.items() if spec["destination"]["namespace"] == namespace} == {
            namespace, f"{namespace}-gateway", f"{namespace}-bom",
        }
        source = user_apps[f"{namespace}-gateway"]["source"]
        assert source["repoURL"] == "oci://quay.io/ai-openshell/charts/openshell"
        assert source["helm"]["valuesObject"]["server"].get("defaultRuntimeClassName", "") == runtime_class


@pytest.mark.ci_external
def test_vm_logs_its_serial_console(default_docs):
    """The installer logs to the console; make it visible in the pod even when
    the cluster default leaves serial console logging off."""
    devices = default_docs[("VirtualMachine", "saw-test")]["spec"]["template"]["spec"]["domain"]["devices"]
    assert devices["logSerialConsole"] is True


# -- dynamic SSH key provisioning (KubeVirt accessCredentials) -----------------

def access_credentials(docs):
    return docs[("VirtualMachine", "saw-test")]["spec"]["template"]["spec"].get("accessCredentials")


AGENT_CREDS = {"propagationMethod": {"qemuGuestAgent": {"users": ["cloud-user"]}}}


@pytest.mark.ci_external
def test_empty_ssh_key_secret_by_default(default_docs):
    """No key at deploy time: `make saw-vm-ssh` adds one on demand.
    The chart must not own `data`, or upgrades would wipe keys added later."""
    secret = default_docs[("Secret", "saw-test-ssh-pubkey")]
    assert "data" not in secret and "stringData" not in secret
    assert access_credentials(default_docs) == [{"sshPublicKey": {
        "source": {"secret": {"secretName": "saw-test-ssh-pubkey"}}, **AGENT_CREDS}}]
    # cloud-init must not write keys: the guest agent owns authorized_keys.
    assert "ssh_authorized_keys" not in yaml.safe_dump(cloud_config(default_docs))
    assert "setsebool -P virt_qemu_ga_manage_ssh on" in cloud_config(default_docs)["runcmd"][0]


@pytest.mark.ci_external
def test_ssh_key_value_seeds_the_secret():
    docs = render("--set", "sshPublicKey=ssh-ed25519 AAAAtest operator")
    assert docs[("Secret", "saw-test-ssh-pubkey")]["stringData"] == {"key1": "ssh-ed25519 AAAAtest operator"}


@pytest.mark.ci_external
def test_existing_ssh_key_secret_takes_precedence():
    docs = render("--set", "sshPublicKeySecret=openshell-ssh-pubkey",
                  "--set", "sshPublicKey=ssh-ed25519 AAAAignored")
    assert access_credentials(docs)[0]["sshPublicKey"]["source"]["secret"]["secretName"] == "openshell-ssh-pubkey"
    assert ("Secret", "saw-test-ssh-pubkey") not in docs


@pytest.mark.ci_external
def test_pattern_uses_the_on_demand_ssh_key_secret():
    docs = render(*PATTERN_SAW_SETTINGS)
    assert access_credentials(docs)[0]["sshPublicKey"]["source"]["secret"]["secretName"] == "saw-test-ssh-pubkey"
    assert "data" not in docs[("Secret", "saw-test-ssh-pubkey")]


# -- provider profiles (governance-policy) ------------------------------------

GOVERNANCE_PROFILES = ROOT / "charts" / "governance-policy" / "profiles"


@pytest.mark.ci_external
def test_governance_profiles_carry_their_id():
    """OpenShell's profile parser requires `id` (missing field `id` otherwise),
    so the files are only importable with it. The interceptor derives the id
    from the filename and overwrites the field, so it must match."""
    for path in sorted(GOVERNANCE_PROFILES.glob("*.yaml")):
        doc = yaml.safe_load(path.read_text())
        assert doc.get("id") == path.stem, path.name
        assert re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", doc["id"]), path.name


@pytest.mark.ci_external
def test_every_profile_names_its_binaries():
    """OpenShell 0.1.x: a profile whose endpoints list no binaries allows
    nothing, and removed fields (provider_type) must not linger."""
    for path in sorted(GOVERNANCE_PROFILES.glob("*.yaml")):
        doc = yaml.safe_load(path.read_text())
        assert "provider_type" not in doc, path.name
        if doc.get("endpoints"):
            assert doc.get("binaries"), path.name


@pytest.mark.ci_external
def test_tool_actions_copy_matches_governance_policy():
    """The installer cannot read another chart, so the consequential-tool
    list is copied. The two files are the same policy."""
    gov = ROOT / "charts" / "governance-policy" / "tool-actions.yaml"
    copy = CHART / "files" / "installer" / "tool-actions.yaml"
    assert copy.read_text() == gov.read_text()
    assert yaml.safe_load(gov.read_text())["defaultAction"] == "deny"


@pytest.mark.ci_external
def test_installer_disk_ships_the_tool_gate(default_docs):
    data = installer_data(default_docs)
    assert data["tool-actions.yaml"] == (CHART / "files" / "installer" / "tool-actions.yaml").read_text()
    assert "before_tool_call" in data["tool-gate-plugin.mjs"]
    assert "parsePolicy" in data["tool-gate.mjs"]


@pytest.mark.ci_external
def test_governance_policy_configmap_ships_tool_actions():
    result = helm_template(ROOT / "charts" / "governance-policy",
                           release="governance-policy", namespace="openshell-agents")
    assert result.returncode == 0, result.stderr
    docs = [d for d in yaml.safe_load_all(result.stdout) if d]
    policy = next(d for d in docs if d["metadata"]["name"] == "governance-interceptor-policy")
    assert policy["data"]["tool-actions.yaml"] == (
        ROOT / "charts" / "governance-policy" / "tool-actions.yaml").read_text()
    assert "policy.yaml" in policy["data"]


def test_the_installer_manifest_set_is_what_golden_images_verify(default_docs):
    """The files the signer covers are exactly the verifier's fixed set (no
    file a released verify-bundle would not hash)."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("bim", ROOT / "scripts/build-installer-manifest.py")
    bim = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bim)
    covered = [line.split("  ", 1)[1] for line in bim.build_manifest(installer_data(default_docs)).splitlines()]
    verifier = (ROOT / "charts/openshell-saw/files/guest/verify-bundle").read_text()
    fixed = re.search(r'files=\(([^)]*)\)', verifier).group(1).split()
    extras = re.search(r'for extra in (tool-actions[^;]*);', verifier).group(1).split()
    assert sorted(covered) == sorted(fixed + extras)
    image_copy = ROOT / "image-builder-charts/helm/openshell-gateway-image/files/verify-bundle"
    assert image_copy.read_text() == verifier


@pytest.mark.ci_external
def test_create_script_passes_the_keycloak_it_finds():
    text = (ROOT / "scripts" / "openshell-saw-create.sh").read_text()
    assert "oidc.keycloakName=${KC_NAME}" in text and "oidc.realm=${KEYCLOAK_REALM}" in text


@pytest.mark.ci_external
def test_secret_template_matches_the_default_profile():
    """The pattern's values-secret template must give the default profile's
    providers keys of the right type, or the installer refuses them."""
    template = yaml.safe_load((ROOT / "values-secret.yaml.template").read_text())
    secrets = {s["name"]: {f["name"]: f for f in s["fields"]} for s in template["secrets"]}
    providers = []
    for f in (ROOT / "charts/saw-bom/profiles/data-science").glob("*/providers.yaml"):
        providers += yaml.safe_load(f.read_text())["spec"]["providers"]
    for p in providers:
        if not p.get("enabled", True):
            continue
        fields = secrets[p["credentialSecret"]]
        assert p["credentialSecretKey"] in fields, p["name"]
        configured = fields.get("provider", {}).get("value")
        assert configured in (p["type"], {"nvidia": "build"}.get(p["type"])), (p["name"], configured)


def test_custom_inference_profile_validates_in_the_shipped_installer(tmp_path):
    """saw-bom `profiles: [custom-inference]` with an `inference` Secret for a
    custom OpenAI-compatible endpoint (provider/model/url/api_key)."""
    values = tmp_path / "saw-bom.yaml"
    values.write_text("profiles: [custom-inference]\n")
    result = helm_template(BOM_CHART, "-f", str(values))
    assert result.returncode == 0, result.stderr
    [cm] = [d for d in yaml.safe_load_all(result.stdout) if d]
    assert all("__custom-inference__" in k for k in cm["data"])
    docs = render(*PATTERN_SAW_SETTINGS)
    run_saw = tmp_path / "run-saw"
    for key, value in installer_data(docs).items():
        (run_saw / "installer").mkdir(parents=True, exist_ok=True)
        (run_saw / "installer" / key).write_text(value)
    for key, value in cm["data"].items():
        (run_saw / "profiles").mkdir(exist_ok=True)
        (run_saw / "profiles" / key).write_text(value)
    for secret, data in {"inference": {"provider": "custom-inference", "model": "m",
                                       "url": "https://vllm.models.svc/v1"},
                         "web-search": {"provider": "brave"}}.items():
        (run_saw / "secrets" / secret).mkdir(parents=True)
        for key, value in data.items():
            (run_saw / "secrets" / secret / key).write_text(value)
    result = subprocess.run([sys.executable, str(run_saw / "installer" / "apply_bom.py"),
                             "validate", "--inputs", str(run_saw)], capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "1 workspace(s) ['default']" in result.stdout


@pytest.mark.ci_external
def test_inference_secret_carries_an_optional_url():
    """The ExternalSecret reads every key of the Vault entry; `url` is
    optional so cloud-provider entries without it keep working."""
    result = helm_template(ROOT / "charts" / "pattern-secrets")
    assert result.returncode == 0, result.stderr
    es = next(d for d in yaml.safe_load_all(result.stdout) if d and d["metadata"]["name"] == "inference")
    assert es["spec"]["dataFrom"] == [{"extract": {"key": "secret/data/hub/inference"}}]
    assert "data" not in es["spec"]
    tmpl = es["spec"]["target"]["template"]["data"]
    assert set(tmpl) == {"provider", "model", "api_key", "url"}
    assert tmpl["url"] == '{{ index . "url" | default "" }}'


@pytest.mark.ci_external
def test_cleanup_hook_can_be_turned_off():
    """helm uninstall (and deleting the Argo CD app) deletes the VM through a
    pre-delete hook unless cleanupOnDelete is false."""
    hooks = lambda docs: [k for k, d in docs.items()
                          if d["metadata"].get("annotations", {}).get("helm.sh/hook") == "pre-delete"]
    assert ("Pod", "saw-test-cleanup") in hooks(render())
    assert hooks(render("--set", "cleanupOnDelete=false")) == []


@pytest.mark.ci_external
def test_sandbox_image_reconciliation_is_a_separate_opt_in():
    assert not json.loads(installer_data(render("--set", "vm.liveInputs=true"))["config.json"]).get(
        "reconcileSandboxImages")
    enabled = render("--set", "vm.reconcileSandboxImages=true")
    assert json.loads(installer_data(enabled)["config.json"])["reconcileSandboxImages"] is True
    assert "reconcileSandboxImages" in render_error("--set-string", "vm.reconcileSandboxImages=false")


@pytest.mark.ci_external
def test_live_inputs_use_virtiofs_and_drop_the_installer_checksum():
    docs = render("--set", "vm.liveInputs=true")
    spec = docs[("VirtualMachine", "saw-test")]["spec"]["template"]["spec"]
    disks = {d["name"] for d in spec["domain"]["devices"]["disks"]}
    filesystems = {f["name"] for f in spec["domain"]["devices"]["filesystems"]}
    assert disks == {"rootdisk", "cloudinitdisk"}
    assert filesystems == {"saw-installer", "saw-profiles", "saw-proxy-ca", "saw-sec-0", "saw-sec-1"}
    assert all(item["virtiofs"] == {} for item in spec["domain"]["devices"]["filesystems"])
    annotations = docs[("VirtualMachine", "saw-test")]["spec"]["template"]["metadata"]["annotations"]
    assert "openshell.pattern/installer-checksum" not in annotations
    assert "openshell.pattern/cloudinit-checksum" in annotations
    cfg = cloud_config(docs)
    assert "systemctl enable --now saw-inputs.path saw-inputs.timer" in cfg["runcmd"][0]


@pytest.mark.ci_external
@pytest.mark.parametrize("live_inputs", ["true", "false"])
def test_gateway_settings_only_mark_iso_vms_pending_restart(live_inputs):
    flags = ("--set", f"vm.liveInputs={live_inputs}")
    baseline = render(*flags)
    changed = render(*flags, "--set", "governance.timeout=750ms", "--set", "gatewayPki.generation=2")
    config = installer_data(changed)["gateway.toml"]
    assert '"750ms"' in config
    cloud = cloud_config(changed)
    assert written(cloud, "/etc/openshell/gateway.toml").strip() == config.strip()
    assert str(written(cloud, "/etc/openshell/pki-generation")).strip() == "2"
    vm = ("VirtualMachine", "saw-test")
    original = baseline[vm]["spec"]["template"]["metadata"]["annotations"]
    updated = changed[vm]["spec"]["template"]["metadata"]["annotations"]
    assert (original == updated) == (live_inputs == "true")


@pytest.mark.ci_external
def test_live_inputs_still_mark_bootstrap_changes_pending_restart():
    baseline = render("--set", "vm.liveInputs=true")
    changed = render("--set", "vm.liveInputs=true", "--set", "vm.gpu.enabled=true",
                     "--set", "vm.gpu.deviceName=example.com/gpu")
    vm = ("VirtualMachine", "saw-test")
    key = "openshell.pattern/cloudinit-checksum"
    assert (baseline[vm]["spec"]["template"]["metadata"]["annotations"][key]
            != changed[vm]["spec"]["template"]["metadata"]["annotations"][key])


@pytest.mark.ci_external
def test_signing_mode_defaults_to_warn(default_docs):
    config = json.loads(installer_data(default_docs)["config.json"])
    assert config["signing"]["mode"] == "warn"
    assert config["harness"]["cosign"]["identity"] == ""
    assert config["harness"]["cosign"]["issuer"] == "https://token.actions.githubusercontent.com"
    assert config["prune"]["mode"] == "report"
    assert config["prune"]["sandboxes"] is False
    assert "bundle.sigstore.json" not in installer_data(default_docs)
    unit = written(cloud_config(default_docs), "/etc/systemd/system/saw-install.service")
    # saw-stage-installer runs verify-bundle when the golden image has it
    # (PR #54 review, 2); apply_bom.py always runs from the staged copy.
    assert "saw-stage-installer" in unit
    assert unit.index("saw-stage-installer") < unit.index("apply_bom.py install")


@pytest.mark.ci_external
@pytest.mark.parametrize("ttl", [0, 120, 300])
def test_harness_signature_cache_ttl_reaches_installer(ttl):
    docs = render("--set", f"harness.cosign.cacheTtlSeconds={ttl}")
    cfg = json.loads(installer_data(docs)["config.json"])
    assert cfg["harness"]["cosign"]["cacheTtlSeconds"] == ttl


def test_gpu_vm_requires_explicit_device_name():
    assert "vm.gpu.deviceName is required" in render_error("--set", "vm.gpu.enabled=true")


def test_gpu_vm_x86_keeps_default_architecture_and_machine():
    docs = render("--set", "vm.gpu.enabled=true", "--set", "vm.gpu.deviceName=example.com/gpu")
    spec = docs[("VirtualMachine", "saw-test")]["spec"]["template"]["spec"]
    assert "architecture" not in spec
    assert "machine" not in spec["domain"]
    assert spec["domain"]["devices"]["hostDevices"] == [
        {"deviceName": "example.com/gpu", "name": "gpu0"}]
    assert spec["domain"]["resources"]["limits"]["memory"] == "8Gi"


def test_gpu_vm_uses_separate_image_and_grace_shape():
    docs = render("--set", "vm.gpu.enabled=true", "--set", "vm.gpu.count=2",
                  "--set", "vm.gpu.deviceName=example.com/gpu",
                  "--set", "vm.dedicatedCpuPlacement=true",
                  "--set", "vm.architecture=arm64", "--set", "vm.machineType=virt")
    vm = docs[("VirtualMachine", "saw-test")]["spec"]
    assert "openshell-gateway-gpu:latest" in vm["dataVolumeTemplates"][0]["spec"]["source"]["registry"]["url"]
    spec = vm["template"]["spec"]
    assert spec["architecture"] == "arm64"
    assert spec["domain"]["machine"]["type"] == "virt"
    assert spec["domain"]["cpu"]["dedicatedCpuPlacement"] is True
    assert spec["domain"]["resources"]["limits"]["memory"] == "8Gi"
    assert spec["domain"]["devices"]["hostDevices"] == [
        {"deviceName": "example.com/gpu", "name": "gpu0"},
        {"deviceName": "example.com/gpu", "name": "gpu1"}]
    assert "Requires=saw-gpu-devices.service" in written(
        cloud_config(docs), "/etc/systemd/system/saw-install.service.d/gpu.conf")


@pytest.mark.ci_external
def test_enforce_without_trust_material_fails_at_render():
    err = render_error("--set", "signing.mode=enforce")
    assert "signing.mode enforce requires" in err


# -- sandbox web UI routes (sandboxUi, from the SAW-BOM ui.route flag) ---------

def _with_ui(tmp_path, entries, *args):
    values = tmp_path / "ui.yaml"
    values.write_text(yaml.safe_dump({"global": {"clusterDomain": "example.com"},
                                      "accessControl": {"owner": "alice"}, "sandboxUi": entries}))
    return render("-f", str(values), *args)


UI = [{"workspace": "default", "sandbox": "notebook", "proxyPort": 4201, "forwardPort": 14201}]


@pytest.mark.ci_external
def test_a_sandbox_ui_gets_a_route_a_service_port_and_a_vm_port(tmp_path):
    docs = _with_ui(tmp_path, UI)
    route = docs[("Route", "saw-test-default-notebook-ui")]
    assert route["spec"]["host"] == "saw-test-default-notebook-ui.apps.example.com"
    assert route["spec"]["port"]["targetPort"] == "ui-4201"
    assert route["spec"]["tls"]["termination"] == "edge"
    service = docs[("Service", "saw-test-gateway")]
    assert {"name": "ui-4201", "port": 4201, "targetPort": 4201, "protocol": "TCP"} in service["spec"]["ports"]
    assert_gateway_service_ports(docs, extra={(4201, 4201)})
    vm = docs[("VirtualMachine", "saw-test")]
    ports = vm["spec"]["template"]["spec"]["domain"]["devices"]["interfaces"][0]["ports"]
    assert {"name": "ui-4201", "port": 4201, "protocol": "TCP"} in ports


@pytest.mark.ci_external
def test_the_installer_gets_the_route_and_the_owner(tmp_path):
    cfg = json.loads(_with_ui(tmp_path, UI)[("ConfigMap", "saw-test-installer")]["data"]["config.json"])
    assert cfg["sandboxUi"] == [{"workspace": "default", "sandbox": "notebook",
                                 "name": "saw-test-default-notebook-ui",
                                 "host": "saw-test-default-notebook-ui.apps.example.com",
                                 "proxyPort": 4201, "forwardPort": 14201, "portName": "ui-4201"}]
    assert cfg["sandboxUiProxy"]["allowedUsers"] == ["alice"]
    # OpenClaw trusts the owner-only proxy: no gateway token in the UI.
    assert cfg["sandboxUiProxy"]["trustedProxy"] == {
        "enabled": True, "cidrs": ["127.0.0.1/32", "::1/128"], "deviceAutoApprove": True}


@pytest.mark.ci_external
def test_trusted_proxy_can_be_turned_off(tmp_path):
    off = tmp_path / "off.yaml"
    off.write_text(yaml.safe_dump({"sandboxUiProxy": {"trustedProxy": {"enabled": False}}}))
    cfg = json.loads(_with_ui(tmp_path, UI, "-f", str(off))[("ConfigMap", "saw-test-installer")]
                     ["data"]["config.json"])
    assert cfg["sandboxUiProxy"]["trustedProxy"]["enabled"] is False


@pytest.mark.ci_external
def test_sandbox_ui_routes_ask_for_their_redirect_uri(tmp_path):
    docs = _with_ui(tmp_path, UI)
    routes = [d for (kind, _), d in docs.items() if kind == "Route"
              and d["metadata"]["labels"].get("openshell.pattern/sandbox-ui") == "true"]
    assert routes and all(r["metadata"]["labels"]["saw.redhat.com/oidc-redirect"] == "true" for r in routes)
    assert {r["spec"]["host"] for r in routes} == {"saw-test-default-notebook-ui.apps.example.com"}


@pytest.mark.ci_external
def test_no_sandbox_ui_changes_nothing(tmp_path):
    docs = render()
    assert not [k for k in docs if k[0] == "Route" and k[1].endswith("-ui")]
    assert not [p for p in docs[("Service", "saw-test-gateway")]["spec"]["ports"] if p["name"].startswith("ui-")]


@pytest.mark.ci_external
@pytest.mark.parametrize("entry, message", [
    ({"workspace": "Default", "sandbox": "notebook", "proxyPort": 4201, "forwardPort": 14201}, "DNS labels"),
    ({"workspace": "default", "sandbox": "notebook"}, "needs proxyPort and forwardPort"),
])
def test_bad_sandbox_ui_entries_fail_the_render(tmp_path, entry, message):
    values = tmp_path / "ui.yaml"
    values.write_text(yaml.safe_dump({"sandboxUi": [entry]}))
    result = helm_template(CHART, "--set", "sandboxName=saw-test", "-f", str(values))
    assert result.returncode != 0 and message in result.stderr


@pytest.mark.ci_external
def test_the_ca_bundle_reaches_the_installer(tmp_path):
    pem = "-----BEGIN CERTIFICATE-----\nMIIB\n-----END CERTIFICATE-----"
    values = tmp_path / "v.yaml"
    values.write_text(yaml.safe_dump({"oidc": {"caBundle": pem}}))
    config = json.loads(installer_data(render("-f", str(values)))["config.json"])
    assert config["caBundle"] == pem
    assert json.loads(installer_data(render())["config.json"])["caBundle"] == ""


@pytest.mark.ci_external
def test_the_cluster_ca_secret_is_used_for_the_in_cluster_keycloak_only(tmp_path):
    """oidc.clusterCaSecret: the VM mounts that Secret like a provider Secret
    (it waits for it) and the installer trusts its ca-bundle.crt. Not for an
    external issuer, and an explicit caBundle wins."""
    def secret_volumes(docs):
        vols = docs[("VirtualMachine", "saw-test")]["spec"]["template"]["spec"]["volumes"]
        return [v["secret"]["secretName"] for v in vols if "secret" in v]

    docs = render("--set", "oidc.clusterCaSecret=saw-ingress-ca")
    config = json.loads(installer_data(docs)["config.json"])
    assert config["caBundleSecret"] == "saw-ingress-ca"
    assert "saw-ingress-ca" in config["secrets"]
    assert "saw-ingress-ca" in secret_volumes(docs)

    pem = "-----BEGIN CERTIFICATE-----\nMIIB\n-----END CERTIFICATE-----"
    for extra in ({"issuerUrl": "https://sso.example.com/realms/corp"}, {"caBundle": pem}):
        values = tmp_path / "v.yaml"
        values.write_text(yaml.safe_dump({"oidc": {"clusterCaSecret": "saw-ingress-ca", **extra}}))
        docs = render("-f", str(values))
        config = json.loads(installer_data(docs)["config.json"])
        assert config["caBundleSecret"] == ""
        assert "saw-ingress-ca" not in config["secrets"]
        assert "saw-ingress-ca" not in secret_volumes(docs)

    assert json.loads(installer_data(render())["config.json"])["caBundleSecret"] == ""


@pytest.mark.ci_external
def test_the_imperative_jobs_run_playbooks_that_exist():
    """values-prod's imperative jobs, including saw-ingress-ca (the cluster's
    ingress CA into Vault for the users' saw-ingress-ca Secret)."""
    jobs = yaml.safe_load((ROOT / "values-prod.yaml").read_text())["clusterGroup"]["imperative"]["jobs"]
    by_name = {j["name"]: j for j in jobs}
    assert by_name["saw-ingress-ca"]["playbook"] == "ansible/playbooks/saw-ingress-ca.yaml"
    for job in jobs:
        (play,) = yaml.safe_load((ROOT / job["playbook"]).read_text())
        assert play["hosts"] == "localhost", job["name"]
    (play,) = yaml.safe_load((ROOT / "ansible/playbooks/saw-ingress-ca.yaml").read_text())
    assert play["vars"]["prefix_base"] == "hub" and play["vars"]["key_name"] == "cluster-ingress-ca"


@pytest.mark.ci_external
def test_ingress_ca_job_waits_for_vault_initialization_without_logging_secret():
    (play,) = yaml.safe_load((ROOT / "ansible/playbooks/saw-ingress-ca.yaml").read_text())
    vault_task = next(task for task in play["tasks"]
                      if task["name"] == "Read the Vault root token")

    assert vault_task["until"] == "vaultkeys.resources | length > 0"
    assert vault_task["retries"] * vault_task["delay"] <= 270
    assert vault_task["no_log"] is True


@pytest.mark.ci_external
def test_the_installer_configmap_needs_server_side_apply(default_docs):
    """Found live: with client-side apply Argo CD copies an object into its
    last-applied-configuration annotation, which may hold at most 262144
    bytes, and the installer ConfigMap passed that ("metadata.annotations:
    Too long"). saw-users syncs with ServerSideApply; this keeps the
    ConfigMap itself well inside the 1 MiB object limit."""
    cm = default_docs[("ConfigMap", "saw-test-installer")]
    size = len(json.dumps(cm, separators=(",", ":")))
    assert size < 768 * 1024, size


@pytest.mark.ci_external
def test_a_ca_bundle_with_a_private_key_does_not_render(tmp_path):
    """Pasting the TLS Secret instead of its ca-bundle.crt would put the key
    into the installer ConfigMap's config.json."""
    pem = ("-----BEGIN CERTIFICATE-----\nMIIB\n-----END CERTIFICATE-----\n"
           "-----BEGIN PRIVATE KEY-----\nMIIE\n-----END PRIVATE KEY-----")
    values = tmp_path / "v.yaml"
    values.write_text(yaml.safe_dump({"oidc": {"caBundle": pem}}))
    assert "private key" in render_error("-f", str(values))


@pytest.mark.ci_external
def test_the_ca_job_verifies_vault_before_sending_the_root_token():
    (play,) = yaml.safe_load((ROOT / "ansible/playbooks/saw-ingress-ca.yaml").read_text())
    calls = [t["ansible.builtin.uri"] for t in play["tasks"] if "ansible.builtin.uri" in t]
    assert calls and all(c["validate_certs"] is True and c["ca_path"] == "{{ vault_ca }}"
                         for c in calls)
    assert play["vars"]["vault_ca"].endswith("/serviceaccount/service-ca.crt")


@pytest.mark.ci_external
def test_the_ca_job_refuses_an_unverifiable_vault_before_reading_the_token():
    """Live on the GB200 the service CA was there (the Vault calls passed with
    validate_certs); without it the play stops before it reads the token."""
    (play,) = yaml.safe_load((ROOT / "ansible/playbooks/saw-ingress-ca.yaml").read_text())
    names = [t["name"] for t in play["tasks"]]
    guard = names.index("Refuse to send the root token to an unverified Vault")
    assert guard < names.index("Read the Vault root token")
    assert play["tasks"][guard]["when"] == "not vault_ca_file.stat.exists"


# -- review follow-ups (harness hosts, gmail, docker:// with pullMethod pod) --

HARNESS_EGRESS_HOSTS = ["rekor.sigstore.dev", "tuf-repo-cdn.sigstore.dev"]


@pytest.mark.ci_external
def test_egress_allows_sigstore_only_when_harness_bundles_are_on(default_docs):
    """The installer re-verifies a harness image's cosign signature on every
    apply and removes the harness when that fails; without these hosts every
    image harness would be dropped on its first apply."""
    _, allowed = _egress_names(default_docs)
    assert not set(HARNESS_EGRESS_HOSTS) & set(allowed)
    rules, allowed = _egress_names(render("--set", "allowDriverConfig=true"))
    _assert_safe_order(rules)
    assert set(HARNESS_EGRESS_HOSTS) <= set(allowed)
    assert len(allowed) == len(set(allowed))
    # Listed by hand as well: still one rule each.
    _, allowed = _egress_names(render("--set", "allowDriverConfig=true",
                                      "--set-string", "egress.extraAllow[0]=ghcr.io"))
    assert allowed.count("ghcr.io") == 1


SIGSTORE_EGRESS_HOSTS = ["rekor.sigstore.dev", "tuf-repo-cdn.sigstore.dev"]


@pytest.mark.ci_external
def test_egress_allows_sigstore_when_signing_is_enforced(default_docs):
    """warn only logs. enforce checks signatures, including keyless ones,
    so Rekor and the TUF root have to be reachable or the install stops."""
    _, allowed = _egress_names(default_docs)
    assert not set(SIGSTORE_EGRESS_HOSTS) & set(allowed)
    docs = render("--set", "signing.mode=enforce", "--set", "signing.trustKeys[0]=openshell")
    _, allowed = _egress_names(docs)
    assert set(SIGSTORE_EGRESS_HOSTS) <= set(allowed)
    assert "ghcr.io" in allowed
    # Harness already lists them: still one rule each.
    _, allowed = _egress_names(render("--set", "signing.mode=enforce",
                                      "--set", "signing.trustKeys[0]=openshell",
                                      "--set", "allowDriverConfig=true"))
    assert allowed.count("rekor.sigstore.dev") == 1


@pytest.mark.ci_external
def test_egress_allows_the_gmail_api():
    _, allowed = _egress_names(render())
    assert "gmail.googleapis.com" in allowed


@pytest.mark.ci_external
def test_egress_allows_an_outside_registry_only_for_pod_pulls():
    image = "docker://registry.example.net:5000/x/disk@sha256:" + "a" * 64
    _, allowed = _egress_names(render("--set-string", "source.registryURL=" + image))
    assert "registry.example.net" not in allowed      # pullMethod node: the node pulls
    rules, _ = _egress_names(render("--set-string", "source.registryURL=" + image,
                                    "--set", "source.pullMethod=pod"))
    (rule,) = [r for r in rules if r["to"].get("dnsName") == "registry.example.net"]
    assert rule["ports"] == [{"protocol": "TCP", "port": 5000}]
    # Already allowed on 443, in-cluster, or a Docker Hub short name: nothing added.
    for url in ("docker://quay.io/x/disk:1",
                "docker://image-registry.openshift-image-registry.svc:5000/ns/disk:latest",
                "docker://fedora:latest"):
        rules, allowed = _egress_names(render("--set-string", "source.registryURL=" + url,
                                              "--set", "source.pullMethod=pod"))
        assert len(allowed) == len(set(allowed)), url
        assert not [r for r in rules if r["to"].get("dnsName") in
                    ("image-registry.openshift-image-registry.svc", "fedora")], url


@pytest.mark.ci_external
def test_the_vm_runs_on_arm64_too(default_docs):
    """UEFI without Secure Boot, and no smm: smm is x86-only (only needed for
    Secure Boot), and KubeVirt on arm64 refuses it."""
    domain = default_docs[("VirtualMachine", "saw-test")]["spec"]["template"]["spec"]["domain"]
    assert domain["firmware"]["bootloader"]["efi"]["secureBoot"] is False
    assert "smm" not in domain["features"]


# -- deployment backend contract ----------------------------------------------

@pytest.mark.ci_external
def test_explicit_vm_mode_preserves_default_resources():
    assert render() == render("--set", "deployment.mode=vm")


@pytest.mark.ci_external
@pytest.mark.parametrize("mode", ["container", "kata", "confidential"])
def test_unimplemented_backend_never_falls_back_to_vm(mode):
    result = helm_template(CHART, "--set", "sandboxName=saw-test",
                           "--set", f"deployment.mode={mode}")
    assert result.returncode != 0
    if mode == "container":
        assert "deployment.mode=container" in result.stderr and "no VM fallback" in result.stderr
    else:
        assert "deployment.mode" in result.stderr or "/deployment/mode" in result.stderr
    assert not result.stdout.strip()


@pytest.mark.ci_external
@pytest.mark.parametrize("skip_schema", [False, True])
@pytest.mark.parametrize("deployment", [
    {"mode": "typo"}, {"mode": ""}, {"mode": False}, {"mode": 1},
    {"mode": None}, {"mode": []}, {"mod": "container"}, "container", [], None,
])
def test_invalid_deployment_contract_rejected(deployment, skip_schema):
    flags = ["--skip-schema-validation"] if skip_schema else []
    assert "deployment" in render_error(
        *flags, "--set-json", f"deployment={json.dumps(deployment)}")


@pytest.mark.ci_external
@pytest.mark.parametrize("mode", ["container", "kata", "confidential", "typo"])
def test_mode_guard_also_applies_when_schema_validation_is_disabled(mode):
    assert "deployment.mode" in render_error(
        "--skip-schema-validation", "--set", f"deployment.mode={mode}")


@pytest.mark.ci_external
@pytest.mark.parametrize("override,expected", [(None, 180), (360, 360)])
def test_vm_shutdown_grace_exceeds_guest_service_stop_timeout(override, expected):
    args = () if override is None else ("--set", f"vm.terminationGracePeriodSeconds={override}")
    vm = render(*args)[("VirtualMachine", "saw-test")]
    assert vm["spec"]["template"]["spec"]["terminationGracePeriodSeconds"] == expected
    assert "terminationGracePeriodSeconds" not in vm["spec"]["template"]["spec"]["domain"]
