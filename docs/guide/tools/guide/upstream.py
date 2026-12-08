#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11"
# dependencies = ["pyyaml"]
# ///
"""Upstream findings: re-verify, dedupe, cluster, draft, sanitize, and look for existing reports.

Findings and the cluster plan live in findings/upstream.yaml (see data-model.md and
specs/009-upstream-finding-clusters). Nothing here posts anything: /guide:upstream
shows every draft in full and files only approved ones.

Usage:
  uv run tools/guide/upstream.py reverify [--root DIR] [--no-fetch] (--all | ID...)
  uv run tools/guide/upstream.py dedupe [--root DIR]
  uv run tools/guide/upstream.py existing [--root DIR] (ID... | --cluster UC-n)
  uv run tools/guide/upstream.py plan export [--root DIR] [--source S]
  uv run tools/guide/upstream.py plan set [--root DIR] FILE
  uv run tools/guide/upstream.py plan accept [--root DIR] --source S
  uv run tools/guide/upstream.py plan exclude [--root DIR] ID...
  uv run tools/guide/upstream.py plan include [--root DIR] ID...
  uv run tools/guide/upstream.py draft [--root DIR] [--run-id ID] [--offline] ID...
  uv run tools/guide/upstream.py draft [--root DIR] [--run-id ID] [--offline] --cluster UC-n [--related URL]...
  uv run tools/guide/upstream.py cluster sync [--root DIR] UC-n FILE
  uv run tools/guide/upstream.py cluster record [--root DIR] UC-n --status approved|filed|rejected [--filed URL] [--note TEXT]
  uv run tools/guide/upstream.py brainstorm render [--root DIR] [--offline] [--run-id ID] --target DIR --title TEXT UC-n...
  uv run tools/guide/upstream.py brainstorm record [--root DIR] [--offline] [--run-id ID] DOC UC-n...
  uv run tools/guide/upstream.py sanitize [--root DIR] [--offline] FILE...
  uv run tools/guide/upstream.py record [--root DIR] ID --status S [--filed URL] [--note TEXT]

Exit codes: 0 success, 1 sanitize errors, 2 usage or validation error, 3 a cluster
draft is too long even with quotes cut to links, 4 an existing-report search failed
(the output line says `search-failed`; no match could be ruled out).

A draft file starts with `# <issue title>`; everything after the first blank line
is the issue body. All git calls run as `git -C <cache path>`; nothing changes the
working directory.
"""
from __future__ import annotations

import argparse
import datetime as _dt
import functools
import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import yaml

import classify
import fetch
import guidecfg
import runs
import upstreamplan

ACTIVE = guidecfg.ACTIVE_FINDING_STATUSES
MERGEABLE = guidecfg.MERGEABLE_STATUSES
TERMINAL = guidecfg.TERMINAL_STATUSES
DRAFTABLE = guidecfg.DRAFTABLE_STATUSES
TRANSITIONS = guidecfg.FINDING_TRANSITIONS
CLUSTER_ONLY = guidecfg.CLUSTER_ONLY_STATUSES
NOTE_PREFIX = "re-verification"
GITHUB_URL_RE = re.compile(r"https?://github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)")
GITHUB_NON_REPO = {"orgs", "settings", "features", "about", "topics", "marketplace", "sponsors"}
RUN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
REF_RE = re.compile(r"^([^:\s]+)(?::(\d+)(?:-(\d+))?)?$")
STOPWORDS = {"the", "and", "for", "with", "while", "that", "this", "from", "into", "uses", "use",
             "are", "but", "not", "its", "has", "have", "was", "were", "when", "which", "does"}


class UpstreamError(Exception):
    """A finding cannot be processed (unknown id, unknown source, missing cache)."""


@dataclass
class Problem:
    kind: str  # term, pattern, internal-link, secret, private-repo, own-repo
    match: str
    message: str
    severity: str = "error"  # error blocks the draft; warning needs the author's look

    def __str__(self) -> str:
        return f"{self.severity}: [{self.kind}] {self.message}"


@dataclass
class Merge:
    kept: str
    merged: str


# --- findings file --------------------------------------------------------------


def _load(root: Path) -> dict:
    """The whole findings document: findings, the cluster plan, and any other key."""
    return guidecfg.load_findings_file(root)


def _save(root: Path, data: dict) -> None:
    """Prune the plan (members that were dropped, merged, or sent back to review leave
    their open cluster; empty open clusters go), validate it, and write atomically."""
    problems = guidecfg.check_plan(data)  # a malformed plan is reported, never pruned
    if not problems:
        upstreamplan.prune(data)
        problems = guidecfg.check_plan(data)
    if problems:
        raise UpstreamError("findings/upstream.yaml: " + "; ".join(problems))
    guidecfg.save_findings_file(root, data)


def _check_run_id(run_id: str | None) -> None:
    """A run id names a directory under .guide/runs/; refuse anything that could escape it."""
    if run_id is not None and (not RUN_ID_RE.match(run_id) or ".." in run_id):
        raise UpstreamError(f"invalid run id {run_id!r} (letters, digits, '.', '_', '-' only)")


def _find(findings: list[dict], finding_id: str) -> dict:
    try:
        return upstreamplan.find_finding({"findings": findings}, finding_id)
    except upstreamplan.PlanError as err:
        raise UpstreamError(str(err)) from err


def _source(root: Path, finding: dict) -> guidecfg.Source:
    source = guidecfg.load_baseline(root).source(finding.get("source"))
    if source is None:
        raise UpstreamError(f"{finding.get('id')}: unknown source {finding.get('source')!r}")
    return source


def _split_ref(ref: str) -> tuple[str, tuple[int, int] | None]:
    m = REF_RE.match(str(ref).strip())
    if not m:
        return str(ref), None
    if m.group(2) is None:
        return m.group(1), None
    first = int(m.group(2))
    return m.group(1), (first, int(m.group(3) or first))


def _normalize(text: str) -> str:
    return " ".join(text.split())


# --- git helpers ----------------------------------------------------------------


def _git(*args: str) -> subprocess.CompletedProcess:
    return fetch._git(*args, check=False)


def _bare(root: Path, source: guidecfg.Source, git_fetch: bool) -> Path:
    if source.id == guidecfg.SELF_ID:
        # an embedded guide's own host repository, read in place (never cloned into the cache)
        top = guidecfg.host_toplevel(root)
        if top is None:
            raise UpstreamError("the host repository of the 'self' source was not found")
        return top
    bare = Path(root) / ".guide" / "cache" / f"{source.id}.git"
    if git_fetch:
        try:
            return fetch._update_bare(Path(root), source, [])
        except fetch.FetchError as err:
            raise UpstreamError(f"cannot fetch {source.id}: {err}") from err
    if not bare.is_dir():
        raise UpstreamError(f"source {source.id!r} is not fetched (run make fetch-baseline)")
    return bare


