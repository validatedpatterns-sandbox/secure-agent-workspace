#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11"
# dependencies = ["pyyaml"]
# ///
"""The cluster plan of findings/upstream.yaml (specs/009-upstream-finding-clusters).

Pure functions over the whole findings document (the dict of
guidecfg.load_findings_file): no git, no gh, no file access. upstream.py loads the
document, calls these, validates with guidecfg.check_plan, and saves.

A cluster groups findings of one source that are reported together. Open clusters
(`planned`, `drafted`) can change; filed, handed-off, and rejected clusters are closed.
Membership lives only on the cluster (`findings`); a finding's cluster is derived.
"""
from __future__ import annotations

import copy
import re

import guidecfg

OPEN = guidecfg.OPEN_CLUSTER_STATUSES
CAP = guidecfg.CLUSTER_CAP
# A finding whose status becomes one of these leaves its open cluster (spec edge cases:
# findings dropped or merged by a later re-verification leave their cluster).
LEAVES_CLUSTER = guidecfg.LEAVES_CLUSTER_STATUSES
# Statuses a finding may have while it is placed in an open cluster by `plan set`.
PLACEABLE = guidecfg.DRAFTABLE_STATUSES


class PlanError(ValueError):
    """A plan change was refused; nothing was changed."""

    def __init__(self, problems: list[str] | str):
        self.problems = [problems] if isinstance(problems, str) else list(problems)
        super().__init__("; ".join(self.problems))


# --- queries ---------------------------------------------------------------------


def _clusters(data: dict) -> list[dict]:
    """The cluster entries; a malformed `clusters` value (not a list, or entries that are
    not mappings) is skipped here and reported by guidecfg.check_plan."""
    if not isinstance(data, dict):
        return []
    clusters = data.setdefault("clusters", [])
    return [c for c in clusters if isinstance(c, dict)] if isinstance(clusters, list) else []


def open_clusters(data: dict, source: str | None = None) -> list[dict]:
    return [c for c in _clusters(data) if c.get("status") in OPEN
            and (source is None or c.get("source") == source)]


def closed_clusters(data: dict, source: str | None = None) -> list[dict]:
    return [c for c in _clusters(data) if c.get("status") not in OPEN
            and (source is None or c.get("source") == source)]


def cluster_of(data: dict, finding_id: str) -> dict | None:
    for c in _clusters(data):
        if finding_id in (c.get("findings") or []):
            return c
    return None


def find_cluster(data: dict, cluster_id: str) -> dict:
    for c in _clusters(data):
        if c.get("id") == cluster_id:
            return c
    raise PlanError(f"unknown cluster {cluster_id!r} (not in findings/upstream.yaml)")


def find_finding(data: dict, finding_id: str) -> dict:
    for f in data.get("findings") or []:
        if f.get("id") == finding_id:
            return f
    raise PlanError(f"unknown finding {finding_id!r} (not in findings/upstream.yaml)")


def unassigned(data: dict, source: str | None = None) -> list[dict]:
    """Findings ready for the plan that no cluster holds: status `reverified` (or `drafted`
    without a cluster, after an interrupted run), in no cluster, and not excluded."""
    excluded = set(data.get("excluded") or [])
    members = {fid for c in _clusters(data) for fid in (c.get("findings") or [])}
    return [f for f in data.get("findings") or []
            if f.get("status") in PLACEABLE and f.get("id") not in members
            and f.get("id") not in excluded and (source is None or f.get("source") == source)]


def pending_approval(data: dict, source: str | None = None) -> list[dict]:
    """Findings left `approved` outside any cluster: a single-finding filing interrupted
    before this feature. They are filed or rejected one by one (`record`), never clustered."""
    members = {fid for c in _clusters(data) for fid in (c.get("findings") or [])}
    return [f for f in data.get("findings") or []
            if f.get("status") == "approved" and f.get("id") not in members
            and (source is None or f.get("source") == source)]


def _cluster_number(cluster_id: str) -> int:
    m = re.match(r"^UC-(\d+)$", str(cluster_id))
    return int(m.group(1)) if m else 0


