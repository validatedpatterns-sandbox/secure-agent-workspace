import hashlib
import json
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from scripts.ci import e2e_control, package_installer, publish_installer
from scripts.ci import release_e2e, release_handoff, release_images, weekly_release
from scripts.ci.release_candidate import load_candidate

pytestmark = [pytest.mark.ci_external,
              pytest.mark.skipif(not shutil.which("helm"), reason="Helm is required")]

REPOSITORY = "validatedpatterns-sandbox/secure-agent-workspace"
PACKAGE_RUN, PACKAGE_ATTEMPT, PACKAGE_ID = 1001, 2, 100101
E2E_RUN, E2E_ATTEMPT, E2E_ID = 1002, 3, 100201


def git(root, *args, input_text=None):
    return subprocess.run(["git", *args], cwd=root, input=input_text, text=True,
                          check=True, capture_output=True).stdout.strip()


def actions_workflow(name):
    return yaml.load((ROOT / ".github/workflows" / name).read_text(), Loader=yaml.BaseLoader)


def prepare_package(tmp_path, monkeypatch):
    repo = tmp_path / "candidate"
    repo.mkdir()
    for directory in ("charts", "overrides"):
        shutil.copytree(ROOT / directory, repo / directory, symlinks=True,
                        ignore=shutil.ignore_patterns("*.tgz", "__pycache__", "release-inventory.json"))
    (repo / "scripts").mkdir()
    shutil.copyfile(ROOT / "scripts/saw-profile-catalog.py", repo / "scripts/saw-profile-catalog.py")
    shutil.copyfile(ROOT / ".gitignore", repo / ".gitignore")
    git(repo, "init", "-b", "main")
    git(repo, "config", "user.name", "Release fixture")
    git(repo, "config", "user.email", "release-fixture@example.invalid")
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "Fixture release inputs")
    base = git(repo, "rev-parse", "HEAD")
    git(repo, "update-ref", "refs/remotes/origin/main", base)
    specs = release_images.installer_images()
    records = [release_images.ReleaseRecord(
        spec.name, f"ghcr.io/validatedpatterns-sandbox/{spec.name}",
        "sha256:" + hashlib.sha256(spec.name.encode()).hexdigest(), base, 1000, 1,
        (("linux", "amd64"), ("linux", "arm64")),
    ) for spec in specs]
    github = SimpleNamespace(open_pr=lambda _: None, latest_merged_version=lambda _: None,
                             tagged_versions=set)
    monkeypatch.setattr(weekly_release, "GitHub", lambda *args: github)
    monkeypatch.setattr(weekly_release, "Resolver", lambda *args, **kwargs:
                        SimpleNamespace(images=specs, resolve=lambda _: records))
    assert weekly_release.prepare(repo, "0.1.1", "main", REPOSITORY, "fixture", dry_run=True) == 0
    head = git(repo, "rev-parse", "HEAD")
    assert base != head
    tree = git(repo, "rev-parse", f"{head}^{{tree}}")
    merge = git(repo, "commit-tree", tree, "-p", base, "-p", head, "-m", "Fixture accepted merge")
    artifact = f"{release_handoff.PACKAGE_ARTIFACT}-{PACKAGE_ATTEMPT}"
    archive, metadata = package_installer.package(
        repo, Path("charts/saw-installer"), Path("charts/saw-installer/release-inventory.json"),
        head, PACKAGE_RUN, PACKAGE_ATTEMPT, artifact, tmp_path / "dist")
    candidate = load_candidate(metadata, expected_sha=head, package_workflow_run=PACKAGE_RUN)
    assert candidate["baseGitSha"] == base
    assert {item["name"] for item in candidate["images"]} == {spec.name for spec in specs}
    return repo, head, tree, merge, archive, candidate


