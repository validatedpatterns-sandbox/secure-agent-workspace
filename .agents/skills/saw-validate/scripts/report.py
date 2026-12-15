#!/usr/bin/env python3
"""Results file and final report for a saw-validate run.

  report.py --append <run_dir> method engine mode user target check status detail [sub] [log]
      (used by run-check.sh) adds one JSON line to <run_dir>/results.jsonl
  report.py --warn <run_dir> "<text>"
      records a run-wide warning (Kata skipped, APF skipped, ...)
  report.py --meta <run_dir> key=value ...
      records run facts shown above the table (cluster, branch, commit, profile, ...)
  report.py <run_dir>
      writes <run_dir>/report.md and prints it

The report can be rebuilt at any time, also after an interrupted run, from
results.jsonl alone.
"""
import json
import os
import sys
from collections import OrderedDict
from datetime import datetime, timezone
from pathlib import Path

ORDER = {"FAIL": 0, "NOT_RUN": 1, "SKIPPED": 2, "PASS": 3}


def append(run_dir, obj):
    run = Path(run_dir)
    run.mkdir(parents=True, exist_ok=True)
    obj["time"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    with open(run / "results.jsonl", "a") as f:
        f.write(json.dumps(obj) + "\n")


def load(run_dir):
    path = Path(run_dir) / "results.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def tail(log, n=15):
    try:
        lines = [l for l in Path(log).read_text(errors="replace").splitlines() if l.strip()]
    except OSError:
        return ""
    import re
    return "\n".join(re.sub(r"\x1b\[[0-9;]*m", "", l) for l in lines[-n:])


def build(run_dir):
    rows = load(run_dir)
    meta = OrderedDict()
    warnings = []
    cells = OrderedDict()   # (method, engine, mode, user, target, check) -> overall row
    steps = OrderedDict()   # same key -> list of step rows
    for r in rows:
        kind = r.get("kind", "result")
        if kind == "meta":
            meta[r["key"]] = r["value"]
            continue
        if kind == "warn":
            warnings.append(r["text"])
            continue
        key = (r["method"], r["engine"], r["mode"], r["user"], r["target"], r["check"])
        if r.get("sub"):
            steps.setdefault(key, []).append(r)
        elif r["status"] in ("PASS", "FAIL", "SKIPPED", "NOT_RUN"):
            cells[key] = r          # a rerun of the same cell replaces it

    # only the steps of each cell's latest attempt count (a rerun replaces it)
    for key, r in cells.items():
        if r.get("attempt"):
            steps[key] = [x for x in steps.get(key, []) if x.get("attempt") == r["attempt"]]
    # a cell whose command passed but printed a FAIL line still failed
    for key, r in cells.items():
        if r["status"] == "PASS" and any(s["status"] == "FAIL" for s in steps.get(key, [])):
            r["status"] = "FAIL"
            r["detail"] = "a step failed (see below)"

    counts = {s: sum(1 for r in cells.values() if r["status"] == s) for s in ORDER}
    overall = "FAIL" if counts["FAIL"] else ("INCOMPLETE" if counts["NOT_RUN"] else "PASS")

    out = [f"# SAW validation report: {overall}", ""]
    out.append(f"Generated {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')} from `{Path(run_dir) / 'results.jsonl'}`.")
    out.append("")
    for k, v in meta.items():
        out.append(f"- **{k}:** {v}")
    out.append(f"- **Totals:** {counts['PASS']} passed, {counts['FAIL']} failed, "
               f"{counts['SKIPPED']} skipped, {counts['NOT_RUN']} not run")
    out.append("")
    if warnings:
        out += ["## Warnings", ""] + [f"- {w}" for w in warnings] + [""]

    out += ["## Results", "",
            "| method | engine | mode | user | sandbox | check | result | detail |",
            "|---|---|---|---|---|---|---|---|"]
    for key, r in cells.items():
        method, engine, mode, user, target, check = key
        # one entry per step, worst result first: W1 PASS x11 -> "W1:P"
        worst = OrderedDict()
        for x in steps.get(key, []):
            if x["status"] in ("PASS", "FAIL") and x["sub"]:
                if worst.get(x["sub"]) != "FAIL":
                    worst[x["sub"]] = x["status"]
        steps_txt = " ".join(f"{k}:{v[0]}" for k, v in worst.items())
        detail = (r.get("detail") or "").replace("|", "\\|")
        if steps_txt and r["status"] != "SKIPPED":
            detail = steps_txt + (f"; {detail}" if r["status"] != "PASS" and detail else "")
        out.append(f"| {method} | {engine} | {mode} | {user} | {target} | {check} | **{r['status']}** | {detail} |")
    out.append("")

    failed = [(k, r) for k, r in cells.items() if r["status"] == "FAIL"]
    if failed:
        out += ["## Failures", ""]
        for key, r in failed:
            method, engine, mode, user, target, check = key
            out.append(f"### {check}: {user} ({mode}, {engine}, {method}) {target if target != '-' else ''}".rstrip())
            out.append("")
            seen = set()
            for s in steps.get(key, []):
                if s["status"] == "FAIL" and (s["sub"], s["detail"]) not in seen:
                    seen.add((s["sub"], s["detail"]))
                    out.append(f"- {s['sub']}: {s['detail']}")
            if r.get("detail"):
                out.append(f"- result: {r['detail']}")
            if r.get("log"):
                out += [f"- log: `{r['log']}`", "", "```", tail(r["log"]), "```"]
            out.append("")

    notes = [(k, s) for k, lst in steps.items() for s in lst
             if s["status"] == "NOTE" and (k not in cells or not cells[k].get("attempt")
                                         or s.get("attempt") == cells[k]["attempt"])]
    if notes:
        out += ["## Notes", ""]
        out += list(OrderedDict.fromkeys(f"- {k[3]} {k[5]} {s['sub']}: {s['detail']}" for k, s in notes))
        out.append("")

    text = "\n".join(out)
    (Path(run_dir) / "report.md").write_text(text)
    return text


def main():
    a = sys.argv[1:]
    if a and a[0] == "--append":
        run_dir, method, engine, mode, user, target, check, status, detail, *rest = a[1:]
        sub = rest[0] if rest else ""
        log = rest[1] if len(rest) > 1 else ""
        append(run_dir, dict(method=method, engine=engine, mode=mode, user=user, target=target,
                             check=check, status=status, detail=detail, sub=sub, log=log,
                             attempt=os.environ.get("SAW_ATTEMPT", "")))
    elif a and a[0] == "--warn":
        append(a[1], {"kind": "warn", "text": a[2]})
    elif a and a[0] == "--meta":
        for kv in a[2:]:
            k, _, v = kv.partition("=")
            append(a[1], {"kind": "meta", "key": k, "value": v})
    elif len(a) == 1:
        print(build(a[0]))
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main()