def _default_head(bare: Path, url: str, git_fetch: bool) -> str:
    """Commit at the tip of the repository's default branch."""
    branch = None
    if git_fetch:
        proc = _git("ls-remote", "--symref", "--", url, "HEAD")
        m = re.search(r"^ref:\s*refs/heads/(\S+)\s+HEAD", proc.stdout, re.M) if proc.returncode == 0 else None
        branch = m.group(1) if m else None
    if branch is None:
        proc = _git("-C", str(bare), "symbolic-ref", "--short", "HEAD")
        branch = proc.stdout.strip() if proc.returncode == 0 else None
    for ref in ([f"refs/heads/{branch}"] if branch else []) + ["HEAD"]:
        proc = _git("-C", str(bare), "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}")
        if proc.returncode == 0 and proc.stdout.strip():
            return proc.stdout.strip()
    raise UpstreamError(f"cannot determine the default branch head in {bare}")


def _show(bare: Path, commit: str, path: str) -> str | None:
    proc = _git("-C", str(bare), "show", f"{commit}:{path}")
    return proc.stdout if proc.returncode == 0 else None


def _quote_lines(content: str | None, quote: str | None) -> tuple[int, int] | None:
    """Line range of an exact quote in content (1-based), else None."""
    if not content or not quote:
        return None
    idx = content.find(quote.strip())
    if idx < 0:
        return None
    first = content[:idx].count("\n") + 1
    return first, first + quote.strip().count("\n")


# --- operations -----------------------------------------------------------------


def reverify(root: Path, finding_id: str, git_fetch: bool = True) -> str:
    """Search every location's quote on the default branch head; record the result (FR-032)."""
    root = Path(root)
    data = _load(root)
    findings = data["findings"]
    finding = _find(findings, finding_id)
    if finding.get("status") in TERMINAL or finding.get("status") == "approved":
        # approved: an interrupted filing; re-verifying would undo the author's approval
        return finding["status"]
    source = _source(root, finding)
    bare = _bare(root, source, git_fetch)
    if source.id == guidecfg.SELF_ID:
        head = fetch.self_head(bare, source.ref)
        if head is None:
            raise UpstreamError("cannot determine the head of the host repository")
    else:
        head = _default_head(bare, fetch.clone_url(source.repo, root), git_fetch)

    problems = []
    locations = finding.get("locations") or []
    if not locations:
        problems.append("no locations recorded")
    for loc in locations:
        path, _ = _split_ref(loc.get("ref", ""))
        quote = loc.get("quote")
        content = _show(bare, head, path)
        if content is None:
            problems.append(f"{path} no longer exists")
        elif not quote:
            problems.append(f"{loc.get('ref')} has no recorded quote, re-verify it by hand")
        elif quote.strip() not in content and _normalize(quote) not in _normalize(content):
            problems.append(f"the quoted text is gone from {path}")

    status = "needs-review" if problems else "reverified"
    finding["status"] = status
    finding["reverified_commit"] = head
    note = finding.get("note") or ""
    if problems:
        finding["note"] = f"{NOTE_PREFIX} at {head[:7]}: " + "; ".join(problems)
    elif note.startswith(NOTE_PREFIX):
        finding.pop("note")
    _save(root, data)
    return status


def _locations_text(finding: dict, source: guidecfg.Source, commit: str, bare: Path | None,
                    quotes: bool = True) -> str:
    slug = source.github_slug
    items = []
    for loc in finding.get("locations") or []:
        path, lines = _split_ref(loc.get("ref", ""))
        quote = loc.get("quote")
        if bare is not None and quote:
            lines = _quote_lines(_show(bare, commit, path), quote) or lines
        span = "" if lines is None else (f"{lines[0]}" if lines[0] == lines[1] else f"{lines[0]}-{lines[1]}")
        label = f"{path}:{span}" if span else path
        if slug:
            anchor = "" if lines is None else (f"#L{lines[0]}" if lines[0] == lines[1]
                                                else f"#L{lines[0]}-L{lines[1]}")
            item = f"- [`{label}`](https://github.com/{slug}/blob/{commit}/{path}{anchor})"
        else:
            item = f"- `{label}` at commit `{commit[:7]}`"
        if quote and quotes:
            item += "\n\n" + "\n".join(f"  > {line}" for line in quote.strip().splitlines())
        items.append(item)
    return "\n".join(items) or "- (no locations recorded)"


def _template(name: str = "upstream-issue.md") -> Path:
    """A template vendored next to the toolkit (tools/guide/templates/) or in the plugin."""
    here = Path(__file__).resolve().parent
    for candidate in (here / "templates" / name, here.parent / "templates" / name):
        if candidate.is_file():
            return candidate
    raise UpstreamError(f"{name} template not found next to the toolkit; refresh the toolkit "
                        "(scaffold-project.sh --toolkit-only)")


def draft(root: Path, finding_id: str, run_id: str | None = None) -> Path:
    """Render the issue draft for one re-verified finding into .guide/runs/<run-id>/drafts/."""
    root = Path(root)
    data = _load(root)
    findings = data["findings"]
    finding = _find(findings, finding_id)
    if finding.get("status") not in DRAFTABLE:
        raise UpstreamError(f"{finding_id} has status {finding.get('status')!r}; "
                            "re-verify it on the default branch before drafting (FR-032)")
    home = upstreamplan.cluster_of(data, finding_id)
    if home is not None:
        raise UpstreamError(f"{finding_id} belongs to cluster {home.get('id')}; draft the cluster with "
                            f"`draft --cluster {home.get('id')}` (FR-014)")
    _check_run_id(run_id)
    source = _source(root, finding)
    commit = finding.get("reverified_commit") or source.commit
    bare = _source_bare(root, source)

    proposal = (finding.get("proposal") or "").strip() or PROPOSAL_PLACEHOLDER
    if finding.get("kind") == "naming-ux":
        proposal = NAMING_UX_NOTE + "\n\n" + proposal
    values = {
        "SUMMARY": str(finding.get("summary", "")).strip(),
        "LOCATIONS": _locations_text(finding, source, commit, bare),
        "EVIDENCE": str(finding.get("evidence", "")).strip(),
        "PROPOSAL": proposal,
        "REVERIFIED_COMMIT": commit,
    }
    body = _template().read_text()
    for key, value in values.items():
        body = body.replace("{{" + key + "}}", value)

    run_id = run_id or runs.next_run_id(root, "upstream")
    out = root / ".guide" / "runs" / run_id / "drafts" / f"{finding_id}.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(f"# {values['SUMMARY']}\n\n{body}")
    finding["status"] = "drafted"
    _save(root, data)
    return out


@functools.lru_cache(maxsize=256)
def _gh_private(slug: str) -> bool | None:
    """Visibility of a GitHub repository through `gh api` (None when unknown)."""
    proc = fetch.run_gh("api", f"repos/{slug}", "--jq", ".private")
    if proc is None or proc.returncode != 0:
        return None
    value = proc.stdout.strip()
    return True if value == "true" else False if value == "false" else None


