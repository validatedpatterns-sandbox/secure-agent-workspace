#!/usr/bin/env python3
"""Resolve, verify, and pin the images selected by a SAW installer release."""

from __future__ import annotations

import argparse
import io
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
import zipfile

import yaml
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_REPOSITORY = "validatedpatterns-sandbox/secure-agent-workspace"
DEFAULT_REGISTRY_OWNER = "validatedpatterns-sandbox"
PUBLISHER_BRANCH = "main"
INDEX_TYPES = {
    "application/vnd.oci.image.index.v1+json",
    "application/vnd.docker.distribution.manifest.list.v2+json",
}
DIGEST = r"sha256:[0-9a-f]{64}"


class ReleaseImageError(Exception):
    pass


@dataclass(frozen=True)
class Consumer:
    path: str
    pattern: str
    template: str


@dataclass(frozen=True)
class ImageSpec:
    name: str
    workflow: str
    source_paths: tuple[str, ...]
    consumers: tuple[Consumer, ...]


@dataclass(frozen=True)
class ReleaseRecord:
    name: str
    repository: str
    digest: str
    source_commit: str
    workflow_run: int
    workflow_attempt: int
    platforms: tuple[tuple[str, str], ...]


def reference_consumer(path: str, repository: str) -> Consumer:
    # Match only the reference; YAML/JSON quoting and keys stay untouched.
    pattern = rf"(?P<prefix>)(?:{re.escape(repository)})(?:@{DIGEST}|:latest)(?P<suffix>)"
    return Consumer(path, pattern, "{image}")


def installer_images(registry_owner: str = DEFAULT_REGISTRY_OWNER) -> tuple[ImageSpec, ...]:
    repo = f"ghcr.io/{registry_owner}"
    credential = f"{repo}/saw-credential-proxy"
    gateway = f"{repo}/openshell-gateway"
    podman_gateway = f"{repo}/saw-openshell-gateway"
    nemoclaw_cli = f"{repo}/nemoclaw-cli"
    nemoclaw_sandbox = f"{repo}/nemoclaw-sandbox"
    openclaw = f"{repo}/saw-openclaw"
    opencode = f"{repo}/saw-opencode"
    runtime = f"{repo}/saw-kubernetes-runtime"
    sandbox_runtime = f"{repo}/saw-openshell-sandbox"
    interceptor = f"{repo}/governance-interceptor"

    shared_inputs = (".github/actions/build-push-image", ".github/actions/merge-image")
    public_verify = ".github/actions/verify-public-image"
    specs = (
        ImageSpec(
            "openshell-gateway",
            ".github/workflows/build-openshell-gateway.yml",
            ("image-builder-charts/helm/openshell-gateway-image", "scripts/install-gateway-verification.sh", public_verify),
            (Consumer(
                "charts/openshell-saw/values.yaml",
                r"(?P<prefix>^  releaseGatewayImage:[ \t]*)[\"']?(?:(?:docker://)?"
                + re.escape(gateway) + rf"@{DIGEST})?[\"']?(?P<suffix>[ \t]*(?:#[^\n]*)?$)",
                f'"docker://{gateway}@{{digest}}"',
            ),),
        ),
        ImageSpec(
            "saw-openshell-gateway",
            ".github/workflows/build-openshell-supervisor-carry.yml",
            ("openshell-gateway-carry", "openshell-confidential-carry/install-rust.sh", public_verify),
            (
                reference_consumer("charts/openshell-saw/values.yaml", podman_gateway),
                reference_consumer("examples/saw/installer-bom.yaml", podman_gateway),
            ),
        ),
        ImageSpec(
            "nemoclaw-cli",
            ".github/workflows/build-nemoclaw-cli.yml",
            ("image-builder-charts/helm/nemoclaw-cli-imagestream", public_verify),
            (reference_consumer("charts/openshell-saw/values.yaml", nemoclaw_cli),),
        ),
        ImageSpec(
            "saw-credential-proxy",
            ".github/workflows/credential-proxy.yml",
            ("credential-proxy",),
            (Consumer(
                "charts/openshell-saw/values.yaml",
                r"(?P<prefix>\s*# credential-proxy source: )[0-9a-f]{40}\n\s*image: [^\n]+",
                "{source_commit}\n  image: " + credential + "@{digest}",
            ),),
        ),
        ImageSpec(
            "nemoclaw-sandbox",
            ".github/workflows/build-nemoclaw-sandbox.yml",
            ("image-builder-charts/helm/nemoclaw-imagestream", public_verify),
            (
                reference_consumer("charts/saw-bom/profiles", nemoclaw_sandbox),
                reference_consumer("overrides/saw-container.yaml", nemoclaw_sandbox),
            ),
        ),
        ImageSpec(
            "saw-openclaw",
            ".github/workflows/build-openclaw-image.yml",
            ("images/saw-openclaw",),
            (
                reference_consumer("charts/saw-bom/profiles", openclaw),
                reference_consumer("overrides/saw-container.yaml", openclaw),
                reference_consumer("overrides/saw-users-ci.yaml", openclaw),
            ),
        ),
        ImageSpec(
            "saw-opencode",
            ".github/workflows/build-opencode-image.yml",
            ("images/saw-opencode",),
            (reference_consumer("charts/saw-bom/profiles", opencode),),
        ),
        ImageSpec(
            "saw-kubernetes-runtime",
            ".github/workflows/build-kubernetes-runtime.yml",
            (
                "kubernetes-runtime",
                "charts/openshell-saw/files/installer/saw_core.py",
                "charts/openshell-saw/files/installer/saw_admin.py",
                ":(glob)charts/openshell-saw/files/installer/tool-*.mjs",
                "charts/openshell-saw/files/installer/tool-actions.yaml",
                public_verify,
            ),
            (
                reference_consumer("charts/saw-container-workspace/values.yaml", runtime),
                reference_consumer("charts/saw-users/files/companion-values.yaml", runtime),
            ),
        ),
        ImageSpec(
            "saw-openshell-sandbox",
            ".github/workflows/build-openshell-sandbox-carry.yml",
            ("openshell-sandbox-carry", public_verify),
            (Consumer(
                "charts/saw-users/files/openshell-gateway-values.yaml",
                r"(?P<prefix>\s*repository: " + re.escape("validatedpatterns-sandbox/saw-openshell-sandbox") + r"\n\s*digest: )" + DIGEST,
                "{digest}",
            ),),
        ),
        ImageSpec(
            "governance-interceptor",
            ".github/workflows/build-governance-interceptor.yml",
            ("image-builder-charts/helm/governance-interceptor-image", public_verify),
            (reference_consumer("charts/governance-interceptor/values.yaml", interceptor),),
        ),
    )
    return tuple(
        replace(spec, source_paths=spec.source_paths + shared_inputs + (spec.workflow,))
        for spec in specs
    )


