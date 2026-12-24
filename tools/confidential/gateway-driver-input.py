#!/usr/bin/env python3
"""Resolve public gateway inputs before generating a measured supervisor policy.

The pinned Kubernetes gateway applies environment overrides after deserializing
gateway.toml. Feeding the TOML alone to the driver's Pod constructor therefore
does not reproduce the running gateway. This tool reads reviewed public objects
only; it neither contacts Kubernetes nor reads referenced Secrets.
"""
import argparse
import copy
import hashlib
import json
from pathlib import Path
import re
import sys
import tomllib


# Review these overrides and blueprint-emitter.rs whenever the carry source changes.
OPENSHELL_COMMIT = "c2775b8df05619cdd57cb354ea8cd829ec79ee40"
# crates/openshell-gateway/src/lib.rs:kubernetes_config at OPENSHELL_COMMIT.
OVERRIDES = {
    "OPENSHELL_RUNTIME_BOOTSTRAP_GRACE_SECONDS": "runtime_bootstrap_grace_seconds",
    "OPENSHELL_ATTACH_REQUEST_TIMEOUT_SECONDS": "sandbox_attach_request_timeout_seconds",
    "OPENSHELL_SANDBOX_RUNTIME_IMAGE": "sandbox_runtime_image",
    "OPENSHELL_SUPERVISOR_IMAGE": "supervisor_image",
    "OPENSHELL_K8S_WORKSPACE_DEFAULT_STORAGE_SIZE": "workspace_default_storage_size",
    "OPENSHELL_K8S_WORKSPACE_STORAGE_CLASS": "workspace_storage_class",
}


def resolve(configmap, statefulset):
    metadata = statefulset["metadata"]
    name, namespace = metadata["name"], metadata["namespace"]
    if (statefulset.get("kind") != "StatefulSet" or configmap.get("kind") != "ConfigMap"
            or not name.endswith("-gateway") or configmap["metadata"].get("namespace") != namespace
            or configmap["metadata"]["name"] != name + "-config"
            or metadata.get("deletionTimestamp") or configmap["metadata"].get("deletionTimestamp")):
        raise ValueError("matching gateway public objects are required")
    pod = statefulset["spec"]["template"]["spec"]
    candidates = [container for container in pod["containers"]
                  if container["name"] in {"openshell-gateway", "gateway"}]
    if len(candidates) != 1:
        raise ValueError("exactly one recognized gateway container is required")
    gateway, = candidates
    if gateway.get("envFrom"):
        raise ValueError("expand and review gateway envFrom before generating policy")
    driver = copy.deepcopy(tomllib.loads(configmap["data"]["gateway.toml"])["openshell"]["drivers"]["kubernetes"])
    environment = {}
    for entry in gateway.get("env", []):
        key = entry["name"]
        if key in environment:
            raise ValueError("duplicate gateway environment name")
        environment[key] = entry
    applied = {}
    for variable, field in OVERRIDES.items():
        entry = environment.get(variable)
        if entry is None:
            continue
        if set(entry) != {"name", "value"} or not isinstance(entry["value"], str):
            raise ValueError("driver overrides must be reviewed literal public values")
        value = entry["value"]
        if variable.endswith("_SECONDS"):
            if not re.fullmatch(r"[1-9][0-9]{0,4}", value):
                raise ValueError("invalid gateway timeout override")
            value = int(value)
        elif not value:
            raise ValueError("empty driver override")
        driver[field] = applied[variable] = value
    # Public object hashes identify the exact inputs, including image and mount
    # references. They do not make these observations an attestation approval.
    def digest(value):
        return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return {"driver": driver, "provenance": {
        "gateway": name, "namespace": namespace, "overrides": applied,
        "openshellCommit": OPENSHELL_COMMIT,
        "configDataSHA256": digest(configmap["data"]), "gatewayPodSpecSHA256": digest(pod)}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--configmap", type=Path, required=True)
    parser.add_argument("--statefulset", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True, help="new public input file for review")
    args = parser.parse_args()
    try:
        result = resolve(json.loads(args.configmap.read_text()), json.loads(args.statefulset.read_text()))
        with args.output.open("x") as output:
            output.write(json.dumps(result, indent=2) + "\n")
    except (ValueError, KeyError, TypeError, OSError):
        print("Driver inputs rejected: review matching public gateway objects and literal overrides", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
