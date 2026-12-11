#!/usr/bin/env python3
"""Check the values-secret file the pattern will load. Never prints a secret value.

Usage: check-secrets.py [--users valpod,valkata]

--users lists container/Kata test users; their inference credentials must also
be written to hub/saw-<user>, so the inference entry needs those vaultPrefixes.

Prints KEY=value lines (for the agent) and exits 0. KEY_FILES_WITH_WHITESPACE
lists key files that start or end with whitespace (usually a final newline):
container/Kata workspaces reject those credentials. INFERENCE=ok means the
pattern install and the quickstart can both use it.
"""
import argparse
import os
from pathlib import Path

import yaml


def secret_file():
    if os.environ.get("VALUES_SECRET"):
        return Path(os.environ["VALUES_SECRET"]).expanduser()
    # Same order as the Validated Patterns secret loader
    for name in ("values-secret-secure-agent-workspace.yaml", "values-secret.yaml"):
        p = Path.home() / name
        if p.exists():
            return p
    return Path.home() / "values-secret.yaml"


def unset(v):
    return v is None or str(v).strip() == "" or "<" in str(v)


WHITESPACE = []   # key files with leading/trailing whitespace (e.g. a final newline)


def state(field):
    """ok / absent / placeholder / missing-file / empty-file"""
    if field is None:
        return "absent"
    if "path" in field:
        p = Path(str(field["path"])).expanduser()
        if not p.is_file():
            return "missing-file"
        if p.stat().st_size == 0:
            return "empty-file"
        # The secret loader stores the file byte for byte. Container and Kata
        # supervisors reject a credential with a newline or space ("prohibited
        # characters"), which shows up as a provider HTTP 500. Only the ends are
        # read; the value is never printed.
        data = p.read_bytes()
        if field.get("name") != "private_key" and data != data.strip():
            WHITESPACE.append(str(p))
        return "ok"
    if field.get("onMissingValue") == "generate":
        return "ok"
    return "placeholder" if unset(field.get("value")) else "ok"


def fields_of(entry):
    return {f.get("name"): f for f in (entry or {}).get("fields") or []}


def plain(field):
    # only for non-secret fields (provider, model, url, username)
    if field is None or "path" in field or unset(field.get("value")):
        return ""
    return str(field["value"])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--users", default="")
    args = ap.parse_args()

    path = secret_file()
    print(f"SECRET_FILE={path}")
    if not path.exists():
        print("SECRET_FILE_EXISTS=no")
        print("INFERENCE=missing")
        return
    print("SECRET_FILE_EXISTS=yes")

    doc = yaml.safe_load(path.read_text()) or {}
    entries = {}
    for e in doc.get("secrets") or []:
        entries.setdefault(e.get("name"), e)

    # --- inference ---
    inf = entries.get("inference")
    if inf is None:
        print("INFERENCE=missing")
    else:
        f = fields_of(inf)
        provider, model, url = plain(f.get("provider")), plain(f.get("model")), plain(f.get("url"))
        key = state(f.get("api_key"))
        problems = []
        if url:
            kind = "custom-inference"
            if not model:
                problems.append("model")
            # a keyless in-cluster endpoint is fine; an https one normally needs a key
            if key not in ("ok", "absent") and not url.startswith("http://"):
                problems.append("api_key")
        else:
            kind = provider or "unknown"
            if not provider:
                problems.append("provider")
            if key != "ok":
                problems.append("api_key")
        print(f"INFERENCE={'ok' if not problems else 'incomplete'}")
        print(f"INFERENCE_KIND={kind}")
        print(f"INFERENCE_PROVIDER={provider}")
        print(f"INFERENCE_MODEL={model}")
        print(f"INFERENCE_URL={url}")
        print(f"INFERENCE_API_KEY={key}")
        if problems:
            print(f"INFERENCE_MISSING={','.join(problems)}")
        prefixes = inf.get("vaultPrefixes") or ["hub"]
        print(f"INFERENCE_PREFIXES={','.join(prefixes)}")
        users = [u for u in args.users.split(",") if u]
        missing = [f"hub/saw-{u}" for u in users if f"hub/saw-{u}" not in prefixes]
        print(f"INFERENCE_MISSING_PREFIXES={','.join(missing)}")
        if "hub" not in prefixes:
            # VM users and the quickstart read the shared hub prefix
            print("INFERENCE_NOTE=hub not in vaultPrefixes; VM workspaces read hub/inference")

    # --- web search ---
    ws = entries.get("web-search")
    if ws is None:
        print("WEB_SEARCH=absent")
    else:
        print(f"WEB_SEARCH={'ok' if state(fields_of(ws).get('api_key')) == 'ok' else 'incomplete'}")

    # --- APF ---
    ghcr = fields_of(entries.get("ghcr")) if "ghcr" in entries else None
    if ghcr is None:
        print("APF_GHCR=absent")
    else:
        ok = plain(ghcr.get("username")) and state(ghcr.get("token")) == "ok"
        print(f"APF_GHCR={'ok' if ok else 'incomplete'}")
    sign = fields_of(entries.get("apf-signing")) if "apf-signing" in entries else None
    if sign is None:
        print("APF_SIGNING=absent")
    else:
        print(f"APF_SIGNING={'ok' if state(sign.get('seed')) == 'ok' else 'incomplete'}")

    # credential files that would be stored with a newline or spaces
    print(f"KEY_FILES_WITH_WHITESPACE={','.join(sorted(set(WHITESPACE)))}")


if __name__ == "__main__":
    main()
