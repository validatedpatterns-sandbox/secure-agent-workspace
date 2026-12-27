#!/usr/bin/env python3
"""Build the SAW installer archive and its qualification metadata."""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import re
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path
from typing import Any

import yaml

try:
    from .release_e2e import INSTALLER_RELEASES, image_pin_errors, workload_images
except ImportError:
    from release_e2e import INSTALLER_RELEASES, image_pin_errors, workload_images

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CHART = "charts/saw-installer"
SHA = re.compile(r"sha256:[0-9a-f]{64}")


class PackageError(Exception):
    pass


def run(command: list[str], cwd: Path) -> None:
    result = subprocess.run(command, cwd=cwd, capture_output=True, text=True)
    if result.returncode:
        raise PackageError(f"command failed: {' '.join(command)}\n{result.stderr.strip()}")


def head_sha(root: Path) -> str:
    result = subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, capture_output=True, text=True)
    if result.returncode or not re.fullmatch(r"[0-9a-f]{40}", result.stdout.strip()):
        raise PackageError("cannot determine the exact candidate Git SHA")
    return result.stdout.strip()


def render_git_args(revision: str) -> list[str]:
    return ["--set-string", "global.repoURL=https://example.invalid/repo.git",
            "--set-string", f"global.targetRevision={revision}"]


def load_inventory(path: Path) -> dict[str, Any]:
    try:
        inventory = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError) as exc:
        raise PackageError(f"cannot read image inventory {path}: {exc}") from exc
    required = {"schemaVersion", "installerVersion", "baseGitSha", "images"}
    if set(inventory) != required or inventory.get("schemaVersion") != 1:
        raise PackageError("image inventory must use schema version 1 with exactly schemaVersion, installerVersion, baseGitSha, and images")
    if not isinstance(inventory.get("baseGitSha"), str) or not re.fullmatch(r"[0-9a-f]{40}", inventory["baseGitSha"]):
        raise PackageError("image inventory has an invalid base Git SHA")
    if not isinstance(inventory.get("images"), list) or not inventory["images"]:
        raise PackageError("image inventory must contain at least one image")
    for image in inventory["images"]:
        if set(image) != {"name", "repository", "digest"} or not all(isinstance(image[key], str) and image[key] for key in image):
            raise PackageError("each image must have non-empty name, repository, and digest")
        if not SHA.fullmatch(image["digest"]):
            raise PackageError(f"image {image['name']} has an invalid digest")
    return inventory


def archive_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as archive:
        for block in iter(lambda: archive.read(1024 * 1024), b""):
            digest.update(block)
    return "sha256:" + digest.hexdigest()


def normalize_archive(archive: Path) -> None:
    # Helm assigns build-time timestamps and can vary the order of tar members.
    with tempfile.TemporaryDirectory(prefix="saw-package-", dir=archive.parent) as directory:
        normalized = Path(directory) / archive.name
        with (
            tarfile.open(archive, mode="r:gz") as source,
            normalized.open("wb") as output,
            gzip.GzipFile(filename="", mode="wb", fileobj=output, mtime=0, compresslevel=9) as compressed,
            tarfile.open(fileobj=compressed, mode="w", format=tarfile.PAX_FORMAT) as bundle,
        ):
            for member in sorted(source.getmembers(), key=lambda entry: entry.name):
                if not member.isfile():
                    raise PackageError(f"Helm archive contains a non-file entry: {member.name}")
                header = tarfile.TarInfo(member.name)
                header.mode = member.mode
                header.size = member.size
                with source.extractfile(member) as contents:
                    bundle.addfile(header, contents)
        normalized.replace(archive)


def require_bundled_dependencies(chart: Path, archive: Path) -> None:
    dependencies = yaml.safe_load((chart / "Chart.yaml").read_text()).get("dependencies", [])
    expected = {f"saw-installer/charts/{item['name']}/Chart.yaml" for item in dependencies}
    with tarfile.open(archive) as bundle:
        names = set(bundle.getnames())
    missing = sorted(expected - names)
    if missing:
        raise PackageError(f"packaged installer is missing dependencies: {', '.join(missing)}")
    if "saw-installer/files/install.sh" not in names:
        raise PackageError("packaged installer is missing files/install.sh")


