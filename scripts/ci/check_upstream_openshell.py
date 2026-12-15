#!/usr/bin/env python3
"""Verify the APPENG-7247 OCI pin and check the offline Helm render."""

import argparse
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
from urllib.request import Request, urlopen

import yaml

if __package__:
    from .upstream_openshell_checks import check_render
else:
    from upstream_openshell_checks import check_render


ROOT = Path(__file__).resolve().parents[2]
COMPANION_CHART = ROOT / "charts/saw-container-workspace"
RELAY_CHART = ROOT / "charts/saw-workspace-relay"
CHART_REPOSITORY = "quay.io/ai-openshell/charts/openshell"
CHART_OCI = f"oci://{CHART_REPOSITORY}"
CHART_VERSION = "0.1.12"
CHART_FILENAME = f"openshell-{CHART_VERSION}.tgz"
# Quay OCI manifest digest and Helm chart layer digest are distinct pins.
MANIFEST_DIGEST = "sha256:b54e51396fbbbb1ef00b9272590a261c62455ea880ce6f6c0f4c15dbcb3afd94"
PACKAGE_DIGEST = "sha256:fd73cb6ddf84e15ac0be05831f9f405408b0d8c92d9ce2f96cf34197b633e7fb"
MANIFEST_MEDIA_TYPE = "application/vnd.oci.image.manifest.v1+json"
CHART_LAYER_MEDIA_TYPE = "application/vnd.cncf.helm.chart.content.v1.tar+gzip"
KATA_TIMEOUTS = (
    "OPENSHELL_PROVISIONING_REPAIR_WINDOW_SECONDS",
    "OPENSHELL_RUNTIME_BOOTSTRAP_GRACE_SECONDS",
    "OPENSHELL_ATTACH_REQUEST_TIMEOUT_SECONDS",
)
DNS_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?")
SANDBOX_API = "agents.x-k8s.io/v1beta1/Sandbox"


class CheckError(Exception):
    """Diagnostic that can be printed without revealing rendered data."""


def fetch_manifest():
    registry, path = CHART_REPOSITORY.split("/", 1)
    request = Request(f"https://{registry}/v2/{path}/manifests/{CHART_VERSION}",
                      headers={"Accept": MANIFEST_MEDIA_TYPE})
    try:
        with urlopen(request, timeout=30) as response:
            return response.read(1024 * 1024)
    except OSError:
        raise CheckError("Could not fetch the public chart OCI manifest from Quay.") from None


def verify_manifest(raw_manifest):
    if "sha256:" + hashlib.sha256(raw_manifest).hexdigest() != MANIFEST_DIGEST:
        raise CheckError("The chart tag resolves to an unexpected OCI manifest digest.")

    manifest = json.loads(raw_manifest)
    layers = [(layer["mediaType"], layer["digest"]) for layer in manifest["layers"]]
    if manifest["schemaVersion"] != 2 or layers != [(CHART_LAYER_MEDIA_TYPE, PACKAGE_DIGEST)]:
        raise CheckError("The chart manifest must contain a single pinned Helm package layer.")


def helm(operation, *args):
    try:
        result = subprocess.run(["helm", operation, *map(str, args)], capture_output=True,
                                text=True, timeout=90)
    except (OSError, subprocess.TimeoutExpired, UnicodeError):
        raise CheckError(f"Could not complete Helm {operation}.") from None
    if result.returncode:
        # Helm can include untrusted values or rendered Secret data in diagnostics.
        raise CheckError(f"Helm {operation} failed.")
    return result


def stage_chart(local_chart, scratch):
    chart = scratch / CHART_FILENAME
    try:
        if local_chart is None:
            verify_manifest(fetch_manifest())
            helm("pull", CHART_OCI, "--version", CHART_VERSION, "--destination", scratch)
        else:
            shutil.copyfile(local_chart, chart)
        with chart.open("rb") as package:
            digest = "sha256:" + hashlib.file_digest(package, "sha256").hexdigest()
    except OSError:
        raise CheckError("Could not read the chart package.") from None
    if digest != PACKAGE_DIGEST:
        raise CheckError("The Helm package digest does not match the pinned chart layer.")
    return chart


def parse_render(result):
    try:
        documents = [doc for doc in yaml.safe_load_all(result.stdout) if doc is not None]
        if not documents or any(not isinstance(doc, dict) for doc in documents):
            raise CheckError("Helm rendered invalid YAML documents.")
    except yaml.YAMLError:
        raise CheckError("Helm rendered invalid YAML documents.") from None
    return documents