def next_cluster_id(data: dict) -> str:
    """`UC-<max + 1>`; an id is never reused while its cluster exists."""
    return f"UC-{max((_cluster_number(c.get('id')) for c in _clusters(data)), default=0) + 1}"


def sources(data: dict) -> list[str]:
    """Source ids in the order they first appear among findings and clusters."""
    seen: list[str] = []
    for item in list(data.get("findings") or []) + _clusters(data):
        s = item.get("source")
        if s and s not in seen:
            seen.append(s)
    return seen


# --- maintenance ---------------------------------------------------------------------


def prune(data: dict) -> list[str]:
    """Members that were dropped, merged, or sent back to review leave their open cluster;
    open clusters left empty are deleted. Returns the ids of the deleted clusters."""
    status = {f.get("id"): f.get("status") for f in data.get("findings") or []}
    removed: list[str] = []
    kept: list[dict] = []
    for c in _clusters(data):
        if c.get("status") in OPEN:
            # A cluster that only shrinks keeps `accepted` and its status: the author accepted
            # these findings together and nothing was added (spec Clarifications, FR-010).
            # Membership changes that add or move findings go through `plan set`, which
            # resets the acceptance.
            c["findings"] = [fid for fid in (c.get("findings") or [])
                             if status.get(fid) not in LEAVES_CLUSTER]
            if not c["findings"]:
                removed.append(c.get("id"))
                continue
        kept.append(c)
    data["clusters"] = kept
    return removed


# --- export ----------------------------------------------------------------------------


def _open_view(c: dict) -> dict:
    view = {"id": c.get("id"), "title": c.get("title"), "rationale": c.get("rationale"),
            "status": c.get("status"), "accepted": bool(c.get("accepted", False)),
            "findings": list(c.get("findings") or [])}
    if c.get("run"):  # where a drafted cluster's draft is: .guide/runs/<run>/drafts/<id>.md
        view["run"] = c["run"]
    return view


def _reopen(cluster: dict, findings: dict[str, dict]) -> None:
    """A cluster whose membership changed goes back to `planned` and needs a new acceptance;
    the draft of a drafted cluster no longer matches, so its drafted members return to
    `reverified` (set_plan and exclude)."""
    if cluster.get("status") == "drafted":
        for fid in cluster.get("findings") or []:
            f = findings.get(fid)
            if f is not None and f.get("status") == "drafted":
                f["status"] = "reverified"
    cluster["status"] = "planned"
    cluster.pop("run", None)
    cluster["accepted"] = False


def _closed_view(c: dict) -> dict:
    view = {"id": c.get("id"), "title": c.get("title"), "status": c.get("status")}
    for key in ("filed", "document", "note"):
        if c.get(key):
            view[key] = c[key]
    view["findings"] = list(c.get("findings") or [])
    return view


def export(data: dict, source: str | None = None) -> dict:
    """The plan in the shape of `plan export` (contracts/upstream-cli.md)."""
    if source is not None:
        wanted = [source]
    else:
        wanted = [s for s in sources(data)
                  if open_clusters(data, s) or unassigned(data, s) or pending_approval(data, s)]
    by_id = {f.get("id"): f for f in data.get("findings") or []}
    excluded = list(data.get("excluded") or [])
    out = []
    for s in wanted:
        out.append({
            "source": s,
            "cap": CAP,
            "clusters": [_open_view(c) for c in open_clusters(data, s)],
            "unassigned": [{"id": f.get("id"), "kind": f.get("kind"), "summary": f.get("summary")}
                           for f in unassigned(data, s)],
            "closed": [_closed_view(c) for c in closed_clusters(data, s)],
            "pending_approval": [{"id": f.get("id"), "kind": f.get("kind"), "summary": f.get("summary")}
                                 for f in pending_approval(data, s)],
            "excluded": [fid for fid in excluded if (by_id.get(fid) or {}).get("source") == s],
        })
    return {"sources": out}


# --- edits ------------------------------------------------------------------------------


def _str(value) -> str:
    return value.strip() if isinstance(value, str) else ""


