#!/usr/bin/env python3
"""Install and verify a qualified SAW installer release archive."""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tarfile
from pathlib import Path
from typing import Any

try:
    from .release_candidate import DIGEST_RE, CandidateError, load_candidate, verify_archive
except ImportError:  # Direct script execution
    from release_candidate import DIGEST_RE, CandidateError, load_candidate, verify_archive

ROOT = Path(__file__).resolve().parents[2]
INSTALLER_RELEASES = {
    "vm": (
        ("openshell-keycloak", "saw-keycloak"),
        ("saw-users", "openshell-agents"),
        ("openshell-rhdh", "rhdh"),
        ("saw-telemetry", "openshell-agents"),
        ("governance-policy", "openshell-agents"),
        ("governance-interceptor", "openshell-agents"),
    ),
    "container": (
        ("openshell-keycloak", "saw-keycloak"),
        ("agent-sandbox", "agent-sandbox-system"),
        ("saw-users", "openshell-agents"),
        ("openshell-rhdh", "rhdh"),
        ("saw-telemetry", "openshell-agents"),
        ("governance-policy", "openshell-agents"),
        ("governance-interceptor", "openshell-agents"),
    ),
    "kata": (
        ("openshell-keycloak", "saw-keycloak"),
        ("agent-sandbox", "agent-sandbox-system"),
        ("saw-users", "openshell-agents"),
        ("openshell-rhdh", "rhdh"),
        ("saw-kata", "openshift-sandboxed-containers-operator"),
        ("saw-telemetry", "openshell-agents"),
        ("governance-policy", "openshell-agents"),
        ("governance-interceptor", "openshell-agents"),
    ),
}


def installer_releases(mode: str) -> tuple[tuple[str, str], ...]:
    if mode not in INSTALLER_RELEASES:
        raise ReleaseE2EError("MODE must be vm, container, or kata")
    return INSTALLER_RELEASES[mode]


def installer_namespaces(mode: str) -> tuple[str, ...]:
    namespaces = {namespace for _, namespace in installer_releases(mode)}
    namespaces.update(("saw-ciowner", "saw-cisecond", "saw-portal"))
    return tuple(sorted(namespaces))
DIGEST_IMAGE_REFERENCE = re.compile(
    r"(?P<repository>[^\s@\"']+)@(?P<digest>sha256:[0-9a-f]{64})")
TAGGED_IMAGE_REFERENCE = re.compile(
    r"(?P<repository>[^\s@\"']+):(?P<tag>[A-Za-z0-9][A-Za-z0-9._-]*)")


class ReleaseE2EError(Exception):
    pass


def call(args: list[str], env: dict[str, str] | None = None, cwd: Path | None = None):
    return subprocess.run(args, env=env, cwd=cwd, capture_output=True, text=True)


def checked_call(args: list[str], env: dict[str, str], cwd: Path):
    result = call(args, env=env, cwd=cwd)
    if result.returncode:
        raise ReleaseE2EError(f"command failed: {' '.join(args)}\n{result.stderr.strip()}")
    return result


def safe_extract(archive: Path, destination: Path) -> Path:
    destination.mkdir(parents=True, exist_ok=True)
    root = destination / "saw-installer"
    with tarfile.open(archive) as bundle:
        for member in bundle.getmembers():
            target = (destination / member.name).resolve()
            if destination.resolve() not in target.parents:
                raise ReleaseE2EError(f"archive path escapes its destination: {member.name}")
        bundle.extractall(destination, filter="data")
    if not (root / "files/install.sh").is_file():
        raise ReleaseE2EError("archive is missing files/install.sh")
    return root


def install_candidate(
    candidate: dict[str, Any],
    archive: Path,
    mode: str,
    site_values: Path,
    repository_url: str,
    target_revision: str,
    work_dir: Path,
    run_id: str = "",
) -> Path:
    if mode not in {"vm", "container", "kata"}:
        raise ReleaseE2EError("MODE must be vm, container, or kata")
    verify_archive(candidate, archive)
    chart = safe_extract(archive, work_dir)
    env = {
        **os.environ,
        "MODE": mode,
        "SITE_VALUES": str(site_values),
        "GLOBAL_REPO_URL": repository_url,
        "GLOBAL_TARGET_REVISION": target_revision,
    }
    if run_id:
        env["INSTALLER_RUN_ID"] = run_id
    checked_call(["bash", str(chart / "files/install.sh")], env=env, cwd=chart)
    return chart