def _own_remotes(guide: guidecfg.Guide) -> list[str]:
    """Remotes of the guide's own repository: the guide root as a repository top level, or
    for an embedded guide the host repository that contains it."""
    root = Path(guide.root).resolve()
    top = _git("-C", str(root), "rev-parse", "--show-toplevel")
    if top.returncode != 0 or not top.stdout.strip():
        return []
    if guide.embedded is None and Path(top.stdout.strip()).resolve() != root:
        return []
    proc = _git("-C", top.stdout.strip(), "remote", "-v")
    return sorted({line.split()[1] for line in proc.stdout.splitlines() if len(line.split()) >= 2})


def _internal_markers(guide: guidecfg.Guide) -> set[str]:
    markers = {"internal"}
    try:
        adapter = guidecfg.load_adapter(guide.root, required=False)
    except guidecfg.ConfigError:
        adapter = None
    if adapter is not None and adapter.internal_root:
        markers.add(Path(adapter.internal_root).name)
    return markers


def sanitize(text: str, guide: guidecfg.Guide,
             private_check: Callable[[str], bool | None] | None = None,
             own_remotes: list[str] | None = None, allow_own_repo: bool = False) -> list[Problem]:
    """Problems that keep a draft from going to a public repository (FR-035).

    allow_own_repo drops the `own-repo` problem (brainstorm documents, specs/009 FR-024).

    The `<!-- UF-n -->` markers of cluster drafts and brainstorm documents hold only the
    guide's own finding ids and are not checked (they would match ticket-key patterns)."""
    text = MARKER_RE.sub("", text)
    check = private_check or _gh_private
    problems: list[Problem] = []
    for term in guide.confidential_terms:
        for m in re.finditer(re.escape(term), text, re.IGNORECASE):
            problems.append(Problem("term", m.group(0), f"confidential term {m.group(0)!r}"))
    for pattern in guide.confidential_patterns:
        for m in re.finditer(pattern, text):
            problems.append(Problem("pattern", m.group(0), f"text {m.group(0)!r} matches confidential pattern {pattern!r}"))
    for marker in sorted(_internal_markers(guide)):
        m_esc = re.escape(marker)
        for regex in (rf"xref:{m_esc}:\S*", rf"https?://\S*/{m_esc}/\S*", rf"\]\((?:\.{{1,2}}/)*{m_esc}/[^)]*\)"):
            for m in re.finditer(regex, text):
                problems.append(Problem("internal-link", m.group(0), f"link into the internal part: {m.group(0)}"))

    if classify.redact(text) != text:
        # Report per line; a multi-line secret (a PEM block) that no single line reveals
        # is still reported once, so the draft never passes.
        flagged = False
        for line in text.splitlines():
            redacted_line = classify.redact(line)
            if redacted_line != line:
                flagged = True
                problems.append(Problem("secret", line.strip()[:80],
                                        f"looks like a credential or token: {redacted_line.strip()[:80]}"))
        if not flagged:
            problems.append(Problem("secret", "", "contains a multi-line credential (for example a private key)"))

    own = own_remotes if own_remotes is not None else _own_remotes(guide)
    own_urls = {guidecfg.web_url(r).lower() for r in own}
    own_slugs = {u.split("github.com/", 1)[1] for u in own_urls if "github.com/" in u}
    for url in sorted(own_urls):
        if url and url.lower() in text.lower():
            problems.append(Problem("own-repo", url, f"link to the guide project's own repository {url}"))

    seen: set[str] = set()
    for m in GITHUB_URL_RE.finditer(text):
        owner, name = m.group(1), re.sub(r"\.git$", "", m.group(2))
        slug = f"{owner}/{name}"
        if owner.lower() in GITHUB_NON_REPO or slug.lower() in seen:
            continue
        seen.add(slug.lower())
        if slug.lower() in own_slugs:
            if not any(p.kind == "own-repo" for p in problems):
                problems.append(Problem("own-repo", slug, f"link to the guide project's own repository {slug}"))
            continue
        private = check(slug)
        if private is True:
            problems.append(Problem("private-repo", slug, f"link to the private repository {slug}"))
        elif private is None:
            problems.append(Problem("private-repo", slug,
                                    f"could not determine whether {slug} is public; check the link", "warning"))
    if allow_own_repo:
        problems = [p for p in problems if p.kind != "own-repo"]
    return problems


def _overlap(a: dict, b: dict) -> bool:
    if a.get("source") != b.get("source"):
        return False
    for la in a.get("locations") or []:
        for lb in b.get("locations") or []:
            qa, qb = _normalize(la.get("quote") or ""), _normalize(lb.get("quote") or "")
            if qa and qa == qb:
                return True
            pa, ra = _split_ref(la.get("ref", ""))
            pb, rb = _split_ref(lb.get("ref", ""))
            if pa != pb:
                continue
            if ra is None or rb is None or (ra[0] <= rb[1] and rb[0] <= ra[1]):
                return True
    return False


def _finding_number(f: dict) -> int:
    m = re.match(r"^UF-(\d+)$", str(f.get("id", "")))
    return int(m.group(1)) if m else 10**9


def dedupe(root: Path) -> list[Merge]:
    """Merge findings about the same upstream problem into the earliest one (spec edge case)."""
    root = Path(root)
    data = _load(root)
    findings = data["findings"]
    excluded = set(data.get("excluded") or [])
    kept: list[dict] = []
    merges: list[Merge] = []
    for f in sorted(findings, key=_finding_number):
        if f.get("status") not in ACTIVE or f.get("id") in excluded:
            continue
        target = next((k for k in kept if _overlap(k, f)), None)
        if target is None or f.get("status") not in MERGEABLE:
            kept.append(f)
            continue
        f["status"] = "merged"
        f["merged_into"] = target["id"]
        merges.append(Merge(kept=target["id"], merged=f["id"]))
    if merges:
        _save(root, data)
    return merges


def _keywords(summary: str, limit: int = 6) -> str:
    words: list[str] = []
    for w in re.findall(r"[A-Za-z0-9_.-]+", summary.lower()):
        w = w.strip(".-")
        if len(w) < 3 or w in STOPWORDS or w in words:
            continue
        words.append(w)
    return " ".join(words[:limit])


def _gh_search(slug: str, query: str) -> list[dict] | None:
    """Matching issues, or None when the search could not run (gh missing, timeout, rate
    limit, unreadable output): a failed search must not read as "no existing report"."""
    if shutil.which("gh") is None:
        print("note: gh is not installed; cannot search for existing issues", file=sys.stderr)
        return None
    proc = fetch.run_gh("search", "issues", "--repo", slug, query, "--json", "url,title", "--limit", "5")
    if proc is None or proc.returncode != 0:
        reason = "timed out" if proc is None else proc.stderr.strip()
        print(f"note: issue search in {slug} failed: {reason}", file=sys.stderr)
        return None
    try:
        return json.loads(proc.stdout or "[]")
    except json.JSONDecodeError:
        print(f"note: issue search in {slug} returned unreadable output", file=sys.stderr)
        return None