def pilot_applications(scratch, *, release, namespace, mode):
    owner = namespace.removeprefix("saw-")
    if not namespace.startswith("saw-") or len(owner) > 19 or not DNS_LABEL.fullmatch(owner) or release != f"{namespace}-gateway":
        raise CheckError("The default render uses saw-<owner> and saw-<owner>-gateway; use --values for a custom release.")
    # Only supply the owner admission and test-site inputs. The chart and the
    # shipped site override supply the gateway, companion, and policy values.
    site = {
        "gatewayRoute": True,
        "oidc": {"issuer": "https://issuer.example.test/realms/openshell", "caConfigMapName": "pilot-oidc-ca"},
        "proxy": {"url": "http://proxy.example.test:3128", "caConfigMapName": "pilot-proxy-ca"},
        "companionNetwork": {"api": {"to": [{"networks": ["192.0.2.10/32"]}]}},
        "relay": {"egress": [
            {"to": [{"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "openshift-dns"}}}],
             "ports": [{"protocol": "UDP", "port": 53}, {"protocol": "TCP", "port": 53}]},
            {"to": [{"ipBlock": {"cidr": "192.0.2.11/32"}}], "ports": [{"protocol": "TCP", "port": 443}]},
        ]},
    }
    if mode == "kata":
        site["kataRuntimeClassDigest"] = "a" * 64
    inputs = scratch / "pilot-site.json"
    inputs.write_text(json.dumps({
        "global": {"clusterDomain": "example.test"},
        "users": [{"name": owner, "profiles": ["data-science"], "values": {"deployment": {"mode": mode}}}],
        "upstreamWorkspaces": {
            "enabled": True, "site": site,
            "owners": {owner: {"intake": "git", "mode": mode, "profile": "data-science"}},
        },
    }), encoding="utf-8")
    parent = helm("template", "saw-users", ROOT / "charts/saw-users",
                  "-f", ROOT / "overrides/saw-container.yaml", "-f", inputs)
    apps = {doc["metadata"]["name"]: doc for doc in parse_render(parent) if doc.get("kind") == "Application"}
    if release not in apps or namespace not in apps:
        raise CheckError("The GitOps render lacks the upstream gateway or companion Application.")
    return apps[release], apps[namespace]


def render_pilot(chart, *, release, namespace, mode):
    try:
        gateway, companion = pilot_applications(chart.parent, release=release, namespace=namespace, mode=mode)
        gateway_source = gateway["spec"]["source"]
        companion_source = next(source for source in companion["spec"]["sources"]
                                if source["path"] == "charts/saw-container-workspace")
        if any(app["spec"]["destination"]["namespace"] != namespace for app in (gateway, companion)):
            raise CheckError("The pilot Applications must target the workspace namespace.")
        if (gateway_source["repoURL"], gateway_source["targetRevision"], gateway_source["path"]) != (
                CHART_OCI, MANIFEST_DIGEST, "."):
            raise CheckError("The pilot gateway Application must use the pinned native OCI source.")
        validate_pilot_relays(chart.parent, companion["spec"]["sources"], companion_source, namespace)
        documents = []
        for source, package, capabilities in (
            (gateway_source, chart, [SANDBOX_API]),
            (companion_source, COMPANION_CHART, ["policy.networking.k8s.io/v1alpha1/AdminNetworkPolicy",
                                                "admissionregistration.k8s.io/v1/ValidatingAdmissionPolicy"]),
        ):
            release_name = source["helm"]["releaseName"]
            values = chart.parent / f"{package.name}-values.json"
            values.write_text(json.dumps(source["helm"]["valuesObject"]), encoding="utf-8")
            api_flags = [arg for api in capabilities for arg in ("--api-versions", api)]
            result = helm("template", release_name, package, "--namespace", namespace, "-f", values, *api_flags)
            documents.extend(parse_render(result))
    except (KeyError, StopIteration, TypeError, ValueError):
        raise CheckError("The GitOps render has invalid upstream Application sources or destinations.") from None
    return documents


def validate_pilot_relays(scratch, sources, companion_source, namespace):
    slots = companion_source["helm"]["valuesObject"]["workspace"]["slots"]
    expected = sorted(name for name, slot in slots.items() if slot.get("ui"))
    relays = [source["helm"] for source in sources if source["path"] == "charts/saw-workspace-relay"]
    actual = sorted("{workspace}/{sandbox}".format_map(relay["valuesObject"]) for relay in relays)
    if actual != expected:
        raise CheckError("The pilot relay sources must match the approved browser slots.")
    for index, relay in enumerate(relays):
        values = scratch / f"relay-{index}-values.json"
        values.write_text(json.dumps(relay["valuesObject"]), encoding="utf-8")
        try:
            parse_render(helm("template", relay["releaseName"], RELAY_CHART,
                              "--namespace", namespace, "-f", values))
        except CheckError:
            raise CheckError("Helm template failed for a generated workspace relay.") from None


def render(chart, values, *, release, namespace, mode):
    if values is None:
        return render_pilot(chart, release=release, namespace=namespace, mode=mode)
    overrides = {
        "fullnameOverride": release,
        "serviceAccount": {"name": release},
        "sandboxServiceAccount": {"name": f"{release}-sandbox"},
        "server": {
            "tls": {
                "certSecretName": f"{release}-server-tls",
                "clientCaSecretName": f"{release}-public-ca",
                "clientTlsSecretName": f"{release}-peer-tls",
            },
            "sandboxJwt": {"signingSecretName": f"{release}-jwt"},
            "credentialStorage": {"existingSecret": f"{release}-kek"},
        },
    }
    if mode == "kata":
        try:
            base = yaml.safe_load(values.read_text(encoding="utf-8")) or {}
            env = base.get("server", {}).get("extraEnv", []) or []
            if not isinstance(env, list):
                raise TypeError
            preserved = [entry for entry in env if entry.get("name") not in KATA_TIMEOUTS]
        except (AttributeError, TypeError, OSError, UnicodeError, yaml.YAMLError):
            raise CheckError("Could not read the Kata values overlay inputs.") from None
        overrides["server"].update({
            "defaultRuntimeClassName": "saw-kata",
            "extraEnv": preserved + [{"name": name, "value": "900"} for name in KATA_TIMEOUTS],
        })
        overrides["gatewayConfig"] = {
            "openshell.drivers.kubernetes": {"supervisor_runtime_class_name": "saw-kata"},
        }
    overlay = chart.parent / "render-overrides.json"
    overlay.write_text(json.dumps(overrides), encoding="utf-8")
    result = helm("template", release, chart, "--namespace", namespace, "--api-versions",
                  SANDBOX_API, "-f", values, "-f", overlay)
    documents = parse_render(result)

    configs = [doc.get("data") for doc in documents if doc.get("kind") == "ConfigMap"]
    gateway_configs = [config["gateway.toml"] for config in configs
                       if isinstance(config, dict) and "gateway.toml" in config]
    if len(gateway_configs) != 1:
        raise CheckError("The render must contain exactly one gateway.toml ConfigMap entry.")
    gateway_config = gateway_configs[0]
    if not isinstance(gateway_config, str):
        raise CheckError("Helm rendered invalid gateway.toml.")
    try:
        tomllib.loads(gateway_config)
    except tomllib.TOMLDecodeError:
        raise CheckError("Helm rendered invalid gateway.toml.") from None
    route = next((doc for doc in documents if doc.get("kind") == "Route" and doc.get("metadata", {}).get("name") == release), {})
    companion_values = chart.parent / "companion-overrides.json"
    companion_values.write_text(json.dumps({
        "gatewayRelease": release, "routeHost": route.get("spec", {}).get("host", ""),
    }), encoding="utf-8")
    companion = helm("template", namespace, COMPANION_CHART, "--namespace", namespace, "-f", companion_values)
    return documents + parse_render(companion)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--chart", type=Path, help="Verify and use the local pinned .tgz offline")
    parser.add_argument("--mode", choices=("container", "kata"), default="container")
    parser.add_argument("--values", type=Path, help="Use explicit upstream Helm values instead of generated pilot values")
    parser.add_argument("--release", default="saw-pilot-gateway")
    parser.add_argument("--namespace", default="saw-pilot")
    parser.add_argument("--report", type=Path, help="Write a JSON report with findings and pin metadata")
    args = parser.parse_args(argv)
    if len(args.release) > 53 or not DNS_LABEL.fullmatch(args.release):
        parser.error("--release must be a DNS label of at most 53 characters")
    if len(args.namespace) > 63 or not DNS_LABEL.fullmatch(args.namespace):
        parser.error("--namespace must be a DNS label of at most 63 characters")

    context = {"release": args.release, "namespace": args.namespace, "mode": args.mode}
    scope = "combined offline upstream and companion Helm renders with static configuration checks"
    if args.values is None:
        scope += " and Helm validation of generated relay sources"
    report = {
        "scope": scope,
        "chart": CHART_OCI,
        "version": CHART_VERSION,
        "manifest_digest": MANIFEST_DIGEST,
        "registry_manifest_verified": False,
        "package_digest": PACKAGE_DIGEST,
        "package_verified": False,
        **context,
    }
    try:
        with tempfile.TemporaryDirectory(prefix="saw-upstream-openshell-") as directory:
            chart = stage_chart(args.chart, Path(directory))
            report["package_verified"] = True
            report["registry_manifest_verified"] = args.chart is None
            documents = render(chart, args.values, **context)
            try:
                findings = check_render(documents, require_companion=True, **context)
            except (AttributeError, KeyError, TypeError, ValueError):
                # The report shares findings, never rejected TOML or resource values.
                raise CheckError("Helm rendered invalid resources or gateway settings.") from None
    except CheckError as error:
        findings = [str(error)]
    except OSError:
        findings = ["Could not stage the offline Helm render."]

    report["findings"] = findings
    if args.report:
        input_paths = {path.resolve() for path in (args.chart, args.values) if path is not None}
        if args.report.resolve() in input_paths:
            print("The report path must differ from the chart and values paths.", file=sys.stderr)
            return 1
        try:
            args.report.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        except OSError:
            print("Could not write the static check report.", file=sys.stderr)
            return 1
    if findings:
        for finding in findings:
            print(finding, file=sys.stderr)
        return 1

    print(f"Verified OpenShell {CHART_VERSION} package and {args.mode} static render.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