OWNER = "saw.redhat.com/owner-run-id"
WORKSPACE_NAMESPACES = {"saw-ciowner", "saw-cisecond"}
KATA_RUNTIME_CLASS = "saw-kata"
VM_PINS = {
    "openshell-gateway": ("VirtualMachine", None),
    "saw-credential-proxy": ("Deployment", "credential-proxy"),
}
CONTAINER_PINS = {
    "saw-openclaw": ("Pod", "agent"),
    "saw-kubernetes-runtime": ("Deployment", "reconciler"),
    "saw-openshell-sandbox": ("Pod", "openshell-sandbox-bootstrap"),
}
SHARED_PINS = {"governance-interceptor": ("Deployment", "interceptor")}


def reconciled_revisions(application, repository_url, candidate_sha):
    spec = application["spec"]
    sync = application.get("status", {}).get("sync", {})
    sources = spec.get("sources") or [spec.get("source", {})]
    revisions = sync.get("revisions") or [sync.get("revision")]
    if sync.get("status") != "Synced" or len(sources) != len(revisions):
        return None
    for source, resolved in zip(sources, revisions, strict=True):
        repo = source.get("repoURL", "")
        target = source.get("targetRevision", "")
        if resolved != target:
            return None
        if repo == repository_url and target == candidate_sha:
            continue
        if not (repo.startswith("oci://") and DIGEST_RE.fullmatch(target)):
            return None
    return revisions


def workload_images(document, container_name=None):
    spec = document.get("spec", {})
    kind = document.get("kind")
    if kind == "VirtualMachine":
        for volume in spec.get("dataVolumeTemplates", []):
            yield volume.get("spec", {}).get("source", {}).get("registry", {}).get("url")
        return
    if kind == "DataVolume":
        yield spec.get("source", {}).get("registry", {}).get("url")
        return
    if kind in {"Deployment", "StatefulSet", "DaemonSet", "Job"}:
        spec = spec.get("template", {}).get("spec", {})
    elif kind != "Pod":
        return
    for key in ("containers", "initContainers"):
        for container in spec.get(key, []):
            if container_name is None or container.get("name") == container_name:
                yield container.get("image")


def image_pin_errors(candidate, references, names, mirrors, *, strict=False, evidence=None):
    sources = {image["repository"] for image in candidate["images"]}
    if (not isinstance(mirrors, dict) or any(
            source not in sources or not isinstance(mirror, str)
            or not re.fullmatch(r"[a-z0-9][a-z0-9.:-]*/[a-z0-9._/-]+", mirror)
            or mirror in sources and mirror != source
            for source, mirror in mirrors.items())
            or len(set(mirrors.values())) != len(mirrors)):
        raise ReleaseE2EError("mirrors must map candidate repositories to distinct mirror repositories")
    allowed = {source: source for source in sources}
    allowed.update({mirror: source for source, mirror in mirrors.items()})
    observed: dict[str, dict[str, set[str]]] = {}
    unexpected = set()
    expected_sources = {image["repository"] for image in candidate["images"] if image["name"] in names}
    for reference in references:
        if not isinstance(reference, str):
            continue
        reference = reference.removeprefix("docker://")
        match = DIGEST_IMAGE_REFERENCE.fullmatch(reference)
        if match:
            repository, seen = match.group("repository", "digest")
            host, path = repository.rsplit("/", 1) if "/" in repository else ("", repository)
            repository = f"{host}/{path.split(':', 1)[0]}" if host else path.split(":", 1)[0]
        else:
            tagged = TAGGED_IMAGE_REFERENCE.fullmatch(reference)
            repository, tag = tagged.groups() if tagged else (reference, "missing")
            seen = f"tag {tag}"
        if repository in allowed:
            observed.setdefault(allowed[repository], {}).setdefault(seen, set()).add(reference)
        if strict and allowed.get(repository) not in expected_sources:
            unexpected.add(repository)
    errors = [f"unexpected repository {repository}" for repository in sorted(unexpected)]
    absent = []
    expected = {image["name"]: image for image in candidate["images"]}
    for name in sorted(names):
        if name not in expected:
            errors.append(f"{name} is missing from candidate inventory")
            continue
        image = expected[name]
        actual = observed.get(image["repository"])
        if actual is None:
            absent.append(f"{name} is not deployed with its pinned digest")
        elif set(actual) != {image["digest"]}:
            errors.append(f"{name} uses {', '.join(sorted(actual))}, expected {image['digest']}")
        elif evidence is not None:
            evidence[name] = sorted(actual[image["digest"]])
    return errors, absent


def ready(document):
    kind = document.get("kind")
    status = document.get("status", {})
    spec = document.get("spec", {})
    if kind == "VirtualMachine":
        return status.get("ready") is True
    if kind == "DataVolume":
        return status.get("phase") == "Succeeded"
    if kind == "Job":
        return any(condition.get("type") == "Complete" and condition.get("status") == "True"
                   for condition in status.get("conditions", []))
    if kind == "Pod":
        return status.get("phase") == "Succeeded" or any(
            condition.get("type") == "Ready" and condition.get("status") == "True"
            for condition in status.get("conditions", []))
    if kind == "DaemonSet":
        desired = status.get("desiredNumberScheduled", 0)
        replicas = status.get("numberReady", 0)
    else:
        desired = spec.get("replicas", 1)
        replicas = status.get("readyReplicas", 0)
    return (desired > 0 and replicas == desired
            and status.get("observedGeneration", 0) >= document["metadata"].get("generation", 1))


