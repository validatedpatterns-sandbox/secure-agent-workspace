import json
import subprocess
from pathlib import Path

import pytest

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import scripts.ci.weekly_release as weekly_release


SHA = "a" * 40


def record(name="saw-openclaw", digest="sha256:" + "b" * 64, run=123, attempt=1):
    return weekly_release.ReleaseRecord(
        name=name,
        repository=f"ghcr.io/example/{name}",
        digest=digest,
        source_commit=SHA,
        workflow_run=run,
        workflow_attempt=attempt,
        platforms=(("linux", "amd64"), ("linux", "arm64")),
    )


def test_update_chart_version_and_inventory_use_the_requested_release(tmp_path):
    chart = tmp_path / "charts/saw-installer/Chart.yaml"
    chart.parent.mkdir(parents=True)
    chart.write_text("version: 0.1.0\n")
    weekly_release.update_chart_version(chart, "0.1.2")
    inventory = tmp_path / "inventory.json"
    weekly_release.write_release_inventory(inventory, "0.1.2", SHA, [record()])
    assert "version: 0.1.2" in chart.read_text()
    assert json.loads(inventory.read_text())["installerVersion"] == "0.1.2"


def test_pr_body_reports_old_and_new_digests_and_producer_attempt():
    old = {"saw-openclaw": "sha256:" + "c" * 64}
    body = weekly_release.pr_body(
        "0.1.2", SHA, "b" * 40, [record()], old, "example/repo")
    assert "Installer version: `0.1.2`" in body
    assert "Candidate base SHA: `" + SHA + "`" in body
    assert "`sha256:" + "c" * 64 + "` → `sha256:" + "b" * 64 + "`" in body
    assert "https://github.com/example/repo/actions/runs/123/attempts/1" in body


def test_version_reservation_rejects_conflicting_or_unpublished_candidates():
    open_pr = {"title": "chore(release): SAW installer v0.1.1", "merged": False}
    with pytest.raises(weekly_release.WeeklyReleaseError, match="open release PR already uses v0.1.1"):
        weekly_release.validate_version_reservation("0.1.2", open_pr, None, set())

    with pytest.raises(weekly_release.WeeklyReleaseError, match="merged v0.1.1 candidate is awaiting publication"):
        weekly_release.validate_version_reservation("0.1.1", None, "0.1.1", set())

    with pytest.raises(weekly_release.WeeklyReleaseError, match="v0.1.1 is already published"):
        weekly_release.validate_version_reservation("0.1.1", None, None, {"0.1.1"})

    weekly_release.validate_version_reservation("0.1.2", None, None, set())
    weekly_release.validate_version_reservation("0.1.1", open_pr, None, {"0.1.0"})


@pytest.mark.parametrize("older,newer", [
    ("0.9.10", "0.10.0"), ("0.10.0-rc.2", "0.10.0-rc.10"),
    ("0.10.0-alpha", "0.10.0-alpha.1"), ("0.10.0-rc.10", "0.10.0"),
])
def test_version_reservation_orders_numeric_and_prerelease_versions(older, newer):
    with pytest.raises(weekly_release.WeeklyReleaseError, match="must be newer"):
        weekly_release.validate_version_reservation(older, None, None, {newer})
    weekly_release.validate_version_reservation(newer, None, None, {older})


def test_version_reservation_compares_tags_and_merged_candidates_by_precedence():
    with pytest.raises(weekly_release.WeeklyReleaseError, match="must be newer than v0.10.0"):
        weekly_release.validate_version_reservation("0.10.0+rebuilt", None, "0.9.0", {"0.10.0"})
    with pytest.raises(weekly_release.WeeklyReleaseError, match="must be newer than v0.11.0"):
        weekly_release.validate_version_reservation("0.10.1", None, "0.11.0", {"0.10.0"})