def _urls(results: list[dict] | None) -> list[str] | None:
    if results is None:
        return None
    return [r["url"] for r in results if isinstance(r, dict) and r.get("url")]


def existing(finding: dict, search: Callable[[str, str], list[dict] | None] | None = None,
             root: Path = Path(".")) -> list[str] | None:
    """URLs of upstream issues that may already report this finding (FR-036); None when
    the search failed."""
    source = guidecfg.load_baseline(root).source(finding.get("source"))
    slug = source.github_slug if source else None
    if not slug:
        print(f"note: {finding.get('id')}: source {finding.get('source')!r} is not on GitHub; "
              "no existing-issue search", file=sys.stderr)
        return []
    return _urls((search or _gh_search)(slug, _keywords(str(finding.get("summary", "")))))


def record(root: Path, finding_id: str, status: str, filed: str | None = None,
           note: str | None = None) -> dict:
    """Move a finding to a new status, enforcing the transitions of data-model.md.

    Nothing reaches `filed` without `approved` (FR-033); `filed` needs the URL.
    `handed-off` is recorded only by `brainstorm record`, after the document passed
    the sanitize check (FR-024); a cluster member is approved, filed, or rejected only
    through `cluster record`, so the cluster and its findings never disagree.
    """
    data = _load(root)
    findings = data["findings"]
    f = _find(findings, finding_id)
    current = f.get("status", "collected")
    if status == "handed-off":
        raise UpstreamError(f"{finding_id}: handed-off is recorded by `brainstorm record`, which "
                            "sanitizes the document first (FR-024)")
    if status not in TRANSITIONS.get(current, set()):
        raise UpstreamError(f"{finding_id}: cannot move from {current!r} to {status!r}")
    home = upstreamplan.cluster_of(data, finding_id)
    if home is not None and status in CLUSTER_ONLY:
        raise UpstreamError(f"{finding_id} belongs to cluster {home.get('id')}; record it with "
                            f"`cluster record {home.get('id')} --status {status}` (FR-017)")
    if status == "filed" and not filed:
        raise UpstreamError(f"{finding_id}: status filed needs the issue or pull request URL (--filed)")
    if status in ("dropped", "rejected") and not note:
        raise UpstreamError(f"{finding_id}: status {status} needs a --note with the reason")
    f["status"] = status
    if filed:
        f["filed"] = filed
    if note:
        f["note"] = note
    problems = guidecfg.check_finding(f)
    if problems:
        raise UpstreamError(f"{finding_id}: " + "; ".join(problems))
    _save(root, data)
    return f


# --- clusters (specs/009-upstream-finding-clusters) -------------------------------

MAX_BODY = 60000  # GitHub's issue body limit is 65,536 characters; leave room for edits
MARKER_RE = re.compile(r"<!--\s*(UF-\d+)\s*-->")
NAMING_UX_NOTE = ("This is a naming or user-experience proposal, filed as an issue for discussion "
                  "rather than as a change, because renaming affects existing users.")
PROPOSAL_PLACEHOLDER = "_Suggested improvement: to be written by the author before this report is approved._"


class DraftTooLong(UpstreamError):
    """A cluster draft stays above MAX_BODY characters even with quotes cut to links."""


def _cluster(data: dict, cluster_id: str) -> dict:
    """The cluster with this id; the id must look like UC-<n>, since it names draft files."""
    if not guidecfg.CLUSTER_ID_RE.match(str(cluster_id)):
        raise UpstreamError(f"invalid cluster id {cluster_id!r} (must look like UC-<n>)")
    try:
        return upstreamplan.find_cluster(data, cluster_id)
    except upstreamplan.PlanError as err:
        raise UpstreamError(str(err)) from err


def _members(data: dict, cluster: dict) -> list[dict]:
    return [_find(data["findings"], fid) for fid in cluster.get("findings") or []]


def _commits(members: list[dict], source: guidecfg.Source) -> list[str]:
    commits: list[str] = []
    for f in members:
        c = f.get("reverified_commit") or source.commit
        if c and c not in commits:
            commits.append(c)
    return commits


def _source_bare(root: Path, source: guidecfg.Source) -> Path | None:
    bare = _bare(root, source, git_fetch=False) if source.id == guidecfg.SELF_ID else \
        Path(root) / ".guide" / "cache" / f"{source.id}.git"
    return bare if bare.is_dir() else None


def _indent(text: str, prefix: str = "  ") -> str:
    return "\n".join(prefix + line if line.strip() else "" for line in text.splitlines())


def _cluster_body(cluster: dict, members: list[dict], source: guidecfg.Source, bare: Path | None,
                  related: tuple[str, ...], quotes: bool) -> str:
    commits = _commits(members, source)
    if len(members) == 1:
        f = members[0]
        commit = commits[0]
        proposal = (f.get("proposal") or "").strip() or PROPOSAL_PLACEHOLDER
        if f.get("kind") == "naming-ux":
            proposal = NAMING_UX_NOTE + "\n\n" + proposal
        summary = str(f.get("summary", "")).strip()
        if related:
            summary += "\n\n" + "\n".join(f"Related existing report: {u}" for u in related)
        values = {
            "SUMMARY": summary,
            "LOCATIONS": _locations_text(f, source, commit, bare, quotes=quotes),
            "EVIDENCE": str(f.get("evidence", "")).strip(),
            "PROPOSAL": proposal,
            "REVERIFIED_COMMIT": commit,
        }
        body = _template("upstream-issue.md").read_text()
        for key, value in values.items():
            body = body.replace("{{" + key + "}}", value)
        return body.rstrip("\n") + f"\n\n<!-- {f['id']} -->\n"

    items, proposals = [], []
    for f in members:
        commit = f.get("reverified_commit") or source.commit
        item = f"- [ ] {str(f.get('summary', '')).strip()} <!-- {f['id']} -->\n\n"
        item += _indent(_locations_text(f, source, commit, bare, quotes=quotes))
        evidence = str(f.get("evidence", "")).strip()
        if evidence:
            item += "\n\n" + _indent(f"Evidence: {evidence}")
        items.append(item)
        proposal = (f.get("proposal") or "").strip()
        if f.get("kind") == "naming-ux":
            proposals.append(f"**{str(f.get('summary', '')).strip()}**: {NAMING_UX_NOTE} "
                             f"{proposal or PROPOSAL_PLACEHOLDER}")
        elif proposal:
            proposals.append(f"**{str(f.get('summary', '')).strip()}**: {proposal}")
    summary = str(cluster.get("rationale", "")).strip()
    if related:
        summary += "\n\n" + "\n".join(f"Related existing report: {u}" for u in related)
    values = {
        "SUMMARY": summary,
        "ITEMS": "\n\n".join(items),
        "PROPOSAL": "\n\n".join(proposals) or PROPOSAL_PLACEHOLDER,
        "REVERIFIED_COMMIT": "`, `".join(commits),
    }
    body = _template("upstream-cluster-issue.md").read_text()
    for key, value in values.items():
        body = body.replace("{{" + key + "}}", value)
    return body