def package(
    root: Path = ROOT,
    chart: Path = DEFAULT_CHART,
    inventory_path: Path | None = None,
    candidate_sha: str | None = None,
    workflow_run: int = 0,
    workflow_attempt: int = 0,
    artifact_id: str = "",
    destination: Path | None = None,
) -> tuple[Path, Path]:
    chart_path = root / chart
    inventory = load_inventory(root / inventory_path if inventory_path and not inventory_path.is_absolute() else inventory_path)
    candidate_sha = candidate_sha or head_sha(root)
    if candidate_sha != head_sha(root):
        raise PackageError("candidate SHA does not match HEAD; package the exact PR head")
    chart_version = str(yaml.safe_load((chart_path / "Chart.yaml").read_text())["version"])
    if chart_version != inventory["installerVersion"]:
        raise PackageError("chart version does not match the resolved image inventory")
    if workflow_run < 1 or workflow_attempt < 1 or not artifact_id:
        raise PackageError("workflow run, attempt, and artifact ID are required")

    destination = root / destination if destination and not destination.is_absolute() else (destination or root / "dist")
    destination.mkdir(parents=True, exist_ok=True)
    run(["helm", "dependency", "build", str(chart)], root)
    run(["helm", "lint", str(chart)], root)
    run(["helm", "package", str(chart), "--destination", str(destination)], root)
    archive = destination / f"saw-installer-{chart_version}.tgz"
    if not archive.is_file():
        raise PackageError(f"helm did not produce {archive}")
    normalize_archive(archive)
    require_bundled_dependencies(chart_path, archive)

    render_checks(root, archive, inventory, candidate_sha)

    checksum = archive_sha256(archive)
    metadata = {
        **{key: inventory[key] for key in ("schemaVersion", "installerVersion", "baseGitSha", "images")},
        "candidateGitSha": candidate_sha,
        "packageWorkflowRun": workflow_run,
        "packageWorkflowAttempt": workflow_attempt,
        "artifactId": artifact_id,
        "archiveSha256": checksum,
    }
    metadata_path = destination / "saw-installer-candidate.json"
    metadata_path.write_text(json.dumps(metadata, indent=2, sort_keys=True) + "\n")
    return archive, metadata_path



def rendered_documents(root, chart, namespace, release, args):
    result = subprocess.run(
        ["helm", "template", release, str(chart), "--namespace", namespace,
         "--api-versions", "policy.networking.k8s.io/v1alpha1/AdminNetworkPolicy", *args],
        cwd=root, capture_output=True, text=True)
    if result.returncode:
        raise PackageError(f"cannot render {chart}: {result.stderr.strip()}")
    return [document for document in yaml.safe_load_all(result.stdout) if document]


def profile_images(document):
    if document.get("kind") != "ConfigMap":
        return
    data = document.get("data", {})
    if document.get("metadata", {}).get("name") == "saw-bom-profiles":
        for key, value in data.items():
            if key.startswith("profiles__") and key.endswith("__sandbox.yaml"):
                for sandbox in yaml.safe_load(value)["spec"]["sandboxes"]:
                    yield sandbox.get("image")
    if "installer-bom.yaml" in data:
        spec = yaml.safe_load(data["installer-bom.yaml"])["spec"]
        yield spec.get("nemoclaw", {}).get("cliImage")


