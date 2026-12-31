#!/usr/bin/env -S uv run --locked --offline python
"""Add native OCSF export to the named disposable VM's Helm manifests.

The output contains a disposable client key in the cloud-init Secret.
Pass it directly to Helm. Do not log or export the rendered Secret.
"""

import copy
import json
import os
from pathlib import Path
import re
import stat
import sys

import yaml


NAMESPACE = "saw-a7289-v"
TLS_HOME = "/home/cloud-user/.config/openshell/a7289-ocsf"
ENDPOINT = "https://collector.saw-a7289-fixtures.svc.cluster.local:44318"


def gateway_config(text, *, agent_traces=False):
    if re.search(r"^\[openshell\.gateway\.otlp(?:\.|\])", text, re.MULTILINE):
        raise ValueError("The test renderer refuses an existing OTLP configuration")
    transport = [
        "endpoint = " + json.dumps(ENDPOINT),
        'protocol = "http/protobuf"',
        *[f"{field} = {json.dumps(TLS_HOME + '/' + filename)}" for field, filename in (
            ("ca_file", "ca.crt"), ("cert_file", "client.crt"), ("key_file", "client.key"),
        )],
    ]
    tables = ["ocsf", "agent"] if agent_traces else ["ocsf"]
    return text.rstrip() + "\n\n" + "\n".join(
        line for table in tables for line in [
            f"[openshell.gateway.otlp.{table}]", "enabled = true", *transport, "",
        ]
    )


def render(documents, tls_directory, *, agent_traces=False):
    tls = {}
    for filename in ("ca.crt", "client.crt", "client.key"):
        path = tls_directory / filename
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= 32768:
            raise ValueError("Use regular bounded test TLS files")
        if filename == "client.key" and stat.S_IMODE(info.st_mode) & 0o077:
            raise ValueError("The disposable client key must have owner-only permissions")
        tls[filename] = path.read_text()
    result = copy.deepcopy(documents)
    changed = set()
    for document in result:
        metadata = document.get("metadata", {})
        kind, name = document["kind"], metadata.get("name")
        if metadata.get("namespace", NAMESPACE) != NAMESPACE:
            if name in {"a7289-v-installer", "a7289-v-cloudinit"} or kind == "EgressFirewall":
                raise ValueError("The test renderer modifies only the disposable VM namespace")
            # Preserve chart-owned image-pull bindings in the golden-image
            # namespace. This renderer never changes their access rules.
            continue
        if kind == "ConfigMap" and name == "a7289-v-installer":
            document["data"]["gateway.toml"] = gateway_config(
                document["data"]["gateway.toml"], agent_traces=agent_traces)
            changed.add("installer")
        elif kind == "Secret" and name == "a7289-v-cloudinit":
            cloud = yaml.safe_load(document["stringData"]["userData"])
            files = cloud["write_files"]
            matches = [item for item in files if item["path"] == "/etc/openshell/gateway.toml"]
            if len(matches) != 1 or any(item["path"].startswith(TLS_HOME + "/") for item in files):
                raise ValueError("Unexpected cloud-init test configuration")
            matches[0]["content"] = gateway_config(matches[0]["content"], agent_traces=agent_traces)
            files.extend({"path": TLS_HOME + "/" + filename, "owner": "cloud-user:cloud-user",
                          "permissions": "0600", "content": content} for filename, content in tls.items())
            document["stringData"]["userData"] = "#cloud-config\n" + yaml.safe_dump(cloud, sort_keys=False)
            changed.add("cloudinit")
        elif kind == "EgressFirewall" and name == "default":
            rules = document["spec"]["egress"]
            first_deny = next(index for index, rule in enumerate(rules) if rule["type"] == "Deny")
            rules.insert(first_deny, {"type": "Allow", "to": {
                "dnsName": "collector.saw-a7289-fixtures.svc.cluster.local",
            }, "ports": [{"protocol": "TCP", "port": 44318}]})
            changed.add("egress")
    if changed != {"installer", "cloudinit", "egress"}:
        raise ValueError("The expected disposable VM manifests were not found")
    return result


def main():
    try:
        documents = [item for item in yaml.safe_load_all(sys.stdin) if item]
        traces = os.environ.get("A7289_VM_AGENT_TRACES", "")
        if traces not in ("", "1"):
            raise ValueError("Use A7289_VM_AGENT_TRACES=1 only for the optional MLflow fixture")
        result = render(documents, Path(os.environ["A7289_VM_TLS_DIR"]), agent_traces=traces == "1")
        yaml.safe_dump_all(result, sys.stdout, sort_keys=False)
    except (KeyError, ValueError, OSError, yaml.YAMLError) as error:
        # Parsing errors can contain private input. Keep diagnostics structural.
        sys.stderr.write(f"Disposable VM render failed ({type(error).__name__})\n")
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