def draft_cluster(root: Path, cluster_id: str, run_id: str | None = None,
                  related: tuple[str, ...] | list[str] = ()) -> Path:
    """Render one issue draft for an accepted cluster (FR-014) into .guide/runs/<run-id>/drafts/."""
    root = Path(root)
    data = _load(root)
    cluster = _cluster(data, cluster_id)
    if cluster.get("status") not in guidecfg.OPEN_CLUSTER_STATUSES:
        raise UpstreamError(f"{cluster_id} is {cluster.get('status')}; only planned or drafted clusters "
                            "are drafted")
    if not cluster.get("accepted"):
        raise UpstreamError(f"{cluster_id} is not accepted; show the plan and run "
                            f"`plan accept --source {cluster.get('source')}` first (FR-009a)")
    members = _members(data, cluster)
    for f in members:
        if f.get("status") not in DRAFTABLE:
            raise UpstreamError(f"{cluster_id}: {f['id']} has status {f.get('status')!r}; only re-verified "
                                "or drafted findings are drafted")
    _check_run_id(run_id)
    _refuse_other_path(data, cluster.get("source"), run_id, "issues", cluster_id)
    if run_id:
        done = [c.get("id") for c in _run_clusters(data, cluster.get("source"), run_id, ISSUE_PATH)
                if c is not cluster]
        if len(done) >= guidecfg.CLUSTER_CAP:
            raise UpstreamError(f"{cluster_id}: source {cluster.get('source')!r} already has "
                                f"{len(done)} issue drafts in run {run_id} ({', '.join(done)}); at most "
                                f"{guidecfg.CLUSTER_CAP} per source and run (SC-001), draft it in a later run")
    source = _source(root, members[0])
    bare = _source_bare(root, source)
    related = tuple(related or ())
    body = _cluster_body(cluster, members, source, bare, related, quotes=True)
    if len(body) > MAX_BODY:
        body = _cluster_body(cluster, members, source, bare, related, quotes=False)
    if len(body) > MAX_BODY:
        raise DraftTooLong(f"{cluster_id}: the draft has {len(body)} characters even with quotes cut to "
                           f"links (limit {MAX_BODY}); split the cluster with `plan set` and draft again")

    run_id = run_id or runs.next_run_id(root, "upstream")
    out = root / ".guide" / "runs" / run_id / "drafts" / f"{cluster_id}.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(f"# {str(cluster.get('title', '')).strip()}\n\n{body}")
    cluster["status"] = "drafted"
    cluster["run"] = run_id
    for f in members:
        f["status"] = "drafted"
    _save(root, data)
    return out


def cluster_sync(root: Path, cluster_id: str, draft_path: Path) -> list[str]:
    """Return findings whose `<!-- UF-n -->` marker the author removed from a draft to the
    plan (FR-017a). Returns their ids."""
    root = Path(root)
    data = _load(root)
    cluster = _cluster(data, cluster_id)
    if cluster.get("status") not in guidecfg.OPEN_CLUSTER_STATUSES:
        raise UpstreamError(f"{cluster_id} is {cluster.get('status')}; only an open cluster can be synced")
    present = set(MARKER_RE.findall(Path(draft_path).read_text()))
    members = list(cluster.get("findings") or [])
    gone = [fid for fid in members if fid not in present]
    if not gone:
        return []
    approved = [f["id"] for f in _members(data, cluster) if f.get("status") == "approved"]
    if approved:
        raise UpstreamError(f"{cluster_id} was approved ({', '.join(approved)}); an approved draft is "
                            "filed or rejected as approved, not edited (`cluster record`)")
    if len(gone) == len(members):
        raise UpstreamError(f"{cluster_id}: the edit removed every finding ({', '.join(gone)}); that is a "
                            f"rejection, not an edit: run `cluster record {cluster_id} --status rejected "
                            "--note <reason>` instead of filing this draft")
    cluster["findings"] = [fid for fid in members if fid in present]
    for fid in gone:
        f = _find(data["findings"], fid)
        if f.get("status") == "drafted":
            f["status"] = "reverified"
    _save(root, data)
    return gone


def cluster_record(root: Path, cluster_id: str, status: str, filed: str | None = None,
                   note: str | None = None) -> dict:
    """Move a cluster and every member through the finding transitions in one save (FR-017)."""
    root = Path(root)
    data = _load(root)
    cluster = _cluster(data, cluster_id)
    if status not in ("approved", "filed", "rejected"):
        raise UpstreamError(f"{cluster_id}: cluster status must be approved, filed, or rejected")
    if cluster.get("status") != "drafted":
        raise UpstreamError(f"{cluster_id} is {cluster.get('status')}; draft it first "
                            "(`draft --cluster`)")
    if status == "filed" and not filed:
        raise UpstreamError(f"{cluster_id}: status filed needs the issue or pull request URL (--filed)")
    if status == "rejected" and not note:
        raise UpstreamError(f"{cluster_id}: status rejected needs a --note with the reason")
    members = _members(data, cluster)
    for f in members:
        current = f.get("status")
        if status == "approved" and current == "approved":
            continue
        if status not in TRANSITIONS.get(current, set()):
            raise UpstreamError(f"{cluster_id}: {f['id']} cannot move from {current!r} to {status!r}"
                                + (" (approve the cluster first)" if status == "filed" else ""))
    for f in members:
        f["status"] = status
        if filed:
            f["filed"] = filed
        if note:
            f["note"] = note
        problems = guidecfg.check_finding(f)
        if problems:
            raise UpstreamError(f"{f['id']}: " + "; ".join(problems))
    if status in ("filed", "rejected"):
        cluster["status"] = status
        cluster.pop("accepted", None)
    if filed:
        cluster["filed"] = filed
    if note:
        cluster["note"] = note
    _save(root, data)
    return cluster


def existing_cluster(root: Path, cluster_id: str,
                     search: Callable[[str, str], list[dict] | None] | None = None) -> list[str] | None:
    """URLs of upstream issues that may already cover a cluster (FR-019); None when the
    search failed."""
    root = Path(root)
    data = _load(root)
    cluster = _cluster(data, cluster_id)
    source = guidecfg.load_baseline(root).source(cluster.get("source"))
    slug = source.github_slug if source else None
    if not slug:
        print(f"note: {cluster_id}: source {cluster.get('source')!r} is not on GitHub; "
              "no existing-issue search", file=sys.stderr)
        return []
    query = _cluster_query(str(cluster.get("title", "")),
                           [str(f.get("summary", "")) for f in _members(data, cluster)])
    return _urls((search or _gh_search)(slug, query))


