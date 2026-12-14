#!/usr/bin/env python3
"""Validate a digest-pinned Argo Application or probe an approved one read-only."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tomllib

import yaml

if __package__:
    from . import check_upstream_openshell as pin
else:
    import check_upstream_openshell as pin


DEFAULT_APPLICATION = pin.ROOT / "tests/fixtures/upstream-openshell-application.yaml"


def check_application(app, *, live=False):
    """Return the release and namespace for a reviewed, single OCI Helm source."""
    if app.get("apiVersion", "argoproj.io/v1alpha1" if live else "") != "argoproj.io/v1alpha1" or (
            app.get("kind", "Application" if live else "") != "Application"):
        raise pin.CheckError("Expected an Argo CD Application.")
    spec = app["spec"]
    source = spec.get("source", {})
    expected = {"repoURL": pin.CHART_OCI, "targetRevision": pin.MANIFEST_DIGEST, "path": "."}
    if spec.get("sources") or source.get("chart") or any(source.get(k) != v for k, v in expected.items()):
        raise pin.CheckError("The Application must use the pinned native OCI source.")

    helm = source.get("helm", {})
    if live and (helm.get("apiVersions") or helm.get("kubeVersion")):
        raise pin.CheckError("The repo-server probe must discover cluster APIs without synthetic capabilities.")
    if any(source.get(key) is not None for key in ("directory", "kustomize", "plugin")):
        raise pin.CheckError("The Application must render the pinned artifact as Helm.")
    release = helm.get("releaseName") or app["metadata"]["name"]
    namespace = spec["destination"]["namespace"]
    for name, limit in ((release, 53), (namespace, 63)):
        if not isinstance(name, str) or len(name) > limit or not pin.DNS_LABEL.fullmatch(name):
            raise pin.CheckError("The Application requires a valid Helm release and destination namespace.")
    return release, namespace


def argocd(context, action, app, *flags):
    # Select the approved stored context without global CLI overrides.
    env = {key: value for key, value in os.environ.items()
           if key not in {"ARGOCD_OPTS", "ARGOCD_SERVER", "ARGOCD_AUTH_TOKEN"}}
    args = ["argocd", "app", action, app, f"--argocd-context={context}", *flags]
    try:
        result = subprocess.run(args, env=env, capture_output=True, text=True, timeout=90)
    except (OSError, subprocess.TimeoutExpired, UnicodeError):
        raise pin.CheckError(f"Could not complete Argo CD Application {action}.") from None
    if result.returncode:
        raise pin.CheckError(f"Argo CD Application {action} failed.")
    return result.stdout


def check_manifests(text, release, namespace):
    docs = {(doc["kind"], doc["metadata"]["name"]): doc for doc in yaml.safe_load_all(text) if doc}
    if any(kind == "Secret" for kind, _ in docs):
        raise pin.CheckError("The repo-server render includes a Secret object.")
    config = docs["ConfigMap", release + "-config"]["data"]["gateway.toml"]
    driver = tomllib.loads(config)["openshell"]["drivers"]["kubernetes"]
    if ("Service", release) not in docs or driver["namespace"] != namespace:
        raise pin.CheckError("The repo-server did not render the expected gateway and namespace.")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--application", type=Path, help="Local Application YAML for the offline check")
    parser.add_argument("--argocd-context", help="Approved Argo CD CLI context with Application read access")
    parser.add_argument("--argocd-app", help="Existing approved synthetic Application to read")
    args = parser.parse_args(argv)
    live = args.argocd_context is not None or args.argocd_app is not None
    if live and (not args.argocd_context or not args.argocd_app or args.application):
        parser.error("Provide both --argocd-context and --argocd-app for the read-only probe.")
    if live and (len(args.argocd_app) > 253 or
                 not all(pin.DNS_LABEL.fullmatch(label) for label in args.argocd_app.split("."))):
        parser.error("--argocd-app must be a DNS subdomain.")

    try:
        if live:
            app = json.loads(argocd(args.argocd_context, "get", args.argocd_app, "--output", "json"))
            release, namespace = check_application(app, live=True)
            rendered = argocd(args.argocd_context, "manifests", args.argocd_app,
                              "--source", "git", "--revision", pin.MANIFEST_DIGEST)
            check_manifests(rendered, release, namespace)
        else:
            app = yaml.safe_load((args.application or DEFAULT_APPLICATION).read_text(encoding="utf-8"))
            check_application(app)
    except pin.CheckError as error:
        print(error, file=sys.stderr)
        return 1
    except (OSError, ValueError, AttributeError, KeyError, TypeError, yaml.YAMLError):
        print("Invalid Application or repo-server manifest data.", file=sys.stderr)
        return 1
    print("Verified pinned Argo CD repo-server render." if live else "Verified offline native OCI Application source.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