class Git:
    def __init__(self, root: Path):
        self.root = root

    def run(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(["git", *args], cwd=self.root, capture_output=True, text=True)

    def require_commit(self, commit: str) -> None:
        result = self.run("cat-file", "-e", f"{commit}^{{commit}}")
        if result.returncode:
            raise ReleaseImageError(f"source commit {commit} is unavailable; fetch full history")

    def source_commit(self, ref: str, paths: tuple[str, ...]) -> str:
        result = self.run("log", "-1", "--first-parent", "--format=%H", ref, "--", *paths)
        if result.returncode or not re.fullmatch(r"[0-9a-f]{40}", result.stdout.strip()):
            raise ReleaseImageError(f"cannot find source commit for {', '.join(paths)} at {ref}")
        return result.stdout.strip()


class GitHub:
    def __init__(self, repository: str, token: str | None):
        self.repository = repository
        self.token = token

    def request(self, path: str, accept: str = "application/json") -> bytes:
        url = f"https://api.github.com/repos/{self.repository}/{path.lstrip('/')}"
        request = urllib.request.Request(url, headers={"Accept": accept, "User-Agent": "saw-release-images"})
        if self.token:
            # GitHub redirects attempt log downloads to a signed URL.
            request.add_unredirected_header("Authorization", f"Bearer {self.token}")
        for attempt in range(4):
            try:
                with urllib.request.urlopen(request, timeout=20) as response:
                    return response.read()
            except urllib.error.HTTPError as exc:
                if exc.code in {404, 410}:
                    raise ReleaseImageError(f"GitHub API returned {exc.code} for {path}") from exc
                error = exc
            except OSError as exc:
                error = exc
            if attempt == 3:
                raise ReleaseImageError(f"GitHub API request failed for {path}: {error}") from error
            time.sleep(2**attempt)

    def runs_for_commit(self, workflow: str, source_commit: str, event: str) -> list[dict[str, Any]]:
        query = (f"actions/workflows/{Path(workflow).name}/runs?"
                 f"event={event}&branch={PUBLISHER_BRANCH}&per_page=100"
                 f"&head_sha={source_commit}")
        body = json.loads(self.request(query))
        return sorted((run for run in body.get("workflow_runs", [])
                       if run.get("path") == workflow and run.get("event") == event
                       and run.get("head_sha") == source_commit and run.get("head_branch") == PUBLISHER_BRANCH
                       and (run.get("head_repository") or {}).get("full_name") == self.repository),
                      key=lambda run: (run["run_number"], run["run_attempt"], run["id"]), reverse=True)

    def attempt_succeeded(self, run_id: int, attempt: int) -> bool:
        item = json.loads(self.request(f"actions/runs/{int(run_id)}/attempts/{int(attempt)}"))
        return item.get("status") == "completed" and item.get("conclusion") == "success"

    def successful_attempts(self, run: dict[str, Any]) -> list[int]:
        """Successful attempts of a run, newest first.

        The runs API reports only the latest attempt's conclusion, so earlier
        attempts of a re-run need their own attempt records. A run whose latest
        attempt failed can still have an earlier successful publication.
        """
        latest = run.get("run_attempt")
        if not isinstance(latest, int) or latest < 1:
            raise ReleaseImageError(f"workflow run {run.get('id')} has no valid attempt")
        attempts = []
        for attempt in range(latest, 0, -1):
            if attempt == latest:
                succeeded = run.get("status") == "completed" and run.get("conclusion") == "success"
            else:
                try:
                    succeeded = self.attempt_succeeded(run["id"], attempt)
                except ReleaseImageError as exc:
                    cause = exc.__cause__
                    if not (isinstance(cause, urllib.error.HTTPError)
                            and cause.code in {404, 410}):
                        raise
                    succeeded = False
            if succeeded:
                attempts.append(attempt)
        return attempts

    def recorded_digest(self, run: dict[str, Any], image_name: str) -> str | None:
        run_id = run["id"]
        attempt = run.get("run_attempt")
        if not isinstance(attempt, int) or attempt < 1:
            raise ReleaseImageError(f"workflow run {run_id} has no valid successful attempt")
        try:
            data = self.request(f"actions/runs/{run_id}/attempts/{attempt}/logs",
                                accept="application/vnd.github+json")
        except ReleaseImageError as exc:
            cause = exc.__cause__
            if isinstance(cause, urllib.error.HTTPError) and cause.code in {404, 410}:
                return None
            raise
        try:
            archive = zipfile.ZipFile(io.BytesIO(data))
        except (zipfile.BadZipFile, OSError) as exc:
            raise ReleaseImageError(f"cannot read logs for workflow run {run_id}") from exc
        marker = re.compile(rf"saw-release-digest:{re.escape(image_name)}=({DIGEST})")
        digests: set[str] = set()
        for name in archive.namelist():
            for line in archive.read(name).decode("utf-8", "replace").splitlines():
                match = marker.search(line)
                if match:
                    digests.add(match.group(1))
        if len(digests) > 1:
            raise ReleaseImageError(f"workflow run {run_id} recorded conflicting digests for {image_name}")
        return next(iter(digests), None)


class Registry:
    def __init__(self, registry_owner: str = DEFAULT_REGISTRY_OWNER):
        self.registry_owner = registry_owner

    def _request(self, path: str, headers: dict[str, str]) -> tuple[str, dict[str, Any]]:
        repository = path.split("/manifests/", 1)[0]
        try:
            token = json.loads(self._raw(f"https://ghcr.io/token?scope=repository:{repository}:pull"))["token"]
            response = urllib.request.urlopen(
                urllib.request.Request(f"https://ghcr.io/v2/{path}", headers={**headers, "Authorization": f"Bearer {token}"}),
                timeout=20,
            )
            body = json.load(response)
        except urllib.error.HTTPError as exc:
            raise ReleaseImageError(f"registry request failed for {repository}: HTTP {exc.code}") from exc
        return response.headers.get("Docker-Content-Digest", ""), body

    def _raw(self, url: str) -> bytes:
        with urllib.request.urlopen(url, timeout=20) as response:
            return response.read()

    def verify(self, image: str, digest: str) -> tuple[tuple[str, str], ...]:
        if not re.fullmatch(DIGEST, digest):
            raise ReleaseImageError(f"invalid digest for {image}: {digest}")
        repository = image.removeprefix("ghcr.io/")
        content_digest, body = self._request(
            f"{repository}/manifests/{digest}",
            {"Accept": ", ".join(sorted(INDEX_TYPES))},
        )
        if content_digest != digest or body.get("mediaType") not in INDEX_TYPES:
            raise ReleaseImageError(f"{image}@{digest} is not a public multi-architecture index")
        platforms = {
            (entry.get("platform", {}).get("os"), entry.get("platform", {}).get("architecture"))
            for entry in body.get("manifests", [])
        }
        if not {("linux", "amd64"), ("linux", "arm64")} <= platforms:
            raise ReleaseImageError(f"{image}@{digest} lacks linux/amd64 or linux/arm64")
        return tuple(sorted(platforms))


class Resolver:
    def __init__(
        self,
        root: Path = ROOT,
        repository: str = DEFAULT_REPOSITORY,
        registry_owner: str = DEFAULT_REGISTRY_OWNER,
        token: str | None = None,
    ):
        self.root = root
        self.git = Git(root)
        self.github = GitHub(repository, token)
        self.registry = Registry(registry_owner)
        self.images = installer_images(registry_owner)

    def image(self, name: str) -> ImageSpec:
        return next((item for item in self.images if item.name == name), None)  # type: ignore[return-value]

    def record(self, spec: ImageSpec, base_ref: str) -> ReleaseRecord:
        self.git.require_commit(base_ref)
        source_commit = self.git.source_commit(base_ref, spec.source_paths)
        repository = f"ghcr.io/{self.registry.registry_owner}/{spec.name}"
        missing = []
        for event in ("push", "workflow_dispatch"):
            # A run whose latest attempt failed can still have an earlier
            # successful publication, so select attempts, not just runs.
            for run in self.github.runs_for_commit(spec.workflow, source_commit, event):
                for attempt in self.github.successful_attempts(run):
                    selected = {**run, "run_attempt": attempt}
                    digest = self.github.recorded_digest(selected, spec.name)
                    if digest is None:
                        missing.append(f"{run['id']}/{attempt}")
                        continue
                    return ReleaseRecord(
                        name=spec.name, repository=repository, digest=digest,
                        source_commit=source_commit,
                        workflow_run=int(run["id"]), workflow_attempt=attempt,
                        platforms=self.registry.verify(repository, digest),
                    )
        if missing:
            raise ReleaseImageError(f"no digest record for {spec.name} at {source_commit} "
                                    f"in successful publisher runs/attempts: {', '.join(missing)}")
        raise ReleaseImageError(f"no successful {spec.workflow} run publishes source commit {source_commit}")

    def resolve(self, base_ref: str) -> list[ReleaseRecord]:
        self.git.require_commit(base_ref)
        return [self.record(spec, base_ref) for spec in self.images]


def apply_consumers(root: Path, spec: ImageSpec, record: ReleaseRecord) -> None:
    for consumer in spec.consumers:
        path = root / consumer.path
        if path.is_dir():
            files = sorted(file for file in path.rglob("*") if file.is_file())
        else:
            files = [path]
        pattern = re.compile(consumer.pattern, re.MULTILINE)
        for file in files:
            text = file.read_text()
            replacement = consumer.template.format(
                image=f"{record.repository}@{record.digest}",
                digest=record.digest,
                source_commit=record.source_commit,
            )
            updated, count = pattern.subn(lambda match: match.group("prefix") + replacement + match.group("suffix") if "suffix" in match.groupdict() else match.group("prefix") + replacement, text)
            if count:
                file.write_text(updated)
            elif file == files[-1] and all(pattern.search(file.read_text()) is None for file in files):
                raise ReleaseImageError(f"cannot pin {record.name} in {consumer.path}")


def regenerate_catalog(root: Path) -> None:
    result = subprocess.run(
        [sys.executable, str(root / "scripts/saw-profile-catalog.py")],
        cwd=root,
        capture_output=True,
        text=True,
    )
    if result.returncode:
        raise ReleaseImageError(f"catalog regeneration failed: {result.stderr.strip()}")


def _field_path(path: str, key: Any) -> str:
    return path if isinstance(key, int) else f"{path}.{key}" if path else str(key)


def validate_rendered(rendered: str, records: list[ReleaseRecord]) -> None:
    """Fail with the YAML field and reference when a release image is unpinned.

    Site mirrors that change the repository are intentionally outside this
    check: an operator-approved mirror override must win over the source pin.
    """
    expected = {record.name: record.digest for record in records}
    names = "|".join(re.escape(name) for name in sorted(expected, key=len, reverse=True))
    owner = next(iter(records)).repository.split("/")[1]
    ref_pattern = re.compile(
        rf"(?:ghcr\.io/{re.escape(owner)}/(?:[^@\s]+/)?|image-registry\.[^\s@]*/[^\s@]+/)"
        rf"(?P<name>{names})(?P<ref>@{DIGEST}|:latest)"
    )
    errors: list[str] = []

    def visit(value: Any, path: str = "") -> None:
        if isinstance(value, dict):
            for key, item in value.items():
                visit(item, _field_path(path, key))
        elif isinstance(value, list):
            for index, item in enumerate(value):
                visit(item, f"{path}[{index}]")
        elif isinstance(value, str):
            for match in ref_pattern.finditer(value):
                name, reference = match.group("name"), match.group("ref")
                if reference == ":latest" or reference.removeprefix("@") != expected[name]:
                    errors.append(f"{path or '<document>'}: {name}{reference} does not match {expected[name]}")

    for document in yaml.safe_load_all(rendered):
        if document is not None:
            visit(document)

    sandbox = expected.get("saw-openshell-sandbox")
    if sandbox:
        pair = re.compile(
            r"(?P<path>[^\n]*repository:\s*validatedpatterns-sandbox/saw-openshell-sandbox\n\s*digest:\s*)(?P<digest>" + DIGEST + r")"
        )
        for match in pair.finditer(rendered):
            if match.group("digest") != sandbox:
                line = rendered[:match.start()].count("\n") + 1
                errors.append(f"line {line}: saw-openshell-sandbox digest {match.group('digest')} does not match {sandbox}")

    if errors:
        raise ReleaseImageError("; ".join(errors))


def render_checks(root: Path, records: list[ReleaseRecord]) -> None:
    commands = [
        ["helm", "template", "release-check", "charts/openshell-saw",
         "--namespace", "saw-release-check", "--set", "sandboxName=release-check"],
        ["helm", "template", "bom-check", "charts/saw-bom", "--set-json",
         'profiles=["data-science","demo-developer","custom-inference"]', "--set", "harnessEnabled=true"],
        ["helm", "template", "container-check", "charts/saw-users", "--namespace", "openshell-agents",
         "-f", "overrides/saw-users.yaml", "-f", "overrides/saw-container.yaml", "-f", "overrides/saw-users-demo.yaml",
         "--set", "users[0].values.deployment.mode=container"],
        ["helm", "template", "kata-check", "charts/saw-users", "--namespace", "openshell-agents",
         "-f", "overrides/saw-users.yaml", "-f", "overrides/saw-container.yaml", "-f", "overrides/saw-users-demo.yaml",
         "--set", "users[0].values.deployment.mode=kata"],
        ["helm", "template", "portal-check", "charts/openshell-rhdh", "--namespace", "rhdh"],
        ["helm", "template", "governance-check", "charts/governance-interceptor", "--namespace", "openshell-agents"],
    ]
    for command in commands:
        result = subprocess.run(command, cwd=root, capture_output=True, text=True)
        if result.returncode:
            raise ReleaseImageError(f"render command failed: {' '.join(command)}\n{result.stderr.strip()}")
        validate_rendered(result.stdout, records)


def write_inventory(path: Path, version: str, base_git_sha: str, records: list[ReleaseRecord]) -> None:
    inventory = {
        "schemaVersion": 1,
        "installerVersion": version,
        "baseGitSha": base_git_sha,
        "images": [
            {"name": record.name, "repository": record.repository, "digest": record.digest}
            for record in records
        ],
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(inventory, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-ref", required=True, help="upstream main revision to release")
    parser.add_argument("--version", required=True, help="installer SemVer, without a leading v")
    parser.add_argument("--repository", default=DEFAULT_REPOSITORY)
    parser.add_argument("--registry-owner", default=DEFAULT_REGISTRY_OWNER)
    parser.add_argument("--root", type=Path, default=ROOT, help=argparse.SUPPRESS)
    parser.add_argument("--inventory", type=Path, help="resolved image inventory JSON to write")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)

    try:
        token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
        resolver = Resolver(args.root, args.repository, args.registry_owner, token=token)
        records = resolver.resolve(args.base_ref)
        if not args.dry_run:
            for spec, record in zip(resolver.images, records, strict=True):
                apply_consumers(args.root, spec, record)
            regenerate_catalog(args.root)
            render_checks(args.root, records)
        if args.inventory:
            write_inventory(args.inventory, args.version, resolver.git.run("rev-parse", args.base_ref).stdout.strip(), records)
        for record in records:
            print(
                f"{record.name}: {record.digest} source={record.source_commit} "
                f"run={record.workflow_run} attempt={record.workflow_attempt} platforms={','.join('/'.join(p) for p in record.platforms)}"
            )
        return 0
    except (ReleaseImageError, OSError, KeyError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