def owned_by_application(document, applications):
    metadata = document.get("metadata", {})
    namespace, name, kind = metadata.get("namespace"), metadata.get("name"), document.get("kind")
    return any(
        app["spec"]["destination"]["namespace"] == namespace
        and (metadata.get("annotations", {}).get("argocd.argoproj.io/tracking-id", "").split(":", 1)[0]
             == app["metadata"]["name"]
             or any((item.get("kind"), item.get("namespace"), item.get("name")) == (kind, namespace, name)
                    for item in app.get("status", {}).get("resources", [])))
        for app in applications
    )


def live_evidence(candidate, documents, applications, run_id, mode, mirrors, *, kata_nodes=None):
    errors = []
    images: dict[str, dict[str, list[str]]] = {}
    placement: dict[str, dict[str, str]] = {}
    for namespace, names in [
        ("openshell-agents", SHARED_PINS),
        *((namespace, VM_PINS if mode == "vm" else CONTAINER_PINS)
          for namespace in sorted(WORKSPACE_NAMESPACES)),
    ]:
        images[namespace] = {}
        resources = [item for item in documents
                     if item.get("metadata", {}).get("namespace") == namespace
                     and (item["metadata"].get("labels", {}).get(OWNER) == run_id
                          or owned_by_application(item, applications)
                          or any(app["spec"]["destination"]["namespace"] == namespace
                                 and item.get("kind") == "Pod"
                                 and item["metadata"].get("labels", {}).get(
                                     "openshell.ai/gateway-id") == f"{namespace}-gateway"
                                 for app in applications))]
        for name, (kind, container) in names.items():
            matching = [(item, list(workload_images(item, container)))
                        for item in resources if item.get("kind") == kind]
            conflicts, _ = image_pin_errors(
                candidate, (image for _, references in matching for image in references),
                {name}, mirrors, strict=True)
            if conflicts:
                raise ReleaseE2EError(f"{namespace} {name}: {'; '.join(conflicts)}")
            ready_matches = [(item, references) for item, references in matching
                             if references and ready(item)]
            _, absent = image_pin_errors(
                candidate, (image for _, references in ready_matches for image in references),
                {name}, mirrors, evidence=images[namespace])
            errors.extend(f"{namespace}: {error}" for error in absent)
            if kind != "Pod":
                continue
            for pod, _ in ready_matches:
                spec = pod["spec"]
                pod_name = f"{namespace}/{pod['metadata']['name']}"
                runtime_class = spec.get("runtimeClassName")
                if mode == "container" and runtime_class:
                    errors.append(f"{pod_name} uses RuntimeClass {runtime_class} in container mode")
                if mode == "kata":
                    node = spec.get("nodeName")
                    if runtime_class != KATA_RUNTIME_CLASS or node not in (kata_nodes or ()):
                        errors.append(f"{pod_name} must use {KATA_RUNTIME_CLASS} on an eligible Kata node"
                                      f" (observed {runtime_class or 'no RuntimeClass'}, {node or 'no node'})")
                    else:
                        placement[pod_name] = {"nodeName": node, "runtimeClassName": runtime_class}
    return errors, images, placement


def verify_images(candidate, documents, mirrors):
    errors, absent = image_pin_errors(
        candidate, (image for item in documents for image in workload_images(item)),
        {image["name"] for image in candidate["images"]}, mirrors)
    if errors or absent:
        raise ReleaseE2EError("; ".join([*errors, *absent]))


def listed_json(command, args, key="items", *, optional=False):
    result = command(args)
    if result.returncode:
        if optional and "the server doesn't have the resource type" in result.stderr:
            return []
        raise ReleaseE2EError(f"cannot inspect {' '.join(args)}: {result.stderr.strip()}")
    try:
        data = json.loads(result.stdout)
        items = data[key] if key else data
        if not isinstance(items, list) or any(not isinstance(item, dict) for item in items):
            raise ValueError("response is not an object list")
        return items
    except (ValueError, KeyError, TypeError) as exc:
        raise ReleaseE2EError(f"invalid list from {' '.join(args)}") from exc


def oc_documents(command, namespaces=None):
    documents = []
    kinds = ("deployments", "statefulsets", "daemonsets", "jobs", "pods",
             "virtualmachines.kubevirt.io", "datavolumes.cdi.kubevirt.io")
    scopes = [["-n", namespace] for namespace in namespaces] if namespaces else [["-A"]]
    for kind in kinds:
        for scope in scopes:
            documents.extend(listed_json(
                command, ["oc", "get", kind, *scope, "-o", "json"], optional="." in kind))
    return documents


