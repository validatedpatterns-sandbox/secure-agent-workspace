import json

import pytest
import yaml

from test_openshell_rhdh_chart import one, render
from test_saw_upstream_workspaces import ROOT


@pytest.mark.parametrize("mode", ["container", "kata"])
def test_workspace_forms_use_immutable_site_templates_and_registry_versions(tmp_path, mode):
    config = {"portal": {"deploymentModes": ["vm", mode], "admins": ["admin"]},
              "rhdh": {"rbac": {"enabled": False}}}
    values = tmp_path / "values.yaml"
    values.write_text(yaml.safe_dump(config))
    docs = render("-f", str(ROOT / "overrides/saw-container.yaml"), "-f", str(values))

    task = one(docs, "Task", "saw-workspace")["spec"]
    run = next(step for step in task["steps"] if step["name"] == "run")
    env = {item["name"]: item.get("value") for item in run["env"]}
    assert json.loads(env["SAW_DEPLOYMENT_MODES"]) == ["vm", mode]
    assert env["KEYCLOAK_SECRET_FILE"] == "/etc/saw-owner-directory/client_secret"
    assert one(docs, "ExternalSecret", "saw-generator-keycloak")
    manifest = one(docs, "ConfigMap", env["WORKSPACE_TEMPLATES_NAME"])
    assert manifest["immutable"] is True
    assert manifest["metadata"]["namespace"] == env["WORKSPACE_TEMPLATES_NAMESPACE"] == "rhdh"
    template = json.loads(manifest["data"][f"{mode}-data-science.json"])
    apps = [resource for resource in template["resources"] if resource["kind"] == "Application"]
    assert len(apps) == 3
    assert {app["metadata"]["name"] for app in apps} == {
        "saw-sawprototypeowner", "saw-sawprototypeowner-gateway", "saw-sawprototypeowner-bom",
    }
    for app in apps:
        compare = app["metadata"]["annotations"].get("argocd.argoproj.io/compare-options")
        expected = "ServerSideDiff=true" if app["metadata"]["name"].endswith("-gateway") else None
        assert compare == expected

    pipeline = one(docs, "Pipeline", "saw-workspace-delete")["spec"]
    assert [stage["timeout"] for stage in pipeline["tasks"]] == ["5m0s", "42m0s", "5m0s"]
    removal = pipeline["tasks"][1]
    assert next(param["value"] for param in removal["params"] if param["name"] == "timeout") == "2400"

    forms = one(docs, "ConfigMap", "saw-rhdh-templates")["data"]
    for name in ("create-workspace", "create-workspace-for-user", "delete-workspace",
                 "delete-workspace-for-user", "set-workspace-state"):
        form = yaml.safe_load(forms[f"{name}.yaml"])["spec"]
        current, *later = form["steps"]
        request = next(step for step in later if step["id"] == "request")
        data = request["input"]["body"]["stringData"]
        if name == "set-workspace-state":
            assert current["id"] == "current"
            assert data["workspaceVersion"] == "${{ steps['current'].output.body.workspaceVersion }}"
            assert form["parameters"][0]["properties"]["operation"]["enum"] == ["stop", "start"]
        else:
            assert current["id"] == "workspace-version"
            assert data["workspaceVersion"] == "${{ steps['workspace-version'].output.body.workspaceVersion }}"
        if name.startswith("create"):
            assert mode in form["parameters"][-1]["properties"]["deploymentMode"]["enum"]
        if name.startswith("delete"):
            run_spec = next(step for step in later if step["id"] == "run")["input"]["body"]["spec"]
            assert run_spec["timeouts"]["pipeline"] == "1h30m"


def test_workspace_writer_permissions_do_not_reach_pipeline_service_account():
    docs = render("-f", str(ROOT / "overrides/saw-container.yaml"))
    task_binding = one(docs, "RoleBinding", "saw-openshell-workspace-writer-reader")
    assert task_binding["subjects"] == [{"kind": "ServiceAccount", "name": "saw-portal-provisioner",
                                         "namespace": "saw-portal"}]
    task_read = one(docs, "Role", "saw-openshell-workspace-writer-reader")
    assert task_read["rules"][0]["verbs"] == ["get"]
    writer_role = one(docs, "RoleBinding", "saw-openshell-workspace-writer")
    namespace_role = one(docs, "ClusterRoleBinding", "saw-openshell-workspace-writer")
    for binding in (writer_role, namespace_role):
        assert binding["subjects"] == [{"kind": "ServiceAccount", "name": "saw-openshell-workspace-writer",
                                        "namespace": "rhdh"}]
    writer_policy = one(docs, "ValidatingAdmissionPolicy", "saw-openshell-workspace-writer")
    expression = writer_policy["spec"]["matchConditions"][0]["expression"]
    assert "system:serviceaccount:rhdh:saw-openshell-workspace-writer" in expression
    assert "saw-portal-provisioner" not in expression