def render_checks(root: Path, archive: Path, inventory: dict[str, Any],
                  candidate_sha: str | None = None) -> None:
    """Check rendered child releases and the pinned GitOps sources they select."""
    site_values = [item for name in ("saw-users.yaml", "saw-container.yaml",
                                     "governance-profiles.yaml", "saw-users-ci.yaml",
                                     "keycloak-ci.yaml")
                   for item in ("--values", str(root / "overrides" / name))]
    candidate_sha = candidate_sha or inventory["baseGitSha"]
    global_args = [*render_git_args(candidate_sha),
                   "--set", "keycloak.userPasswords.externalSecret.enabled=true"]
    all_images = {item["name"] for item in inventory["images"]}
    vm = {"openshell-gateway", "saw-credential-proxy", "nemoclaw-cli"}
    common = {"saw-openclaw", "governance-interceptor"}
    upstream = {"saw-kubernetes-runtime", "saw-openshell-sandbox"}
    with tempfile.TemporaryDirectory(prefix="saw-package-render-") as temporary:
        extracted = Path(temporary)
        with tarfile.open(archive) as bundle:
            bundle.extractall(extracted, filter="data")
        charts = extracted / "saw-installer/charts"
        for mode, releases in INSTALLER_RELEASES.items():
            rendered = []
            for chart, namespace in releases:
                child = charts / chart
                matches = [child] if child.is_dir() else sorted(charts.glob(f"{chart}-*.tgz"))
                if len(matches) != 1:
                    raise PackageError(f"packaged installer has no exact {chart} dependency")
                parameters = [*site_values, *global_args]
                if chart in {"agent-sandbox", "saw-kata"}:
                    parameters.extend(("--set", "enabled=true"))
                for user in range(2):
                    parameters.extend(("--set", f"users[{user}].values.deployment.mode={mode}"))
                rendered.extend(rendered_documents(root, matches[0], namespace, chart, parameters))
            references = []
            applications = [document for document in rendered if document.get("kind") == "Application"]
            for application in applications:
                spec = application["spec"]
                for source in spec.get("sources") or [spec.get("source", {})]:
                    path = source.get("path")
                    helm = source.get("helm", {})
                    if path not in {"charts/openshell-saw", "charts/saw-bom",
                                    "charts/saw-container-workspace", "charts/saw-runtime-policies"}:
                        continue
                    if source["targetRevision"] != candidate_sha:
                        raise PackageError(f"{path} does not select the candidate revision")
                    values = helm.get("valuesObject") or yaml.safe_load(helm.get("values", "{}"))
                    if path == "charts/saw-runtime-policies":
                        references.append(values.get("runtimeImage"))
                        references.extend(slot.get("image") for slot in values.get("slots", {}).values())
                        continue
                    values_file = extracted / "application-values.yaml"
                    values_file.write_text(yaml.safe_dump(values), encoding="utf-8")
                    rendered.extend(rendered_documents(
                        root, root / path, spec["destination"]["namespace"], helm["releaseName"],
                        ["--values", str(values_file)]))
            for document in rendered:
                references.extend(workload_images(document))
                references.extend(profile_images(document))
            expected = all_images & (common | (vm if mode == "vm" else upstream))
            errors, absent = image_pin_errors(inventory, references, expected, {})
            if errors or absent:
                raise PackageError(f"{mode} render: {'; '.join([*errors, *absent])}")

        # These supported BOM profiles are not enabled on the two-user CI site.
        profiles = {"data-science": {"nemoclaw-sandbox"}, "demo-developer": {"saw-opencode"}}
        for profile, expected in profiles.items():
            documents = rendered_documents(
                root, root / "charts/saw-bom", "saw-profile-check", "saw-bom",
                ["--set-json", "profiles=" + json.dumps([profile])])
            references = (image for document in documents for image in profile_images(document))
            errors, absent = image_pin_errors(inventory, references, all_images & expected, {})
            if errors or absent:
                raise PackageError(f"{profile} profile render: {'; '.join([*errors, *absent])}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inventory", required=True, type=Path)
    parser.add_argument("--candidate-sha", help="exact PR head SHA (default: HEAD)")
    parser.add_argument("--workflow-run", required=True, type=int)
    parser.add_argument("--workflow-attempt", required=True, type=int)
    parser.add_argument("--artifact-id", required=True)
    parser.add_argument("--chart", type=Path, default=Path(DEFAULT_CHART))
    parser.add_argument("--destination", type=Path, default=Path("dist"))
    parser.add_argument("--root", type=Path, default=ROOT, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    try:
        archive, metadata = package(
            root=args.root,
            chart=args.chart,
            inventory_path=args.inventory,
            candidate_sha=args.candidate_sha,
            workflow_run=args.workflow_run,
            workflow_attempt=args.workflow_attempt,
            artifact_id=args.artifact_id,
            destination=args.destination,
        )
        print(archive)
        print(metadata)
        return 0
    except (PackageError, OSError, KeyError, TypeError, ValueError, tarfile.TarError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