def write_result(
    directory: Path,
    candidate: dict[str, Any],
    candidate_sha: str,
    run_url: str,
    passed: bool,
    e2e_run: int,
    e2e_attempt: int,
    e2e_artifact: str,
    *,
    qualification: dict[str, Any] | None = None,
) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "release-candidate-result.json"
    result = {
        "schemaVersion": 1,
        "candidateGitSha": candidate_sha,
        "archiveSha256": candidate["archiveSha256"],
        "installerVersion": candidate["installerVersion"],
        "packageWorkflowRun": candidate["packageWorkflowRun"],
        "packageWorkflowAttempt": candidate["packageWorkflowAttempt"],
        "packageArtifactId": candidate["artifactId"],
        "e2eWorkflowRun": e2e_run,
        "e2eWorkflowAttempt": e2e_attempt,
        "e2eArtifactId": e2e_artifact,
        "e2eRunUrl": run_url,
        "passed": passed,
    }
    if qualification is not None:
        result["qualification"] = qualification
    path.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n")
    return path


def verify(candidate_path: Path, archive: Path, expected_sha: str, run_url: str,
           command, result_dir: Path, *, package_run: int | None = None,
           package_attempt: int | None = None, package_artifact: str | None = None,
           e2e_run: int, e2e_attempt: int, e2e_artifact: str,
           namespaces: tuple[str, ...] | None = None) -> None:
    candidate = load_candidate(
        candidate_path, expected_sha=expected_sha,
        package_workflow_run=package_run)
    if package_attempt is not None and candidate["packageWorkflowAttempt"] != package_attempt:
        raise ReleaseE2EError("package workflow attempt does not match candidate metadata")
    if package_artifact is not None and candidate["artifactId"] != package_artifact:
        raise ReleaseE2EError("package artifact does not match candidate metadata")
    verify_archive(candidate, archive)
    try:
        mirrors = json.loads(os.environ.get("CI_VERIFIED_MIRRORS", "{}"))
    except json.JSONDecodeError as exc:
        raise ReleaseE2EError("CI_VERIFIED_MIRRORS must be a JSON object") from exc
    verify_images(candidate, oc_documents(command, namespaces), mirrors)
    write_result(result_dir, candidate, expected_sha, run_url, True,
                 e2e_run, e2e_attempt, e2e_artifact)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["install", "verify"])
    parser.add_argument("--metadata", type=Path, default=Path("saw-installer-candidate.json"))
    parser.add_argument("--archive", type=Path, default=Path("saw-installer-0.1.0.tgz"))
    parser.add_argument("--candidate-sha", required=True)
    parser.add_argument("--package-run", type=int)
    parser.add_argument("--package-attempt", type=int)
    parser.add_argument("--package-artifact")
    parser.add_argument("--e2e-run", type=int, default=int(os.environ.get("GITHUB_RUN_ID", "0")))
    parser.add_argument("--e2e-attempt", type=int, default=int(os.environ.get("GITHUB_RUN_ATTEMPT", "0")))
    parser.add_argument("--e2e-artifact", default="pattern-e2e-results")
    parser.add_argument("--mode", choices=["vm", "container", "kata"], default="container")
    parser.add_argument("--site-values", type=Path)
    parser.add_argument("--repository-url", default="")
    parser.add_argument("--work-dir", type=Path, default=Path("release-e2e-work"))
    parser.add_argument("--result-dir", type=Path, default=Path("pattern-e2e-results"))
    parser.add_argument("--run-url", default=os.environ.get("CI_RUN_URL", ""))
    parser.add_argument("--run-id", default=os.environ.get("GITHUB_RUN_ID", ""))
    args = parser.parse_args(argv)
    try:
        candidate = load_candidate(
            args.metadata, expected_sha=args.candidate_sha,
            package_workflow_run=args.package_run)
        if args.action == "install":
            if args.site_values is None:
                raise ReleaseE2EError("--site-values is required for install")
            if not args.repository_url:
                raise ReleaseE2EError("--repository-url is required for install")
            install_candidate(
                candidate, args.archive, args.mode, args.site_values,
                args.repository_url, args.candidate_sha, args.work_dir)
        else:
            verify(
                args.metadata, args.archive, args.candidate_sha, args.run_url, call,
                args.result_dir, package_run=args.package_run,
                package_attempt=args.package_attempt,
                package_artifact=args.package_artifact,
                e2e_run=args.e2e_run, e2e_attempt=args.e2e_attempt,
                e2e_artifact=args.e2e_artifact)
        return 0
    except (CandidateError, ReleaseE2EError, OSError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
