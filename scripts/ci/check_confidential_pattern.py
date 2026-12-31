#!/usr/bin/env python3
"""Render both optional-Trustee states through the real clustergroup chart."""
import argparse
import json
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


def render_child(source, namespace="trustee-operator-system"):
    args = []
    for filename in source["helm"]["valueFiles"]:
        if filename.startswith("$patternref/"):
            path = ROOT / filename.removeprefix("$patternref/")
        elif filename.startswith("/"):
            path = ROOT / filename.lstrip("/")
        else:
            path = ROOT / source["path"] / filename
        path = path.resolve()
        if path.is_file():
            args.extend(("-f", path))
    for parameter in source["helm"]["parameters"]:
        value = parameter.get("value")
        value = str(value).lower() if isinstance(value, bool) else "" if value is None else str(value)
        args.extend(("--set-string" if parameter.get("forceString") else "--set",
                     parameter["name"] + "=" + value))
    return helm("template", "saw-trustee", ROOT / source["path"],
                "--namespace", namespace, *args)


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
            mode = ["--set", "global.multiSourceSupport=" + multi]
            if multi == "true":
                # In clustergroup 0.9, chartVersion selects a multi-source
                # application; the global flag alone does not change its shape.
                mode += ["--set", "clusterGroup.applications.saw-trustee.chartVersion=main",
                         "--set", "global.multiSourceRepoUrl=https://github.com/example/secure-agent-workspace.git"]
            docs = helm("template", "saw", chart, "--namespace", "vp-gitops", *base,
                        "-f", overlay, *switch, *mode,
                        "--set", "global.vpArgoNamespace=vp-gitops", "--set",
                        "global.repoURL=https://github.com/example/secure-agent-workspace.git",
                        "--set", "global.targetRevision=main")
            subscriptions = [x for x in docs if x["kind"] == "Subscription"]
            osc, = [x for x in subscriptions if x["spec"]["name"] == "sandboxed-containers-operator"]
            assert osc["spec"].get("config", {}).get("resources") == {
                "requests": {"cpu": "100m", "memory": "256Mi"},
                "limits": {"cpu": "200m", "memory": "512Mi"},
            }
            trustee = [x for x in subscriptions if x["spec"]["name"] == "trustee-operator"]
            apps = [x for x in docs if x["kind"] == "Application" and x["metadata"]["name"] == "saw-trustee"]
            namespaces = [x for x in docs if x["kind"] == "Namespace" and x["metadata"]["name"] == "trustee-operator-system"]
            groups = [x for x in docs if x["kind"] == "OperatorGroup" and x["metadata"]["namespace"] == "trustee-operator-system"]
            if enabled == "false":
                assert not trustee and not apps and not namespaces and not groups
                continue
            assert len(trustee) == len(apps) == len(namespaces) == len(groups) == 1
            assert trustee[0]["spec"]["installPlanApproval"] == "Manual"
            assert osc["spec"]["installPlanApproval"] == "Manual"
            spec = apps[0]["spec"]
            assert ("sources" in spec) == (multi == "true")
            sources = spec.get("sources") or [spec["source"]]
            source, = [x for x in sources if x.get("path") == "charts/saw-trustee"]
            parameters = source["helm"]["parameters"]
            setting, = [x for x in parameters if x["name"] == "global.confidential.enabled"]
            assert str(setting["value"]).lower() == "true"
            assert not setting.get("forceString")
            assert any(x.endswith(selection["data"]["path"]) for x in source["helm"]["valueFiles"])
            assert any(x.endswith("/overrides/trustee-registrations.yaml") for x in source["helm"]["valueFiles"])
            # Render the actual generated child's inputs, including the parent's
            # explicit parameter. This catches a value dropped across app levels.
            child = render_child(source)
            assert {x["kind"] for x in child} == {
                "NetworkPolicy", "TrusteeConfig", "ConfigMap", "ServiceAccount", "Role", "RoleBinding", "CronJob"}
            assert next(x for x in child if x["kind"] == "CronJob")["spec"]["suspend"] is True
            assert next(x for x in child if x["kind"] == "Role")["rules"] == []
            # Substitute the administrator's per-application registration file
            # with the checked-in canary fixture, then resolve the actual child
            # values again in both Argo source modes.
            staging = helm("template", "saw", chart, "--namespace", "vp-gitops", *base,
                           "-f", overlay, *switch, *mode,
                           "--set", "global.vpArgoNamespace=vp-gitops", "--set",
                           "global.repoURL=https://github.com/example/secure-agent-workspace.git",
                           "--set", "global.targetRevision=main", "--set",
                           "clusterGroup.applications.saw-trustee.extraValueFiles[0]=/tests/fixtures/trustee-bridge-values.yaml")
            app, = [x for x in staging if x["kind"] == "Application" and x["metadata"]["name"] == "saw-trustee"]
            sources = app["spec"].get("sources") or [app["spec"]["source"]]
            staged_source, = [x for x in sources if x.get("path") == "charts/saw-trustee"]
            staged = render_child(staged_source)
            assert sum(x["kind"] == "ExternalSecret" for x in staged) == 3
            assert sum(x["kind"] == "CronJob" for x in staged) == 1
            assert not any(x["kind"] == "Secret" for x in staged)
    for hardware in ("amd-snp", "intel-tdx", "azure-peerpods"):
        for multi in ("false", "true"):
            flags = ["--set", "global.confidential.enabled=true", "--set-string", "global.confidential.hardware=" + hardware,
                     "--set", "global.multiSourceSupport=" + multi,
                     "--set", "global.vpArgoNamespace=vp-gitops", "--set", "global.repoURL=https://github.com/example/saw.git",
                     "--set", "global.targetRevision=main", "--set", "global.clusterDomain=cluster.example.com"]
            if multi == "true":
                for name in ("saw-kata", "saw-trustee", "saw-users", "openshell-rhdh"):
                    flags += ["--set", "clusterGroup.applications." + name + ".chartVersion=main"]
            overlays = ["-f", ROOT / "overrides/values-confidential.yaml", "-f",
                        ROOT / ("overrides/values-confidential-" + hardware + ".yaml")]
            docs = helm("template", "saw", chart, "--namespace", "vp-gitops", *base, *overlays, *flags)
            # Installation parameters must survive the real parent chart, not
            # only a direct render of RHDH. clustergroup's nested global values
            # can otherwise stringify booleans before the generator sees them.
            for name in ("saw-users", "openshell-rhdh"):
                app, = [x for x in docs if x["kind"] == "Application" and x["metadata"]["name"] == name]
                sources = app["spec"].get("sources") or [app["spec"]["source"]]
                source, = [x for x in sources if x.get("path") == "charts/" + name]
                params = {x["name"]: x for x in source["helm"]["parameters"]}
                assert params["global.confidential.enabled"]["value"] == "true"
                assert not params["global.confidential.enabled"].get("forceString")
                assert params["global.confidential.hardware"]["value"] == hardware
                assert params["global.confidential.airgap"]["value"] == "false"
                assert not params["global.confidential.airgap"].get("forceString")
                if name == "openshell-rhdh":
                    portal = render_child(source, "rhdh")
                    deployment, = [x for x in portal if x["kind"] == "Deployment"
                                   and x["metadata"]["name"] == "saw-workspaces-generator"]
                    value, = [e["value"] for e in deployment["spec"]["template"]["spec"]["containers"][0]["env"]
                              if e["name"] == "SAW_USERS_VALUES"]
                    assert json.loads(value)["global"]["confidential"] == {
                        "enabled": True, "hardware": hardware, "airgap": False}
            for name, namespace in (("saw-kata", "openshift-sandboxed-containers-operator"),
                                    ("saw-trustee", "trustee-operator-system")):
                app, = [x for x in docs if x["kind"] == "Application" and x["metadata"]["name"] == name]
                sources = app["spec"].get("sources") or [app["spec"]["source"]]
                source, = [x for x in sources if x.get("path") == "charts/" + name]
                params = source["helm"]["parameters"]
                assert next(x for x in params if x["name"] == "global.confidential.hardware")["value"] == hardware
                if hardware == "azure-peerpods" and name == "saw-kata":
                    # These are public platform IDs, supplied by the administrator.
                    for key, value in {"resourceGroup":"example", "region":"westus", "subnetID":"/subscriptions/example/subnet",
                                       "nsgID":"/subscriptions/example/nsg", "imageID":"/subscriptions/example/image"}.items():
                        params.append({"name": "peerPods.azure." + key, "value": value, "forceString": True})
                    params.append({"name": "peerPods.perPodInitdata", "value": "true", "forceString": False})
                child = render_child(source, namespace)
                if name == "saw-trustee":
                    assert next(x for x in child if x["kind"] == "TrusteeConfig")["spec"]["profileType"] == "Restricted"
                    assert any(x.get("name") == "saw-trustee-service-ca" and x.get("jsonPointers") == ["/data"]
                               for x in app["spec"].get("ignoreDifferences", []))
                else:
                    assert next(x for x in child if x["kind"] == "KataConfig")["spec"]["enablePeerPods"] == (hardware == "azure-peerpods")
            if hardware != "azure-peerpods":
                single = helm("template", "saw", chart, "--namespace", "vp-gitops", *base, *overlays,
                              "-f", ROOT / "overrides/confidential-single-node.example.yaml", *flags)
                app, = [x for x in single if x["kind"] == "Application" and x["metadata"]["name"] == "saw-kata"]
                sources = app["spec"].get("sources") or [app["spec"]["source"]]
                source, = [x for x in sources if x.get("path") == "charts/saw-kata"]
                child = render_child(source, "openshift-sandboxed-containers-operator")
                assert not any(x["kind"] == "NodeFeatureDiscovery" for x in child)
                pool = next(x for x in child if x["kind"] == "KataConfig")
                assert pool["spec"]["kataConfigPoolSelector"] == {"matchLabels": {"node-role.kubernetes.io/master": ""}}
    print("Optional Trustee and all three hardware profiles passed parent/child renders in both source modes.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--chart", type=Path, required=True, help="unpacked clustergroup chart")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="saw-pattern-check-") as temporary:
        check(args.chart, Path(temporary))


if __name__ == "__main__":
    main()
