"""Pinned OpenShell chart inputs shared by the ordinary chart tests."""

import hashlib
import json
import os
from pathlib import Path

from helm_cache import run_helm

ROOT = Path(__file__).resolve().parents[2]
CHART_OCI = "oci://quay.io/ai-openshell/charts/openshell"
CHART_VERSION = "0.1.12"
MANIFEST_DIGEST = "sha256:b54e51396fbbbb1ef00b9272590a261c62455ea880ce6f6c0f4c15dbcb3afd94"
PACKAGE_DIGEST = "sha256:fd73cb6ddf84e15ac0be05831f9f405408b0d8c92d9ce2f96cf34197b633e7fb"
SANDBOX_API = "agents.x-k8s.io/v1beta1/Sandbox"


def pinned_archive():
    path = os.environ.get("SAW_UPSTREAM_OPENSHELL_CHART")
    if not path:
        return None
    archive = Path(path)
    with archive.open("rb") as package:
        digest = "sha256:" + hashlib.file_digest(package, "sha256").hexdigest()
    if digest != PACKAGE_DIGEST:
        raise ValueError("OpenShell Helm archive does not match the pinned OCI layer")
    return archive


def render_source(source, namespace, values_file, *, chart=None, api_versions=()):
    settings = source["helm"]
    values_file.write_text(json.dumps(settings["valuesObject"]))
    package = chart or ROOT / source["path"]
    flags = [arg for api in api_versions for arg in ("--api-versions", api)]
    parameters = [arg for parameter in settings.get("parameters", [])
                  for arg in ("--set-string" if parameter.get("forceString") else "--set",
                              f"{parameter['name']}={parameter['value']}")]
    command = ["helm", "template", settings["releaseName"], str(package),
               "--namespace", namespace, "-f", str(values_file), *flags, *parameters]
    return run_helm(command)