def _cluster_query(title: str, summaries: list[str], limit: int = 6, title_share: int = 3) -> str:
    """Search keywords for a cluster: at most `title_share` from the title, the rest taken
    in turn from the member summaries, so a long title never crowds out the members."""
    words = _keywords(title, title_share).split()
    pools = [_keywords(s, limit).split() for s in summaries]
    while len(words) < limit and any(pools):
        for pool in pools:
            while pool and pool[0] in words:
                pool.pop(0)
            if pool and len(words) < limit:
                words.append(pool.pop(0))
    return " ".join(words)


# --- brainstorm documents (specs/009 FR-020 to FR-026) ------------------------------

DOC_RE = re.compile(r"^(\d{2,})-.*\.md$")


class SanitizeFailed(UpstreamError):
    """A document failed the confidentiality check; nothing was recorded."""

    def __init__(self, path: Path, problems: list[Problem]):
        self.path = path
        self.problems = problems
        super().__init__(f"{path}: {sum(p.severity == 'error' for p in problems)} sanitize error(s)")


def _slug(title: str) -> str:
    words = re.findall(r"[a-z0-9]+", title.lower())[:5]
    return "-".join(words) or "findings"


def _next_number(target: Path) -> int:
    numbers = [int(m.group(1)) for p in target.glob("[0-9][0-9]*-*.md") if (m := DOC_RE.match(p.name))]
    return max(numbers, default=0) + 1


def _resolve(root: Path, path: Path | str) -> Path:
    path = Path(path)
    return path if path.is_absolute() else Path(root) / path


def _brainstorm_clusters(data: dict, cluster_ids: list[str]) -> list[dict]:
    if not cluster_ids:
        raise UpstreamError("name at least one cluster")
    clusters = [_cluster(data, cid) for cid in cluster_ids]
    for c in clusters:
        if c.get("status") not in guidecfg.OPEN_CLUSTER_STATUSES:
            raise UpstreamError(f"{c.get('id')} is {c.get('status')}; only planned or drafted clusters "
                                "go to a brainstorm document")
        if not c.get("accepted"):
            raise UpstreamError(f"{c.get('id')} is not accepted; show the plan and run "
                                f"`plan accept --source {c.get('source')}` first (FR-009a)")
    sources = {c.get("source") for c in clusters}
    if len(sources) > 1:
        raise UpstreamError(f"one brainstorm document holds clusters of one source, got {sorted(sources)}")
    return clusters


# Cluster statuses that show which path a source took in a run (FR-011).
ISSUE_PATH = ("drafted", "filed", "rejected")
BRAINSTORM_PATH = ("handed-off",)


def _run_clusters(data: dict, source_id: str, run_id: str | None, statuses: tuple[str, ...]) -> list[dict]:
    """Clusters of a source that went down one path (by status) in this run."""
    if not run_id:
        return []
    return [c for c in upstreamplan._clusters(data) if c.get("source") == source_id
            and c.get("run") == run_id and c.get("status") in statuses]


def _refuse_other_path(data: dict, source_id: str, run_id: str | None, path: str, who: str) -> None:
    """FR-011: a source takes one path per run. Refuse `path` ("issues" or "brainstorm")
    when the source already went the other way in this run."""
    other, statuses = (("brainstorm documents", BRAINSTORM_PATH) if path == "issues"
                       else ("issues", ISSUE_PATH))
    taken = [c.get("id") for c in _run_clusters(data, source_id, run_id, statuses)]
    if taken:
        raise UpstreamError(f"{who}: source {source_id!r} already went to {other} in run {run_id} "
                            f"({', '.join(taken)}); a source takes one path per run, issues or "
                            "brainstorm (FR-011)")


def brainstorm_render(root: Path, target_dir: Path | str, title: str, cluster_ids: list[str],
                      run_id: str | None = None) -> Path:
    """Write a brainstorm skeleton NN-<slug>.md with every finding's evidence (FR-021, FR-023)."""
    root = Path(root)
    _check_run_id(run_id)
    data = _load(root)
    clusters = _brainstorm_clusters(data, cluster_ids)
    source_id = clusters[0].get("source")
    _refuse_other_path(data, source_id, run_id, "brainstorm", "brainstorm render")
    if not str(title).strip():
        raise UpstreamError("the brainstorm document needs a --title")
    source = guidecfg.load_baseline(root).source(source_id)
    if source is None:
        raise UpstreamError(f"unknown source {source_id!r}")
    bare = _source_bare(root, source)

    sections, commits = [], []
    for c in clusters:
        members = _members(data, c)
        for commit in _commits(members, source):
            if commit not in commits:
                commits.append(commit)
        parts = [f"### {str(c.get('title', '')).strip()}", str(c.get("rationale", "")).strip()]
        for f in members:
            commit = f.get("reverified_commit") or source.commit
            proposal = (f.get("proposal") or "").strip() or "_To be decided._"
            if f.get("kind") == "naming-ux":
                proposal = "A naming or user-experience proposal for discussion: " + proposal
            parts.append("\n\n".join([
                f"#### {str(f.get('summary', '')).strip()} <!-- {f['id']} -->",
                f"Kind: {f.get('kind')}, re-verified at `{commit[:12]}`.",
                "Where:\n\n" + _locations_text(f, source, commit, bare),
                f"Evidence: {str(f.get('evidence', '')).strip()}",
                f"Proposed change: {proposal}",
            ]))
        sections.append("\n\n".join(p for p in parts if p))
    values = {
        "TITLE": str(title).strip(),
        "DATE": _dt.date.today().isoformat(),
        "PROPOSALS": "\n\n".join(sections),
        "REVERIFIED_COMMITS": ", ".join(f"`{c}`" for c in commits) or "the pinned commit",
    }
    text = _template("upstream-brainstorm.md").read_text()
    for key, value in values.items():
        text = text.replace("{{" + key + "}}", value)

    target = _resolve(root, target_dir)
    target.mkdir(parents=True, exist_ok=True)
    out = target / f"{_next_number(target):02d}-{_slug(str(title))}.md"
    if out.exists():
        raise UpstreamError(f"{out} already exists; brainstorm documents are never overwritten")
    out.write_text(text)
    return out


def _own_repo_top(root: Path) -> Path | None:
    """The guide's own repository: the host of an embedded guide, or the repository whose
    top level is the guide root."""
    top = guidecfg.host_toplevel(root)
    if top is None:
        return None
    try:
        embedded = guidecfg.load_guide(root).embedded is not None
    except guidecfg.ConfigError:
        embedded = False
    return top.resolve() if embedded or top.resolve() == Path(root).resolve() else None


def lives_with_guide(root: Path, document: Path | str) -> bool:
    """Whether a brainstorm document is inside the guide project or the guide's own
    repository: only there may it link to the guide's own repository (FR-024); in any
    other checkout such a link is a sanitize error, so a private guide repository is never
    exposed there."""
    doc = _resolve(root, document).resolve()
    own = _own_repo_top(root)
    return Path(root).resolve() in doc.parents or (own is not None and own in doc.parents)