def test_full_inventory_package_and_publication_handoff(tmp_path, monkeypatch):
    repo, head, tree, merge, archive, candidate = prepare_package(tmp_path, monkeypatch)
    repeat_attempt = PACKAGE_ATTEMPT + 1
    repeat_archive, repeat_metadata = package_installer.package(
        repo, Path("charts/saw-installer"), Path("charts/saw-installer/release-inventory.json"),
        head, PACKAGE_RUN, repeat_attempt, f"{release_handoff.PACKAGE_ARTIFACT}-{repeat_attempt}",
        tmp_path / "repeat-dist")
    with tarfile.open(archive) as bundle:
        members = bundle.getmembers()
        assert all(member.mtime == 0 for member in members)
        assert bundle.getnames() == sorted(member.name for member in members)
    assert repeat_archive.read_bytes() == archive.read_bytes()
    assert load_candidate(repeat_metadata)["archiveSha256"] == candidate["archiveSha256"]

    package_name = candidate["artifactId"]
    e2e_name = f"{release_handoff.E2E_ARTIFACT}-{E2E_ATTEMPT}"
    e2e_url = f"https://github.com/{REPOSITORY}/actions/runs/{E2E_RUN}"
    pull = {"state": "closed", "merged": True, "merge_commit_sha": merge,
            "head": {"repo": {"full_name": REPOSITORY}, "ref": "release/weekly", "sha": head},
            "base": {"repo": {"full_name": REPOSITORY}, "ref": "main"}}
    package_attempt = {
        "id": PACKAGE_RUN, "workflow_id": 10, "run_attempt": PACKAGE_ATTEMPT,
        "event": "pull_request", "head_branch": "release/weekly", "head_sha": head,
        "head_repository": {"full_name": REPOSITORY}, "status": "completed", "conclusion": "success",
    }
    e2e_attempt = {
        "id": E2E_RUN, "workflow_id": 11, "run_attempt": E2E_ATTEMPT, "html_url": e2e_url,
        "event": "workflow_dispatch", "head_branch": "main", "head_repository": {"full_name": REPOSITORY},
        "status": "completed", "conclusion": "success",
    }
    responses = {
        "pulls/7": pull,
        f"git/commits/{head}": {"tree": {"sha": tree}},
        f"git/commits/{merge}": {"tree": {"sha": tree}},
        f"compare/{head}...{merge}": {"merge_base_commit": {"sha": head}},
        f"actions/workflows/{release_handoff.PACKAGE}": {"id": 10},
        f"actions/workflows/{release_handoff.E2E}": {"id": 11},
        f"actions/workflows/{release_handoff.PACKAGE}/runs?head_sha={head}"
        "&branch=release%2Fweekly&event=pull_request&status=success&per_page=100":
            {"workflow_runs": [package_attempt]},
        f"actions/runs/{PACKAGE_RUN}/attempts/{PACKAGE_ATTEMPT}": package_attempt,
        f"actions/runs/{E2E_RUN}/attempts/{E2E_ATTEMPT}": e2e_attempt,
        f"actions/runs/{PACKAGE_RUN}/artifacts?per_page=100&page=1": {
            "artifacts": [{"name": package_name, "id": PACKAGE_ID, "expired": False}]},
        f"actions/runs/{E2E_RUN}/artifacts?per_page=100&page=1": {
            "artifacts": [{"name": e2e_name, "id": E2E_ID, "expired": False}]},
    }
    dispatched = {}

    def request(method, path, payload=None):
        if method == "GET":
            return responses[path]
        if method == "POST" and path.endswith("/dispatches"):
            workflow = path.split("/")[2]
            expected = actions_workflow(workflow)["on"]["workflow_dispatch"]["inputs"]
            assert payload["inputs"].keys() <= expected.keys()
            assert all(name in payload["inputs"] for name, options in expected.items()
                       if options.get("required") == "true" and "default" not in options)
            dispatched[workflow] = payload["inputs"]
            return None
        assert method == "POST" and (path == "git/refs" or path.startswith("statuses/"))
        return None

    release_handoff.qualify(request, REPOSITORY, "main", 7)
    e2e_inputs = dispatched[release_handoff.E2E]
    assert e2e_inputs["candidate_sha"] == head
    assert e2e_inputs["package_artifact"] == package_name

    output = tmp_path / "prepare-output"
    for key, value in {"GITHUB_REPOSITORY": REPOSITORY, "GITHUB_SERVER_URL": "https://github.com",
                       "GITHUB_RUN_ID": str(E2E_RUN), "GITHUB_RUN_ATTEMPT": str(E2E_ATTEMPT),
                       "GITHUB_OUTPUT": str(output)}.items():
        monkeypatch.setenv(key, value)
    prepare = next(step for step in actions_workflow(release_handoff.E2E)["jobs"]["prepare"]["steps"]
                   if step.get("id") == "control")
    for key, expression in prepare["env"].items():
        if expression.startswith("${{ inputs."):
            field = expression.split(".", 1)[1].split()[0]
            monkeypatch.setenv(key, e2e_inputs.get(field, ""))
    monkeypatch.setenv("CI_DEFAULT_BRANCH", "main")
    monkeypatch.setenv("CI_RUN_URL", e2e_url)
    monkeypatch.setattr(e2e_control, "api", lambda method, path, payload=None:
                        request(method, path.removeprefix(f"/repos/{REPOSITORY}/"), payload))
    e2e_control.prepare()
    assert f"package_id={PACKAGE_ID}\n" in output.read_text()

    result_path = release_e2e.write_result(
        tmp_path, candidate, head, e2e_url, True, E2E_RUN, E2E_ATTEMPT, e2e_name)
    monkeypatch.setenv("CI_RELEASE_RESULT_PATH", str(result_path))
    monkeypatch.setenv("CI_HEAD_SHA", head)
    e2e_control.dispatch_publication()
    args = dispatched["installer-publication.yml"]
    github = SimpleNamespace(repository=REPOSITORY, request=request)
    package_id, e2e_id, result_url = publish_installer.selected_artifacts(
        github, "main", int(args["pr_number"]), args["candidate_sha"], args["merge_sha"],
        int(args["package_run"]), int(args["package_attempt"]), args["package_artifact"],
        int(args["e2e_run"]), int(args["e2e_attempt"]), args["e2e_artifact"])
    assert (package_id, e2e_id, result_url) == (PACKAGE_ID, E2E_ID, e2e_url)
    publisher = publish_installer.Publisher(publish_installer.Git(repo), github, candidate, archive,
                                           PACKAGE_ATTEMPT, package_name, E2E_RUN, E2E_ATTEMPT, e2e_name)
    result = json.loads(result_path.read_text())
    publisher.eligible(merge, result, result_url)
    with pytest.raises(publish_installer.PublishError, match="checksum"):
        publisher.eligible(merge, {**result, "archiveSha256": "sha256:" + "0" * 64}, result_url)

    package_artifacts = responses[f"actions/runs/{PACKAGE_RUN}/artifacts?per_page=100&page=1"]["artifacts"]
    package_artifacts[0]["expired"] = True
    dispatched.clear()
    release_handoff.qualify(request, REPOSITORY, "main", 7)
    assert dispatched == {release_handoff.RECOVERY: {"pr_number": "7"}}

    package_artifacts[0]["expired"] = False
    base = candidate["baseGitSha"]
    squash = git(repo, "commit-tree", tree, "-p", base, "-m", "Fixture equal-tree squash")
    pull["merge_commit_sha"] = squash
    responses[f"git/commits/{squash}"] = {"tree": {"sha": tree}}
    responses[f"compare/{head}...{squash}"] = {"merge_base_commit": {"sha": base}}
    dispatched.clear()
    release_handoff.qualify(request, REPOSITORY, "main", 7)
    assert dispatched == {release_handoff.RECOVERY: {"pr_number": "7"}}
    with pytest.raises(publish_installer.PublishError, match="requalify|repackage|revision|reachable"):
        publisher.eligible(squash, result, result_url)

    (repo / "merge-input.txt").write_text("changed release inputs\n")
    git(repo, "add", "merge-input.txt")
    git(repo, "commit", "-m", "Fixture changed merge inputs")
    changed_merge = git(repo, "rev-parse", "HEAD")
    changed_tree = git(repo, "rev-parse", f"{changed_merge}^{{tree}}")
    pull["merge_commit_sha"] = changed_merge
    responses[f"git/commits/{changed_merge}"] = {"tree": {"sha": changed_tree}}
    responses[f"compare/{head}...{changed_merge}"] = {"merge_base_commit": {"sha": head}}
    dispatched.clear()
    release_handoff.qualify(request, REPOSITORY, "main", 7)
    assert dispatched == {release_handoff.RECOVERY: {"pr_number": "7"}}
    with pytest.raises(publish_installer.PublishError, match="merge changed"):
        publisher.eligible(changed_merge, result, result_url)
