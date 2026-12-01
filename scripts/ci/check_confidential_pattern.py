#!/usr/bin/env python3
"""Render both optional-Trustee states through the real clustergroup chart."""
import argparse
from pathlib import Path
import subprocess
import tempfile

import yaml

ROOT = Path(__file__).resolve().parents[2]


def helm(*args):
    result = subprocess.run(["helm", *map(str, args)], capture_output=True, text=True, timeout=90)
    if result.returncode:
        raise ValueError(result.stderr.strip())
    return [item for item in yaml.safe_load_all(result.stdout) if item]


def check(chart, directory):
    selector = directory / "selector"
    (selector / "templates").mkdir(parents=True)
    (selector / "Chart.yaml").write_text("apiVersion: v2\nname: selector\nversion: 0.1.0\n")
    (selector / "templates/selection.yaml").write_text(
        'apiVersion: v1\nkind: ConfigMap\nmetadata: {name: selection}\ndata:\n'
        '  path: {{ tpl (index .Values.clusterGroup.sharedValueFiles 0) . | quote }}\n')
    base = ["-f", ROOT / "values-global.yaml", "-f", ROOT / "values-prod.yaml"]
    for enabled in ("false", "true"):
        switch = ["--set", "global.confidential.enabled=" + enabled]
        selection, = helm("template", "selector", selector, *base, *switch)
        overlay = ROOT / selection["data"]["path"].lstrip("/")
        if not overlay.is_file():
            raise ValueError("selected confidential overlay does not exist")
        for multi in ("false", "true"):
            docs = helm("template", "saw", chart, "--namespace", "vp-gitops", *base,
                        "-f", overlay, *switch, "--set", "global.multiSourceSupport=" + multi,
                        "--set", "global.vpArgoNamespace=vp-gitops", "--set",
                        "global.repoURL=https://github.com/example/secure-agent-workspace.git",
                        "--set", "global.targetRevision=main")
            subscriptions = [x for x in docs if x["kind"] == "Subscription"]
            assert any(x["spec"]["name"] == "sandboxed-containers-operator" for x in subscriptions)
            trustee = [x for x in subscriptions if x["spec"]["name"] == "trustee-operator"]
            apps = [x for x in docs if x["kind"] == "Application" and x["metadata"]["name"] == "saw-trustee"]
            namespaces = [x for x in docs if x["kind"] == "Namespace" and x["metadata"]["name"] == "trustee-operator-system"]
            groups = [x for x in docs if x["kind"] == "OperatorGroup" and x["metadata"]["namespace"] == "trustee-operator-system"]
            if enabled == "false":
                assert not trustee and not apps and not namespaces and not groups
                continue
            assert len(trustee) == len(apps) == len(namespaces) == len(groups) == 1
            assert trustee[0]["spec"]["installPlanApproval"] == "Manual"
            osc, = [x for x in subscriptions if x["spec"]["name"] == "sandboxed-containers-operator"]
            assert osc["spec"]["installPlanApproval"] == "Manual"
            spec = apps[0]["spec"]
            sources = spec.get("sources") or [spec["source"]]
            source, = [x for x in sources if x.get("path") == "charts/saw-trustee"]
            parameters = source["helm"]["parameters"]
            setting, = [x for x in parameters if x["name"] == "global.confidential.enabled"]
            assert str(setting["value"]).lower() == "true"
            assert not setting.get("forceString")
            assert any(x.endswith(selection["data"]["path"]) for x in source["helm"]["valueFiles"])
            # Render the actual generated child's inputs, including the parent's
            # explicit parameter. This catches a value dropped across app levels.
            child = helm("template", "saw-trustee", ROOT / "charts/saw-trustee",
                         "--namespace", "trustee-operator-system", *base, "-f", overlay,
                         "--set", "global.confidential.enabled=" + str(setting["value"]).lower())
            assert {x["kind"] for x in child} == {"NetworkPolicy", "TrusteeConfig"}
    print("Optional Trustee: disabled/enabled parent and child renders passed (single/multi-source).")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--chart", type=Path, required=True, help="unpacked clustergroup chart")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="saw-pattern-check-") as temporary:
        check(args.chart, Path(temporary))


if __name__ == "__main__":
    main()