def document_ref(root: Path, document: Path) -> str:
    """How a brainstorm document is recorded: relative to the guide root inside the guide
    project or its own repository, else `<checkout name>/<path in the checkout>`; never absolute."""
    root = Path(root).resolve()
    doc = Path(document).resolve()
    if doc == root or root in doc.parents:
        return doc.relative_to(root).as_posix()
    own = _own_repo_top(root)
    if own is not None and own in doc.parents:
        return Path(os.path.relpath(doc, root)).as_posix()
    top = guidecfg.host_toplevel(doc.parent)
    if top is not None and top.resolve() in doc.parents:
        top = top.resolve()
        return f"{top.name}/{doc.relative_to(top).as_posix()}"
    return f"{doc.parent.parent.name}/{doc.parent.name}/{doc.name}"


def brainstorm_record(root: Path, document: Path | str, cluster_ids: list[str],
                      private_check: Callable[[str], bool | None] | None = None,
                      own_remotes: list[str] | None = None, run_id: str | None = None) -> list[Problem]:
    """Sanitize a brainstorm document and record its clusters and findings as handed-off
    (FR-024, FR-025). Returns the warnings; raises SanitizeFailed on errors."""
    root = Path(root)
    _check_run_id(run_id)
    doc = _resolve(root, document)
    if not doc.is_file():
        raise UpstreamError(f"{doc} not found")
    guide = guidecfg.load_guide(root)
    text = doc.read_text()
    problems = sanitize(text, guide, private_check, own_remotes, allow_own_repo=lives_with_guide(root, doc))
    if any(p.severity == "error" for p in problems):
        raise SanitizeFailed(doc, problems)
    data = _load(root)
    clusters = _brainstorm_clusters(data, cluster_ids)
    present = set(MARKER_RE.findall(text))
    missing = [fid for c in clusters for fid in (c.get("findings") or []) if fid not in present]
    if missing:
        raise UpstreamError(f"{doc} does not contain {', '.join(missing)} (no `<!-- UF-n -->` marker); "
                            "only findings written into the document are handed off (FR-025): render it "
                            "for exactly these clusters, or keep each finding's heading and marker")
    _refuse_other_path(data, clusters[0].get("source"), run_id, "brainstorm", "brainstorm record")
    ref = document_ref(root, doc)
    for c in clusters:
        for f in _members(data, c):
            if "handed-off" not in TRANSITIONS.get(f.get("status"), set()):
                raise UpstreamError(f"{c.get('id')}: {f['id']} cannot move from {f.get('status')!r} to "
                                    "'handed-off'")
    for c in clusters:
        for f in _members(data, c):
            f["status"] = "handed-off"
            f["document"] = ref
        c["status"] = "handed-off"
        c["document"] = ref
        c.pop("accepted", None)
        if run_id:
            c["run"] = run_id
    _save(root, data)
    return problems


# --- CLI ------------------------------------------------------------------------


def _print_problems(path: Path, problems: list[Problem], stream=sys.stdout) -> bool:
    for p in problems:
        print(f"{path}: {p}", file=stream)
    return any(p.severity == "error" for p in problems)


