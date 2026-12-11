#!/usr/bin/env python3
"""List the SAW-BOM profiles and what each one would deploy.

Usage:
  list-profiles.py                 table of every profile
  list-profiles.py --targets NAME  one line per agent sandbox to test:
                                   <workspace> <sandbox> <type>

An agent sandbox is an enabled openclaw sandbox, or a nemoclaw sandbox that
runs OpenClaw (agent: openclaw). Generic toolbox sandboxes have no agent and
are skipped. Reads charts/saw-bom/profiles only; changes nothing.
"""
import argparse
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[4]
PROFILES = ROOT / "charts/saw-bom/profiles"
DEFAULT = "data-science"


def load(path):
    try:
        return yaml.safe_load(path.read_text()) or {}
    except FileNotFoundError:
        return {}


def profile(name):
    """Return (sandboxes, providers) for one profile across its workspaces."""
    sandboxes, providers = [], set()
    for variant in sorted(p for p in (PROFILES / name).iterdir() if p.is_dir()):
        ws = load(variant / "workspace.yaml")
        ws_name = (ws.get("metadata") or {}).get("name") or variant.name
        if (ws.get("spec") or {}).get("enabled") is False:
            continue
        for p in (load(variant / "providers.yaml").get("spec") or {}).get("providers") or []:
            if p.get("enabled", True):
                providers.add(p.get("type") or p.get("name"))
        for s in (load(variant / "sandbox.yaml").get("spec") or {}).get("sandboxes") or []:
            if not s.get("enabled", True):
                continue
            agent = s.get("type") == "openclaw" or s.get("agent") == "openclaw"
            sandboxes.append((ws_name, s["name"], s.get("type", "?"), agent))
    return sandboxes, sorted(providers)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--targets", metavar="PROFILE")
    args = ap.parse_args()

    if args.targets:
        if not (PROFILES / args.targets).is_dir():
            raise SystemExit(f"unknown profile: {args.targets}")
        for ws, sb, kind, agent in profile(args.targets)[0]:
            if agent:
                print(ws, sb, kind)
        return

    for d in sorted(p.name for p in PROFILES.iterdir() if p.is_dir()):
        sandboxes, providers = profile(d)
        mark = "  (default)" if d == DEFAULT else ""
        print(f"{d}{mark}")
        print(f"  providers: {', '.join(providers) or '-'}")
        for ws, sb, kind, agent in sandboxes:
            print(f"  {ws}/{sb}: {kind}{'' if agent else '  (no agent, not tested)'}")


if __name__ == "__main__":
    main()