def test_github_version_sources_ignore_nonrelease_refs_and_unmerged_prs(monkeypatch):
    github = weekly_release.GitHub("example/repo", "fixture")
    closed = {"title": "chore(release): SAW installer v9.0.0", "merged_at": None}

    def request(method, path):
        assert method == "GET"
        if path == "git/matching-refs/tags/":
            return [{"ref": "refs/tags/signed-bundle"}, {"ref": "refs/tags/v0.10.0"}]
        assert "state=closed&head=example:release/weekly&base=main" in path
        if path.endswith("per_page=100&page=1"):
            return [closed] * 99 + [{"title": "chore(release): SAW installer v0.9.0",
                                     "merged_at": "2026-12-22T00:00:00Z"}]
        assert path.endswith("per_page=100&page=2")
        return [{"title": "chore(release): SAW installer v0.11.0",
                 "merged_at": "2026-12-23T00:00:00Z"}]

    monkeypatch.setattr(github, "request", request)
    assert github.tagged_versions() == {"0.10.0"}
    assert github.latest_merged_version("release/weekly") == "0.11.0"


@pytest.fixture
def weekly_repo(tmp_path, monkeypatch):
    root = tmp_path / "repo"
    root.mkdir()
    chart = root / "charts/saw-installer/Chart.yaml"
    chart.parent.mkdir(parents=True)
    chart.write_text("version: 0.1.0\n")
    inventory = root / "charts/saw-installer/release-inventory.json"
    inventory.write_text(json.dumps({"images": [{"name": "saw-openclaw", "digest": "sha256:" + "c" * 64}]}) + "\n")
    subprocess.run(["git", "init", "-b", "main"], cwd=root, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.invalid"], cwd=root, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=root, check=True)
    (root / "base.txt").write_text("base\n")
    subprocess.run(["git", "add", "-A"], cwd=root, check=True)
    subprocess.run(["git", "commit", "-m", "base"], cwd=root, check=True)
    base = subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, check=True, text=True, capture_output=True).stdout.strip()
    git_output(root, "update-ref", "refs/remotes/origin/main", base)

    class FakeResolver:
        def __init__(self, actual_root, repository, token):
            assert actual_root == root
            assert repository == "example/repo"
            assert token == "token"
            self.images = [type("Spec", (), {"name": "saw-openclaw"})()]

        def resolve(self, sha):
            assert sha == base
            return [record()]

    class FakeGitHub:
        def __init__(self):
            self.writes = []
            self.pull = None
            self.tags = set()

        def open_pr(self, branch):
            return self.pull

        def latest_merged_version(self, branch):
            return None

        def tagged_versions(self):
            return self.tags

        def request(self, method, path, payload=None):
            self.writes.append((method, path, payload))
            if method == "POST" and path == "pulls":
                self.pull = {"number": 1, "title": payload["title"],
                             "head": {"sha": git_output(root, "rev-parse", "HEAD")}}
            return {}

        def update_pr(self, number, title, body):
            self.writes.append(("PATCH", f"pulls/{number}", {"title": title, "body": body}))

    monkeypatch.setattr(weekly_release, "Resolver", FakeResolver)
    github = FakeGitHub()
    monkeypatch.setattr(weekly_release, "GitHub", lambda repository, token: github)
    monkeypatch.setattr(weekly_release, "apply_consumers", lambda *args: None)
    monkeypatch.setattr(weekly_release, "regenerate_catalog", lambda *args: None)
    monkeypatch.setattr(weekly_release, "render_checks", lambda *args: None)
    return root, base, inventory, github


def git_output(root, *args):
    return subprocess.run(["git", *args], cwd=root, check=True, text=True,
                          capture_output=True).stdout.strip()


def test_dry_run_commits_locally_but_makes_no_github_writes(weekly_repo):
    root, base, inventory, github = weekly_repo
    assert weekly_release.prepare(root, "0.1.2", "main", "example/repo", "token", True) == 0
    head = git_output(root, "rev-parse", "HEAD")
    assert head != base
    assert github.writes == []
    loaded = json.loads(inventory.read_text())
    assert loaded["baseGitSha"] == base