def _plan_main(args) -> int:
    root = args.root
    if args.plan_cmd == "export":
        print(yaml.safe_dump(upstreamplan.export(_load(root), args.source), sort_keys=False,
                             allow_unicode=True), end="")
        return 0
    data = _load(root)
    problems = guidecfg.check_plan(data)  # never edit (and silently repair) a malformed plan
    if problems:
        raise UpstreamError("findings/upstream.yaml: " + "; ".join(problems))
    if args.plan_cmd == "set":
        try:
            new = yaml.safe_load(Path(args.file).read_text())
        except (OSError, yaml.YAMLError) as err:
            raise UpstreamError(f"cannot read {args.file}: {err}") from err
        data = upstreamplan.set_plan(data, new)
        _save(root, data)
        listed = [s.get("source") for s in new["sources"]]
        out = {"sources": [s for src in listed for s in upstreamplan.export(data, src)["sources"]]}
        print(yaml.safe_dump(out, sort_keys=False, allow_unicode=True), end="")
        return 0
    if args.plan_cmd == "exclude":
        removed = upstreamplan.exclude(data, args.ids)
        _save(root, data)
        print(f"excluded {', '.join(args.ids)}" + (f"; removed empty {', '.join(removed)}" if removed else ""))
        return 0
    if args.plan_cmd == "include":
        upstreamplan.include(data, args.ids)
        _save(root, data)
        print(f"included {', '.join(args.ids)}; the next plan review places them")
        return 0
    if args.plan_cmd == "accept":
        ids = upstreamplan.accept(data, args.source)
        _save(root, data)
        print(f"{args.source}: accepted {', '.join(ids)}")
        return 0
    return 2


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Upstream findings: reverify, dedupe, cluster plan, drafts, sanitize, brainstorm hand-off")
    sub = parser.add_subparsers(dest="cmd", required=True)
    leaves: list[argparse.ArgumentParser] = []
    rv = sub.add_parser("reverify")
    rv.add_argument("--no-fetch", action="store_true", help="use the cached clone as is")
    rv.add_argument("--all", action="store_true",
                    help="every collected, needs-review, reverified, or drafted finding")
    rv.add_argument("ids", nargs="*")
    dr = sub.add_parser("draft", help="draft single findings (ID...) or one cluster (--cluster UC-n)")
    dr.add_argument("--run-id")
    dr.add_argument("--offline", action="store_true", help="do not ask GitHub about repository visibility")
    dr.add_argument("--cluster", help="draft one issue for this accepted cluster")
    dr.add_argument("--related", action="append", default=[],
                    help="URL of an existing report that covers part of the cluster (repeatable)")
    dr.add_argument("ids", nargs="*")
    sa = sub.add_parser("sanitize")
    sa.add_argument("--offline", action="store_true")
    sa.add_argument("files", nargs="+", type=Path)
    sub.add_parser("dedupe")
    ex = sub.add_parser("existing")
    ex.add_argument("--cluster", help="search for reports that cover this cluster")
    ex.add_argument("ids", nargs="*")
    rc = sub.add_parser("record", help="set a finding's status (approved, rejected, filed, dropped, ...)")
    rc.add_argument("id")
    rc.add_argument("--status", required=True, choices=sorted(guidecfg.FINDING_STATUSES))
    rc.add_argument("--filed", help="issue or pull request URL (required for filed)")
    rc.add_argument("--note")
    leaves += [rv, dr, sa, sub.choices["dedupe"], ex, rc]

    pl = sub.add_parser("plan", help="the cluster plan: export, set, accept, exclude, include")
    plsub = pl.add_subparsers(dest="plan_cmd", required=True)
    pe = plsub.add_parser("export", help="print the open plan and unassigned findings as YAML")
    pe.add_argument("--source")
    ps = plsub.add_parser("set", help="replace the open clusters of the sources listed in FILE")
    ps.add_argument("file", type=Path)
    pa = plsub.add_parser("accept", help="accept every open cluster of a source")
    pa.add_argument("--source", required=True)
    px = plsub.add_parser("exclude", help="take findings out of clustering")
    px.add_argument("ids", nargs="+")
    pi = plsub.add_parser("include", help="bring excluded findings back")
    pi.add_argument("ids", nargs="+")
    leaves += [pe, ps, pa, px, pi]

    cl = sub.add_parser("cluster", help="a drafted cluster: sync an edited draft, record the outcome")
    clsub = cl.add_subparsers(dest="cluster_cmd", required=True)
    cs = clsub.add_parser("sync", help="return findings whose marker was removed from the draft")
    cs.add_argument("cluster_id")
    cs.add_argument("file", type=Path)
    cr = clsub.add_parser("record", help="record approved, filed, or rejected for a cluster")
    cr.add_argument("cluster_id")
    cr.add_argument("--status", required=True, choices=["approved", "filed", "rejected"])
    cr.add_argument("--filed", help="issue or pull request URL (required for filed)")
    cr.add_argument("--note", help="reason (required for rejected)")
    leaves += [cs, cr]

    bs = sub.add_parser("brainstorm", help="spec-kit brainstorm documents: render, record")
    bssub = bs.add_subparsers(dest="brainstorm_cmd", required=True)
    br = bssub.add_parser("render", help="write a brainstorm skeleton for accepted clusters")
    br.add_argument("--target", required=True, type=Path, help="the brainstorm directory")
    br.add_argument("--title", required=True)
    br.add_argument("--run-id", help="the run id, to refuse a source that went to issues in this run")
    br.add_argument("--offline", action="store_true", help="do not ask GitHub about repository visibility")
    br.add_argument("cluster_ids", nargs="+")
    bc = bssub.add_parser("record", help="sanitize a document and record its findings as handed-off")
    bc.add_argument("--offline", action="store_true")
    bc.add_argument("--run-id")
    bc.add_argument("document", type=Path)
    bc.add_argument("cluster_ids", nargs="+")
    leaves += [br, bc]

    for p in leaves:
        p.add_argument("--root", type=Path, default=Path("."))
    args = parser.parse_args(argv)
    root = args.root
    offline_check = (lambda slug: None)

    try:
        if args.cmd == "plan":
            return _plan_main(args)
        if args.cmd == "cluster":
            if args.cluster_cmd == "sync":
                for fid in cluster_sync(root, args.cluster_id, args.file):
                    print(f"{fid} returned to the plan")
                return 0
            c = cluster_record(root, args.cluster_id, args.status, args.filed, args.note)
            print(f"{args.cluster_id} {args.status}" + (f" {c['filed']}" if args.filed else "")
                  + f" ({', '.join(c.get('findings') or [])})")
            return 0
        if args.cmd == "brainstorm":
            if args.brainstorm_cmd == "render":
                out = brainstorm_render(root, args.target, args.title, args.cluster_ids, args.run_id)
                print(out)
                # report confidentiality problems of the rendered evidence at once, so the
                # document is rewritten before anything else (it is already on disk)
                problems = sanitize(out.read_text(), guidecfg.load_guide(root),
                                    offline_check if args.offline else None,
                                    allow_own_repo=lives_with_guide(root, out))
                return 1 if _print_problems(out, problems, sys.stderr) else 0
            try:
                warnings = brainstorm_record(root, args.document, args.cluster_ids,
                                             offline_check if args.offline else None, run_id=args.run_id)
            except SanitizeFailed as err:
                _print_problems(err.path, err.problems)
                print(f"error: {err}; rewrite the document without the flagged text and record again",
                      file=sys.stderr)
                return 1
            _print_problems(Path(args.document), warnings)
            print(f"{args.document}: handed off {', '.join(args.cluster_ids)}")
            return 0
        if args.cmd == "reverify":
            ids = args.ids or []
            if args.all:
                ids = [f["id"] for f in guidecfg.load_findings(root)
                       if f.get("status") in ("collected", "reverified", "drafted", "needs-review")]
            if not ids:
                parser.error("give finding ids or --all")
            for fid in ids:
                status = reverify(root, fid, git_fetch=not args.no_fetch)
                f = _find(guidecfg.load_findings(root), fid)
                note = f": {f['note']}" if status == "needs-review" and f.get("note") else ""
                print(f"{fid} {status} {str(f.get('reverified_commit', ''))[:7]}{note}".rstrip())
            return 0
        if args.cmd == "draft":
            if not args.ids and not args.cluster:
                raise UpstreamError("give finding ids or --cluster UC-n")
            if args.ids and args.cluster:
                raise UpstreamError("give finding ids or --cluster UC-n, not both")
            guide = guidecfg.load_guide(root)
            failed = False
            if args.cluster:
                try:
                    paths = [draft_cluster(root, args.cluster, args.run_id, args.related)]
                except DraftTooLong as err:
                    print(f"error: {err}", file=sys.stderr)
                    return 3
            else:
                paths = [draft(root, fid, args.run_id) for fid in args.ids]
            for path in paths:
                problems = sanitize(path.read_text(), guide, offline_check if args.offline else None)
                failed |= _print_problems(path, problems, sys.stderr)
                print(path)
            return 1 if failed else 0
        if args.cmd == "sanitize":
            guide = guidecfg.load_guide(root)
            failed = False
            for file in args.files:
                problems = sanitize(file.read_text(), guide, offline_check if args.offline else None)
                failed |= _print_problems(file, problems)
            return 1 if failed else 0
        if args.cmd == "dedupe":
            merges = dedupe(root)
            for m in merges:
                print(f"{m.merged} merged into {m.kept}")
            if not merges:
                print("no duplicates")
            return 0
        if args.cmd == "record":
            f = record(root, args.id, args.status, args.filed, args.note)
            print(f"{args.id} {f['status']}" + (f" {f['filed']}" if f.get("filed") else ""))
            return 0
        if args.cmd == "existing":
            if args.cluster:
                results = [(args.cluster, existing_cluster(root, args.cluster))]
            elif args.ids:
                findings = guidecfg.load_findings(root)
                results = [(fid, existing(_find(findings, fid), root=root)) for fid in args.ids]
            else:
                raise UpstreamError("give finding ids or --cluster UC-n")
            failed = False
            for key, urls in results:
                failed |= urls is None
                print(f"{key} " + ("search-failed" if urls is None else " ".join(urls) if urls else "none"))
            return 4 if failed else 0
    except (UpstreamError, upstreamplan.PlanError, guidecfg.ConfigError) as err:
        print(f"error: {err}", file=sys.stderr)
        return 2
    except (OSError, UnicodeDecodeError) as err:  # exit 1 is reserved for sanitize problems
        print(f"error: {err}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