def set_plan(data: dict, new: dict) -> dict:
    """Replace the open clusters of each source listed in `new` (`plan set`).

    Returns a changed copy of `data`; raises PlanError with every problem and changes
    nothing when the new plan is not acceptable. Every saved open cluster needs a new
    acceptance (`accepted: false`)."""
    problems: list[str] = []
    if not isinstance(new, dict) or not isinstance(new.get("sources"), list):
        raise PlanError("the plan file must be a mapping with a `sources` list")
    result = copy.deepcopy(data)
    findings = {f.get("id"): f for f in result.get("findings") or []}
    excluded = set(result.get("excluded") or [])
    listed: set[str] = set()
    placed: dict[str, str] = {}  # finding id -> where it was placed in the new plan
    replacements: dict[str, list[dict]] = {}

    for si, entry in enumerate(new["sources"]):
        if not isinstance(entry, dict) or not _str(entry.get("source")):
            problems.append(f"sources[{si}]: needs a `source`")
            continue
        source = entry["source"].strip()
        if source in listed:
            problems.append(f"source {source!r} is listed more than once")
            continue
        listed.add(source)
        old_open = {c.get("id"): c for c in open_clusters(result, source)}
        clusters_in = entry.get("clusters") or []
        if not isinstance(clusters_in, list):
            problems.append(f"{source}: `clusters` must be a list")
            continue
        new_clusters: list[dict] = []
        used_ids: set[str] = set()
        for ci, raw in enumerate(clusters_in):
            where = f"{source} cluster {ci + 1}"
            if not isinstance(raw, dict):
                problems.append(f"{where}: must be a mapping")
                continue
            cid = raw.get("id")
            if cid is not None and not isinstance(cid, str):
                problems.append(f"{where}: `id` must be a cluster id like UC-<n>")
                continue
            if cid is not None:
                where = f"{source} {cid}"
                if cid not in old_open:
                    problems.append(f"{where}: not an open cluster of source {source!r}")
                    continue
                if cid in used_ids:
                    problems.append(f"{where}: listed more than once")
                    continue
                used_ids.add(cid)
            members = raw.get("findings") or []
            if not isinstance(members, list) or not all(isinstance(m, str) for m in members):
                problems.append(f"{where}: `findings` must be a list of finding ids")
                continue
            old = old_open.get(cid)
            unchanged_drafted = (old is not None and old.get("status") == "drafted"
                                 and set(members) == set(old.get("findings") or []))
            for fid in members:
                f = findings.get(fid)
                if f is None:
                    problems.append(f"{where}: unknown finding {fid}")
                    continue
                if fid in placed:
                    problems.append(f"{where}: {fid} is already placed in {placed[fid]}")
                    continue
                placed[fid] = where
                if f.get("source") != source:
                    problems.append(f"{where}: {fid} is a finding of source {f.get('source')!r}")
                    continue
                if fid in excluded:
                    problems.append(f"{where}: {fid} is excluded; bring it back with `plan include` first")
                    continue
                home = cluster_of(result, fid)
                if home is not None and home.get("status") not in OPEN:
                    problems.append(f"{where}: {fid} belongs to the closed cluster {home.get('id')}")
                    continue
                allowed = PLACEABLE + (("approved",) if unchanged_drafted else ())
                if f.get("status") not in allowed:
                    problems.append(f"{where}: {fid} has status {f.get('status')!r}; only re-verified "
                                    "or drafted findings can be placed in a cluster")
            if not members:
                continue  # empty clusters are dropped
            title, rationale = _str(raw.get("title")), _str(raw.get("rationale"))
            if not title or not rationale:
                problems.append(f"{where}: needs a non-empty `title` and `rationale`")
            new_clusters.append({"old": old, "title": title, "rationale": rationale,
                                 "findings": list(members), "unchanged_drafted": unchanged_drafted})
        if len(new_clusters) > CAP:
            problems.append(f"{source}: {len(new_clusters)} clusters, more than the cap of {CAP} "
                            "open clusters per source")
        kept_drafted = {id(nc["old"]) for nc in new_clusters if nc["unchanged_drafted"]}
        for cid, old in old_open.items():
            if id(old) in kept_drafted:
                continue
            for fid in old.get("findings") or []:
                if (findings.get(fid) or {}).get("status") == "approved":
                    problems.append(f"{source} {cid}: {fid} is approved; keep {cid} unchanged and file or "
                                    f"reject it before changing its findings")
        replacements[source] = new_clusters

    if problems:
        raise PlanError(problems)

    for source, new_clusters in replacements.items():
        old_open = open_clusters(result, source)
        # every drafted cluster that changed (or disappears) is reopened, so the findings
        # that leave it, and those that stay, go back to reverified
        kept_drafted = {id(nc["old"]) for nc in new_clusters if nc["unchanged_drafted"]}
        for old in old_open:
            if old.get("status") == "drafted" and id(old) not in kept_drafted:
                _reopen(old, findings)
        positions = [i for i, c in enumerate(result["clusters"]) if c in old_open]
        insert_at = positions[0] if positions else len(result["clusters"])
        result["clusters"] = [c for c in result["clusters"] if c not in old_open]
        saved: list[dict] = []
        for nc in new_clusters:
            old = nc["old"]
            if old is not None:
                cluster = dict(old)
                if not nc["unchanged_drafted"]:
                    _reopen(cluster, findings)
            else:
                cluster = {"id": None, "source": source, "status": "planned"}
            cluster.update(title=nc["title"], rationale=nc["rationale"], findings=nc["findings"],
                           accepted=False)
            saved.append(cluster)
        for cluster in saved:
            if cluster["id"] is None:
                cluster["id"] = next_cluster_id({"clusters": result["clusters"] + saved})
        ordered = [{k: c[k] for k in ("id", "source", "title", "rationale", "status", "accepted",
                                      "findings") if k in c} | {k: v for k, v in c.items()
                    if k not in ("id", "source", "title", "rationale", "status", "accepted", "findings")}
                   for c in saved]
        result["clusters"][insert_at:insert_at] = ordered

    problems = guidecfg.check_plan(result)
    if problems:
        raise PlanError(problems)
    return result


