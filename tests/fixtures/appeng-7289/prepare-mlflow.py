"""Write disposable MLflow Secret manifests to a private local directory.

Do not put this directory in Git or in the sanitized evidence export.
"""

import argparse
import base64
import json
import os
from pathlib import Path
import re
import secrets
import stat


NAMESPACE = "saw-a7289-fixtures"


def write(path, value):
    with path.open("x") as handle:
        os.chmod(path, 0o600)
        json.dump(value, handle)
        handle.write("\n")


def secret(name, run_id, data):
    return {"apiVersion": "v1", "kind": "Secret", "type": "Opaque",
            "metadata": {"name": name, "namespace": NAMESPACE,
                         "labels": {"saw.redhat.com/test-suite": "appeng-7289",
                                    "saw.redhat.com/test-run": run_id}}, "stringData": data}


def prepare(directory, run_id):
    directory.mkdir(mode=0o700)
    data = {"server-secret": secrets.token_urlsafe(48)}
    for role, username in (("admin", "a7289-admin"), ("owner", "a7289-writer"), ("peer", "a7289-peer")):
        data[role + "-username"] = username
        data[role + "-password"] = secrets.token_urlsafe(32)
    write(directory / "auth-secret.json", secret("a7289-mlflow-auth", run_id, data))


def prepare_export(directory, run_id, experiment_id):
    if not stat.S_ISDIR(directory.lstat().st_mode) or stat.S_IMODE(directory.stat().st_mode) & 0o077:
        raise ValueError("Use an owner-only private directory")
    path = directory / "auth-secret.json"
    if not stat.S_ISREG(path.lstat().st_mode) or stat.S_IMODE(path.stat().st_mode) & 0o077:
        raise ValueError("Use the owner-only generated Secret manifest")
    auth = json.loads(path.read_text())
    if auth["metadata"]["labels"]["saw.redhat.com/test-run"] != run_id:
        raise ValueError("The private credentials belong to a different run")
    data = auth["stringData"]
    header = base64.b64encode((data["owner-username"] + ":" + data["owner-password"]).encode()).decode()
    write(directory / "export-secret.json", secret("a7289-mlflow-export", run_id,
          {"authorization": "Basic " + header, "experiment-id": experiment_id}))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_id")
    parser.add_argument("directory", type=Path)
    parser.add_argument("--experiment-id")
    args = parser.parse_args()
    if not re.fullmatch(r"[a-f0-9]{12}", args.run_id):
        parser.error("Use the APPENG-7289 run ID")
    if args.experiment_id is None:
        prepare(args.directory, args.run_id)
        action = "auth-secret.json created"
    else:
        if not re.fullmatch(r"[0-9]+", args.experiment_id):
            parser.error("Use the numeric ID returned by MLflow bootstrap")
        prepare_export(args.directory, args.run_id, args.experiment_id)
        action = "export-secret.json created"
    print(json.dumps({"run_id": args.run_id, "action": action, "credentials_printed": False}))


if __name__ == "__main__":
    main()