def test_prepare_rejects_a_base_outside_upstream_main(weekly_repo, monkeypatch):
    root, _, _, _ = weekly_repo
    git_output(root, "commit", "--allow-empty", "-m", "local change")
    local_sha = git_output(root, "rev-parse", "HEAD")
    monkeypatch.setattr(weekly_release, "GitHub", lambda *args: pytest.fail("must check ancestry first"))

    with pytest.raises(weekly_release.WeeklyReleaseError, match="must be reachable from upstream main"):
        weekly_release.prepare(root, "0.1.2", local_sha, "example/repo", "token", dry_run=True)

    assert git_output(root, "rev-parse", "HEAD") == local_sha


def test_prepare_accepts_a_captured_ancestor_of_upstream_main(weekly_repo):
    root, base, inventory, _ = weekly_repo
    git_output(root, "commit", "--allow-empty", "-m", "upstream advanced")
    git_output(root, "update-ref", "refs/remotes/origin/main", "HEAD")
    assert weekly_release.prepare(root, "0.1.2", base, "example/repo", "token", dry_run=True) == 0
    assert json.loads(inventory.read_text())["baseGitSha"] == base


def test_prepare_rejects_an_unused_version_below_an_upstream_tag(weekly_repo, monkeypatch):
    root, base, _, github = weekly_repo
    github.tags = {"0.2.0"}
    monkeypatch.setattr(weekly_release, "Resolver", lambda *args, **kwargs: pytest.fail("must check version first"))
    with pytest.raises(weekly_release.WeeklyReleaseError, match="must be newer than v0.2.0"):
        weekly_release.prepare(root, "0.1.2", base, "example/repo", "token", dry_run=True)
    assert git_output(root, "rev-parse", "HEAD") == base
    assert not github.writes


@pytest.mark.parametrize("dry_run,bot_token,expected", [
    (False, "", None), (False, "fixture-bot", "fixture-bot"),
    (True, "", "fixture-workflow"), (True, "fixture-bot", "fixture-bot"),
])
def test_release_cli_requires_bot_token_for_writes(monkeypatch, capsys, dry_run, bot_token, expected):
    monkeypatch.setenv("RELEASE_PUSH_TOKEN", bot_token)
    monkeypatch.setenv("GH_TOKEN", "fixture-workflow")
    calls = []

    def prepare(root, version, base_ref, repository, token, requested_dry_run):
        calls.append((token, requested_dry_run))
        return 0

    monkeypatch.setattr(weekly_release, "prepare", prepare)
    args = ["--version", "0.1.2", "--repository", "example/repo"]
    if dry_run:
        args.append("--dry-run")

    if expected is None:
        assert weekly_release.main(args) == 1
        assert "RELEASE_PUSH_TOKEN is required for non-dry runs" in capsys.readouterr().err
        assert not calls
    else:
        assert weekly_release.main(args) == 0
        assert calls == [(expected, dry_run)]


def test_identical_rerun_preserves_existing_remote_head(weekly_repo, tmp_path, monkeypatch):
    root, _, _, github = weekly_repo
    remote = tmp_path / "origin.git"
    git_output(root, "init", "--bare", str(remote))
    git_output(root, "remote", "add", "origin", str(remote))
    monkeypatch.setenv("GIT_COMMITTER_DATE", "2026-12-21T00:00:00Z")
    assert weekly_release.prepare(root, "0.1.2", "main", "example/repo", "token") == 0
    original_head = git_output(root, "rev-parse", "HEAD")
    assert git_output(remote, "rev-parse", "refs/heads/release/weekly") == original_head

    monkeypatch.setenv("GIT_COMMITTER_DATE", "2026-12-22T00:00:00Z")
    assert weekly_release.prepare(root, "0.1.2", "main", "example/repo", "token") == 0
    assert git_output(root, "rev-parse", "HEAD") == original_head
    assert git_output(remote, "rev-parse", "refs/heads/release/weekly") == original_head
    assert git_output(root, "status", "--porcelain") == ""
    assert [(method, path) for method, path, _ in github.writes] == [("POST", "pulls")]