def accept(data: dict, source: str) -> list[str]:
    """Mark every open cluster of `source` accepted (FR-009a); returns their ids."""
    clusters = open_clusters(data, source)
    if not clusters:
        raise PlanError(f"source {source!r} has no open clusters to accept")
    loose = [f.get("id") for f in unassigned(data, source)]
    if loose:
        raise PlanError(f"source {source!r} has findings in no cluster ({', '.join(loose)}); place them with "
                        "`plan set` or take them out with `plan exclude` before accepting (FR-003)")
    for c in clusters:
        c["accepted"] = True
    return [c.get("id") for c in clusters]


def exclude(data: dict, ids: list[str]) -> list[str]:
    """Take findings out of clustering (FR-009); returns the ids of clusters removed because
    they became empty. Findings keep their status."""
    problems = []
    for fid in ids:
        try:
            find_finding(data, fid)
        except PlanError as err:
            problems.append(str(err))
            continue
        home = cluster_of(data, fid)
        if home is not None and home.get("status") not in OPEN:
            problems.append(f"{fid} belongs to the closed cluster {home.get('id')} and cannot be excluded")
        elif home is not None and any(find_finding(data, m).get("status") == "approved"
                                      for m in home.get("findings") or []):
            problems.append(f"{home.get('id')} has approved findings; file or reject it before excluding {fid}")
    if problems:
        raise PlanError(problems)
    excluded = data.setdefault("excluded", [])
    by_id = {f.get("id"): f for f in data.get("findings") or []}
    for fid in ids:
        home = cluster_of(data, fid)
        if home is not None:
            home["findings"] = [m for m in home.get("findings") or [] if m != fid]
            _reopen(home, by_id)  # the excluded finding itself keeps its status
        if fid not in excluded:
            excluded.append(fid)
    removed = [c.get("id") for c in open_clusters(data) if not c.get("findings")]
    data["clusters"] = [c for c in _clusters(data) if c.get("findings") or c.get("status") not in OPEN]
    return removed


def include(data: dict, ids: list[str]) -> None:
    """Bring excluded findings back; the next plan review places them (FR-009, FR-010)."""
    excluded = data.get("excluded") or []
    missing = [fid for fid in ids if fid not in excluded]
    if missing:
        raise PlanError(f"not excluded: {', '.join(missing)}")
    data["excluded"] = [fid for fid in excluded if fid not in ids]
