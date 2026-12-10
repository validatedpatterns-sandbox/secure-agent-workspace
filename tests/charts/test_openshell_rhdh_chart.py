"""Render the self-service portal chart (charts/openshell-rhdh)."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest
from helm_cache import run_helm
import yaml

ROOT = Path(__file__).resolve().parents[2]
CHART = ROOT / "charts" / "openshell-rhdh"
HELM = shutil.which("helm")

pytestmark = pytest.mark.skipif(not HELM, reason="helm is not installed")


def render(*args):
    result = run_helm([HELM, "template", "openshell-rhdh", str(CHART), "-n", "rhdh", *args],
                            capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    return [d for d in yaml.safe_load_all(result.stdout) if d]


def one(docs, kind, name):
    found = [d for d in docs if d["kind"] == kind and d["metadata"]["name"] == name]
    assert len(found) == 1, f"{kind}/{name}: {len(found)}"
    return found[0]


@pytest.mark.parametrize("minutes,wait,task", [(30, "1800", "32m0s"), (60, "3600", "1h2m0s"),
                                            (58, "3480", "1h0m0s"), (1, "60", "3m0s")])
def test_bounded_site_guest_readiness_timeout(minutes, wait, task):
    docs = render("--set", f"portal.sandboxReadyTimeoutMinutes={minutes}")
    pipeline = one(docs, "Pipeline", "saw-workspace-create")
    stage = next(t for t in pipeline["spec"]["tasks"] if t["name"] == "sandboxes")
    assert stage["timeout"] == task
    assert {p["name"]: p["value"] for p in stage["params"]}["timeout"] == wait
    assert {p["name"]: p["value"] for p in stage["params"]}["action"] == "wait-ready"
    cm = one(docs, "ConfigMap", "saw-rhdh-templates")
    for key in ("create-workspace.yaml", "create-workspace-for-user.yaml"):
        if key in cm["data"]:
            form = yaml.safe_load(cm["data"][key])
            step = next(s for s in form["spec"]["steps"] if s["id"] == "task-sandboxes")
            assert step["each"] == list(range(1, (minutes + 2) * 3 + 1))


@pytest.mark.parametrize("minutes", ["0", "61", "false", "1.5", "unlimited"])
def test_invalid_guest_readiness_timeout_fails_render(minutes):
    result = run_helm([HELM, "template", "openshell-rhdh", str(CHART), "-n", "rhdh",
                      "--set", f"portal.sandboxReadyTimeoutMinutes={minutes}"], capture_output=True, text=True)
    assert result.returncode != 0 and not result.stdout.strip()


@pytest.fixture(scope="module")
def docs():
    return render()


@pytest.mark.ci_external
def test_templates_are_the_generated_form_with_the_provisioner(docs):
    cm = one(docs, "ConfigMap", "saw-rhdh-templates")
    create = yaml.safe_load(cm["data"]["create-workspace.yaml"])
    delete = yaml.safe_load(cm["data"]["delete-workspace.yaml"])
    for template in (create, delete):
        run = next(s for s in template["spec"]["steps"] if s["id"] == "run")
        spec = run["input"]["body"]["spec"]
        assert spec["taskRunTemplate"]["serviceAccountName"] == "saw-portal-provisioner"
        assert [p["name"] for p in spec["params"]] == ["request"]
        request = next(s for s in template["spec"]["steps"] if s["id"] == "request")
        assert request["input"]["body"]["stringData"]["token"] == "${{ secrets.backstageToken }}"
    assert "__PROVISIONER_SA__" not in cm["data"]["create-workspace.yaml"]


@pytest.mark.ci_external
@pytest.mark.parametrize("container", [False, True])
def test_every_form_field_reaches_the_request(docs, container):
    """The form asks for what the catalog says each profile needs, and the
    request Secret carries each field under <secret>.<field>."""
    catalog = json.loads((CHART / "files" / "profile-catalog.json").read_text())["profiles"]
    create = yaml.safe_load(one(docs, "ConfigMap", "saw-rhdh-templates")["data"]["create-workspace.yaml"])
    string_data = create["spec"]["steps"][0]["input"]["body"]["stringData"]
    if container:
        site = ROOT/"tests/fixtures/container-site.yaml"
        with_containers = render("-f",str(site))
        create=yaml.safe_load(one(with_containers,"ConfigMap","saw-rhdh-templates")["data"]["create-workspace.yaml"])
        string_data=create["spec"]["steps"][0]["input"]["body"]["stringData"]
    else:
        catalog={k:v for k,v in catalog.items() if k!="audited-openclaw"}
    one_of = create["spec"]["parameters"][0]["dependencies"]["profile"]["oneOf"]
    assert sorted(o["properties"]["profile"]["const"] for o in one_of) == sorted(catalog)
    for profile, spec in catalog.items():
        for secret, s in spec["secrets"].items():
            for field in s["fields"]:
                assert f"{secret}.{field['key']}" in string_data
                if field["kind"] == "secret":
                    assert string_data[f"{secret}.{field['key']}"].startswith("${{ secrets.")


@pytest.mark.ci_external
def test_proxy_endpoints_only_post_to_the_portal_namespace(docs):
    config = yaml.safe_load(one(docs, "ConfigMap", "saw-rhdh-app-config")["data"]["app-config-saw.yaml"])
    endpoints = dict(config["proxy"]["endpoints"])
    status = endpoints.pop("/saw-status")
    assert status["target"] == "http://saw-workspaces-generator.saw-portal.svc:4355/status"
    assert status["allowedMethods"] == ["GET"] and status["allowedHeaders"] == ["X-Saw-Token"]
    assert status["credentials"] == "require" and "headers" not in status
    assert set(endpoints) == {"/saw-requests", "/saw-pipelineruns"}
    for ep in endpoints.values():
        assert ep["allowedMethods"] == ["POST"]
        assert "/namespaces/saw-portal/" in ep["target"]
        assert ep["credentials"] == "require"
    assert config["auth"]["providers"]["oidc"]["production"]["metadataUrl"] == \
        "https://openshell-keycloak-ingress-saw-keycloak.apps.example.com/realms/openshell/.well-known/openid-configuration"
    urls = [loc["target"] for loc in config["catalog"]["locations"]]
    assert "http://saw-workspaces-generator.saw-portal.svc:4355/catalog.yaml" in urls


@pytest.mark.ci_external
def test_rhdh_can_only_create_requests_and_runs(docs):
    role = one(docs, "Role", "rhdh-portal")
    assert role["metadata"]["namespace"] == "saw-portal"
    assert role["rules"] == [{"apiGroups": [""], "resources": ["secrets"], "verbs": ["create"]},
                             {"apiGroups": ["tekton.dev"], "resources": ["pipelineruns"], "verbs": ["create"]}]


@pytest.mark.ci_external
def test_admission_pins_the_pipeline_runs(docs):
    policy = one(docs, "ValidatingAdmissionPolicy", "saw-portal-pipelineruns")
    exprs = " ".join(v["expression"] for v in policy["spec"]["validations"])
    for needle in ("saw-workspace-create", "saw-workspace-delete", "saw-portal-provisioner",
                   "matches('^saw-req-[a-z0-9]{1,20}$')", "!has(object.spec.pipelineSpec)"):
        assert needle in exprs
    assert policy["spec"]["matchConditions"][0]["expression"] == \
        "request.userInfo.username == 'system:serviceaccount:rhdh:rhdh-portal'"
    # Review: a field list, so taskRunTemplate.podTemplate (host aliases,
    # environment) cannot reach the provisioner's pods.
    assert "object.spec.all(k, k in ['pipelineRef', 'params', 'taskRunTemplate', 'timeouts'])" in exprs
    assert "object.spec.taskRunTemplate.all(k, k == 'serviceAccountName')" in exprs


@pytest.mark.ci_external
def test_the_applicationset_renders_saw_users_per_workspace(docs):
    aset = one(docs, "ApplicationSet", "saw-portal-workspaces")
    assert aset["metadata"]["namespace"] == "vp-gitops"
    template = aset["spec"]["template"]
    # Not saw-*: saw-users names a user's apps saw-<u>, saw-<u>-bom, saw-<u>-secrets.
    assert template["metadata"]["name"] == "portal-ws-{{ .name }}"
    assert aset["spec"]["syncPolicy"] == {"applicationsSync": "create-update",
                                          "preserveResourcesOnDeletion": True}
    assert template["spec"]["source"]["path"] == "charts/saw-users"
    assert template["spec"]["source"]["targetRevision"] == "{{ .revision }}"
    assert template["spec"]["source"]["helm"]["values"] == "{{ .values }}"
    plugin = one(docs, "ConfigMap", "saw-portal-generator")
    token = one(docs, "Secret", "saw-portal-generator")
    assert plugin["data"]["token"] == "$saw-portal-generator:token"
    assert token["metadata"]["labels"]["app.kubernetes.io/part-of"] == "argocd"
    generator_token = one(docs, "Secret", "saw-workspaces-generator")
    assert generator_token["stringData"]["token"] == token["stringData"]["token"]


@pytest.mark.ci_external
def test_the_generator_gets_valid_saw_users_defaults(docs):
    deploy = one(docs, "Deployment", "saw-workspaces-generator")
    env = {e["name"]: e.get("value") for e in deploy["spec"]["template"]["spec"]["containers"][0]["env"]}
    values = json.loads(env["SAW_USERS_VALUES"])
    assert values["namespaceLabels"] == {"saw.redhat.com/portal": "true"}
    assert values["global"]["vpArgoNamespace"] == "vp-gitops"


def generator_defaults(docs):
    deploy = one(docs, "Deployment", "saw-workspaces-generator")
    env = {e["name"]: e.get("value") for e in deploy["spec"]["template"]["spec"]["containers"][0]["env"]}
    return json.loads(env["SAW_USERS_VALUES"])


@pytest.mark.ci_external
def test_portal_workspaces_get_the_governance_engine():
    """A portal workspace's gateway must use the pattern's engine: without
    global.governance, saw-users renders interceptor bindings against APF."""
    values = generator_defaults(render("--set", "global.governance.engine=apf"))
    assert values["global"]["governance"] == {"engine": "apf"}
    assert "governance" in yaml.safe_load((ROOT / "charts" / "saw-users" / "values.yaml").read_text())["machineGlobals"]


@pytest.mark.ci_external
def test_portal_workspaces_without_governance_keep_the_default(docs):
    assert "governance" not in generator_defaults(docs)["global"]


@pytest.mark.ci_external
def test_the_pipeline_task_runs_portal_py(docs):
    task = one(docs, "Task", "saw-workspace")
    step = next(s for s in task["spec"]["steps"] if s["name"] == "run")
    assert step["command"] == ["python3", "/opt/saw/portal.py", "$(params.action)", "$(params.arg)",
                               "$(params.timeout)"]
    assert [r["name"] for r in task["spec"]["results"]] == ["user"]
    env = {e["name"]: e.get("value") for e in step["env"]}
    # Review (#57): no switch to trust the form's owner instead of the token.
    assert "VERIFY_TOKEN" not in env
    values = yaml.safe_load((CHART / "values.yaml").read_text())
    assert "verifyToken" not in values["portal"]
    assert env["RHDH_INTERNAL_URL"] == "https://backstage-developer-hub-rhdh.apps.example.com"
    assert env["ARGO_NAMESPACE"] == "vp-gitops"
    assert env["RESULT_PATH"] == "$(results.user.path)"
    run = next(e for e in step["env"] if e["name"] == "PIPELINE_RUN")
    assert run["valueFrom"] == {"fieldRef": {"fieldPath": "metadata.labels['tekton.dev/pipelineRun']"}}
    scripts = one(docs, "ConfigMap", "saw-portal-scripts")
    assert scripts["data"]["portal.py"] == (CHART / "files" / "portal.py").read_text()


@pytest.mark.ci_external
def test_rbac_shows_admin_templates_to_admins_only():
    docs = render("--set", "portal.admins[0]=admin")
    config = yaml.safe_load(one(docs, "ConfigMap", "saw-rhdh-app-config")["data"]["app-config-saw.yaml"])
    assert config["permission"]["enabled"] is True
    kc = config["catalog"]["providers"]["keycloakOrg"]["default"]
    assert kc["realm"] == "openshell" and kc["clientId"] == "rhdh"
    rbac = one(docs, "ConfigMap", "saw-rhdh-rbac")["data"]
    policy = rbac["rbac-policy.csv"]
    assert "g, group:default/saw-users, role:default/saw-user" in policy
    assert "g, user:default/admin, role:default/saw-admin" in policy
    assert "catalog-entity" not in policy          # catalog reads: conditional only
    conds = {c["roleEntityRef"]: c["conditions"]
             for c in yaml.safe_load_all(rbac["rbac-conditional-policies.yaml"])
             if c["resourceType"] == "catalog-entity"}
    user_rules = conds["role:default/saw-user"]["anyOf"]
    assert user_rules[0]["rule"] == "IS_ENTITY_OWNER" and len(user_rules) == 2
    hidden = [c["not"]["params"]["label"] for c in user_rules[1]["allOf"][1:]]
    assert hidden == ["saw.redhat.com/admin", "saw.redhat.com/new-users", "saw.redhat.com/owners"]
    # any kind: the templates and the generator's "Get started" card
    assert conds["role:default/saw-new"] == {"rule": "HAS_LABEL", "resourceType": "catalog-entity",
                                             "params": {"label": "saw.redhat.com/new-users"}}
    assert conds["role:default/saw-owner"]["params"]["label"] == "saw.redhat.com/owners"
    # users read and cancel only their own scaffolder tasks; admins all
    tasks = [c for c in yaml.safe_load_all(rbac["rbac-conditional-policies.yaml"])
             if c["resourceType"] == "scaffolder-task"]
    assert [(t["roleEntityRef"], t["conditions"]) for t in tasks] == [
        ("role:default/saw-user", {"rule": "IS_TASK_OWNER", "resourceType": "scaffolder-task",
                                   "params": {"createdBy": ["$currentUser"]}})]
    assert "role:default/saw-user, scaffolder.task.read" not in policy
    assert "p, role:default/saw-admin, scaffolder.task.read, read, allow" in policy
    # admins: every entity but templates, and the admin templates only
    admin = conds["role:default/saw-admin"]["anyOf"]
    assert admin[0]["not"] == {"rule": "IS_ENTITY_KIND", "resourceType": "catalog-entity",
                               "params": {"kinds": ["template"]}}
    assert admin[1]["params"]["label"] == "saw.redhat.com/admin"
    job = one(docs, "Job", "saw-rhdh-keycloak-client")["spec"]["template"]["spec"]["containers"][0]
    assert {e["name"]: e.get("value") for e in job["env"]}["ADMINS"] == "admin"
    assert "g, group:default/saw-without-workspace, role:default/saw-new" in policy
    assert "g, group:default/saw-workspace-owners, role:default/saw-owner" in policy
    templates = one(docs, "ConfigMap", "saw-rhdh-templates")["data"]
    for name in ("create-workspace-for-user.yaml", "delete-workspace-for-user.yaml"):
        assert yaml.safe_load(templates[name])["metadata"]["labels"] == {"saw.redhat.com/admin": "true"}
    # create or update: every user (no audience label), so not administrators
    assert "labels" not in yaml.safe_load(templates["create-workspace.yaml"])["metadata"]
    assert yaml.safe_load(templates["delete-workspace.yaml"])["metadata"]["labels"] == \
        {"saw.redhat.com/owners": "true"}
    gen = one(docs, "Deployment", "saw-workspaces-generator")["spec"]["template"]["spec"]
    genv = {e["name"]: e.get("value") for e in gen["containers"][0]["env"]}
    assert genv["USERS_GROUP"] == "saw-users" and genv["KEYCLOAK_CLIENT_ID"] == "rhdh"
    assert one(docs, "ExternalSecret", "saw-generator-keycloak")["metadata"]["namespace"] == "saw-portal"
    files = one(docs, "Backstage", "developer-hub")["spec"]["application"]["extraFiles"]
    assert {"name": "saw-rhdh-rbac"} in files["configMaps"]
    job = one(docs, "Job", "saw-rhdh-keycloak-client")
    env = {e["name"]: e.get("value") for e in job["spec"]["template"]["spec"]["containers"][0]["env"]}
    assert env["USERS_GROUP"] == "saw-users"
    off = render("--set", "rhdh.rbac.enabled=false")
    assert not [d for d in off if d["kind"] == "ConfigMap" and d["metadata"]["name"] == "saw-rhdh-rbac"]
    assert "keycloakOrg" not in yaml.safe_load(one(off, "ConfigMap", "saw-rhdh-app-config")["data"]
                                               ["app-config-saw.yaml"])["catalog"].get("providers", {})


@pytest.mark.ci_external
def test_the_provisioner_may_delete_only_portal_applications(docs):
    policy = one(docs, "ValidatingAdmissionPolicy", "saw-portal-application-deletes")
    expr = policy["spec"]["validations"][0]["expression"]
    assert "oldObject.metadata.labels['saw.redhat.com/portal'] == 'true'" in expr
    assert "startsWith('portal-ws-')" in expr
    role = [d for d in docs if d["kind"] == "Role" and d["metadata"]["name"] == "saw-portal-provisioner"
            and d["metadata"]["namespace"] == "vp-gitops"]
    assert role and role[0]["rules"] == [{"apiGroups": ["argoproj.io"], "resources": ["applications"],
                                          "verbs": ["get", "delete"]}]


@pytest.mark.ci_external
def test_stale_requests_are_cleaned_up(docs):
    cron = one(docs, "CronJob", "saw-portal-cleanup")
    container = cron["spec"]["jobTemplate"]["spec"]["template"]["spec"]["containers"][0]
    assert container["command"] == ["python3", "/opt/saw/portal.py", "cleanup"]
    assert cron["spec"]["jobTemplate"]["spec"]["template"]["spec"]["serviceAccountName"] == "saw-portal-cleanup"
    role = [d for d in docs if d["kind"] == "Role" and d["metadata"]["name"] == "saw-portal-cleanup"][0]
    assert role["rules"] == [{"apiGroups": [""], "resources": ["secrets"], "verbs": ["list", "delete"]}]


@pytest.mark.ci_external
def test_the_backstage_version_is_the_newest_the_cluster_serves():
    """RHDH operator 1.10 serves v1alpha4 and v1alpha5 only (found live:
    v1alpha3 was refused). Argo CD passes the cluster's API versions."""
    def version(*args):
        return one(render(*args), "Backstage", "developer-hub")["apiVersion"]
    assert version() == "rhdh.redhat.com/v1alpha5"
    assert version("--api-versions", "rhdh.redhat.com/v1alpha4/Backstage",
                   "--api-versions", "rhdh.redhat.com/v1alpha5/Backstage") == "rhdh.redhat.com/v1alpha5"
    assert version("--api-versions", "rhdh.redhat.com/v1alpha3/Backstage",
                   "--api-versions", "rhdh.redhat.com/v1alpha4/Backstage") == "rhdh.redhat.com/v1alpha4"
    assert version("--set", "rhdh.apiVersion=rhdh.redhat.com/v1alpha3") == "rhdh.redhat.com/v1alpha3"


@pytest.mark.ci_external
def test_only_rhdh_and_argo_cd_reach_the_generator(docs):
    """Review (#57): /catalog.yaml has no token, so the pod takes traffic
    only from RHDH's and Argo CD's namespaces."""
    policy = one(docs, "NetworkPolicy", "saw-workspaces-generator")
    assert policy["metadata"]["namespace"] == "saw-portal"
    assert policy["spec"]["podSelector"] == {"matchLabels": {"app.kubernetes.io/name": "saw-workspaces-generator"}}
    sources = [f["namespaceSelector"]["matchLabels"]["kubernetes.io/metadata.name"]
               for f in policy["spec"]["ingress"][0]["from"]]
    assert sources == ["rhdh", "vp-gitops"]
    assert policy["spec"]["ingress"][0]["ports"] == [{"protocol": "TCP", "port": 4355}]
    off = render("--set", "portal.generator.networkPolicy=false")
    assert not [d for d in off if d["kind"] == "NetworkPolicy"]


@pytest.mark.ci_external
@pytest.mark.parametrize("name", ["saw-portal-pipelineruns", "saw-portal-requests"])
def test_admission_checks_updates_too(docs, name):
    """Review (#57): a later Role change must not let RHDH's account edit a
    request or a run into another shape."""
    policy = one(docs, "ValidatingAdmissionPolicy", name)
    assert policy["spec"]["matchConstraints"]["resourceRules"][0]["operations"] == ["CREATE", "UPDATE"]


CREATE_TASKS = ["register", "argo-cd-apps", "vm", "vm-running", "sandboxes"]
DELETE_TASKS = ["unregister", "argo-cd-removes", "finish"]


@pytest.mark.ci_external
def test_each_stage_is_a_pipeline_task(docs):
    """The Tekton tab draws these: the first task acts, the others wait for
    Argo CD (which still builds and removes the workspace), in order."""
    for action, tasks, acts in (("create", CREATE_TASKS, ["create", "wait-apps", "wait-vm", "wait-running",
                                                           "wait-ready"]),
                                ("delete", DELETE_TASKS, ["delete", "wait-gone", "finish-delete"])):
        spec = one(docs, "Pipeline", f"saw-workspace-{action}")["spec"]
        assert [t["name"] for t in spec["tasks"]] == tasks
        assert [t.get("runAfter") for t in spec["tasks"]] == [None] + [[t] for t in tasks[:-1]]
        params = [{p["name"]: p["value"] for p in t["params"]} for t in spec["tasks"]]
        assert [p["action"] for p in params] == acts
        assert params[0]["arg"] == "$(params.request)"
        assert {p["arg"] for p in params[1:]} == {f"$(tasks.{tasks[0]}.results.user)"}


@pytest.mark.ci_external
def test_the_templates_follow_the_pipeline_tasks(docs):
    cm = one(docs, "ConfigMap", "saw-rhdh-templates")
    create = yaml.safe_load(cm["data"]["create-workspace.yaml"])
    delete = yaml.safe_load(cm["data"]["delete-workspace.yaml"])
    tail = ["pipeline", "pipeline-log", "pipeline-check"]
    assert [s["id"] for s in delete["spec"]["steps"]] == \
        ["request", "run", *[f"task-{t}" for t in DELETE_TASKS], *tail]
    assert [s["id"] for s in create["spec"]["steps"]] == \
        ["request", "run", *[f"task-{t}" for t in CREATE_TASKS], *tail, "status", "status-log"]
    assert delete["spec"]["presentation"]["buttonLabels"]["createButtonText"] == "Delete workspace"
    picker = delete["spec"]["parameters"][0]["properties"]["workspace"]
    assert picker["ui:field"] == "OwnedEntityPicker"
    assert picker["ui:options"]["catalogFilter"] == {"kind": "Component", "spec.type": "agent-workspace"}
    assert delete["spec"]["steps"][0]["input"]["body"]["stringData"]["workspace"] == "${{ parameters.workspace }}"
    labels = {"create": "saw-${{ user.ref | parseEntityRef | pick('name') }}",
              "delete": "${{ parameters.workspace | parseEntityRef | pick('name') }}"}
    for template, action in ((create, "create"), (delete, "delete")):
        run = template["spec"]["steps"][1]["input"]["body"]
        # On the workspace's Tekton tab; the first task refuses another user's label.
        assert run["metadata"]["labels"]["backstage.io/kubernetes-id"] == labels[action]
        assert run["spec"]["pipelineRef"]["name"] == f"saw-workspace-{action}"
        for step in template["spec"]["steps"][2:]:
            if step["action"] == "debug:log":
                continue
            assert step["input"]["path"].startswith("/proxy/saw-status/")
            assert step["input"]["headers"] == {"X-Saw-Token": "${{ secrets.backstageToken }}"}
            # A waiting step carries on so the log and the check run.
            assert step["input"].get("continueOnBadResponse", False) == ("each" in step)
    steps = {s["id"]: s for s in create["spec"]["steps"]}
    assert steps["task-sandboxes"]["input"]["path"].endswith("?task=sandboxes&wait=20")
    assert steps["pipeline-check"]["input"]["path"].endswith("?assert=1")
    assert len(steps["task-sandboxes"]["each"]) * 20 >= 30 * 60
    assert create["spec"]["output"]["text"][0]["content"] == "${{ steps.status.output.body.text }}"


@pytest.mark.ci_external
def test_the_tekton_tab_reads_only_the_portal_namespace(docs):
    config = yaml.safe_load(one(docs, "ConfigMap", "saw-rhdh-app-config")["data"]["app-config-saw.yaml"])
    k8s = config["kubernetes"]
    assert k8s["objectTypes"] == ["pods"]
    assert {c["plural"] for c in k8s["customResources"]} == {"pipelineruns", "taskruns"}
    assert k8s["clusterLocatorMethods"][0]["clusters"][0]["serviceAccountToken"] == \
        {"$file": "/opt/app-root/src/saw/token"}
    role = one(docs, "Role", "rhdh-kubernetes-reader")
    assert role["metadata"]["namespace"] == "saw-portal"
    assert {v for r in role["rules"] for v in r["verbs"]} == {"get", "list", "watch"}
    assert not [d for d in docs if d["kind"] == "ClusterRoleBinding"
                and any(s["name"] == "rhdh-kubernetes-reader" for s in d["subjects"])]
    plugins = yaml.safe_load(one(docs, "ConfigMap", "saw-rhdh-dynamic-plugins")["data"]["dynamic-plugins.yaml"])
    assert any("tekton" in p["package"] for p in plugins["plugins"])
    files = one(docs, "Backstage", "developer-hub")["spec"]["application"]["extraFiles"]
    assert files["secrets"] == [{"name": "rhdh-kubernetes-reader-token", "key": "token"}]
    off = render("--set", "rhdh.tekton.enabled=false")
    assert "kubernetes" not in yaml.safe_load(
        one(off, "ConfigMap", "saw-rhdh-app-config")["data"]["app-config-saw.yaml"])


@pytest.mark.ci_external
def test_the_generator_may_only_read_progress(docs):
    roles = [d for d in docs if d["kind"] == "Role" and d["metadata"]["name"] == "saw-workspaces-generator"]
    verbs = {(r["metadata"]["namespace"], g, res, v) for r in roles for rule in r["rules"]
             for g in rule["apiGroups"] for res in rule["resources"] for v in rule["verbs"]}
    vm = one(docs, "ClusterRole", "saw-workspaces-generator-vm-reader")["rules"]
    assert vm == [{"apiGroups": ["kubevirt.io"], "resources": ["virtualmachines"], "verbs": ["get"]}]
    assert verbs == {("saw-portal", "", "configmaps", "get"), ("saw-portal", "", "configmaps", "list"),
                     ("saw-portal", "tekton.dev", "pipelineruns", "get"), ("saw-portal", "", "pods", "list"),
                     ("saw-portal", "", "pods/log", "get"), ("vp-gitops", "argoproj.io", "applications", "get")}
    env = {e["name"]: e["value"] for e in one(docs, "Deployment", "saw-workspaces-generator")
           ["spec"]["template"]["spec"]["containers"][0]["env"]}
    assert env["ARGO_NAMESPACE"] == "vp-gitops" and env["RHDH_INTERNAL_URL"] == env["RHDH_BASE_URL"]


@pytest.mark.ci_external
def test_the_sidebar_hides_what_the_portal_does_not_use(docs):
    config = yaml.safe_load(one(docs, "ConfigMap", "saw-rhdh-app-config")["data"]["app-config-saw.yaml"])
    items = config["dynamicPlugins"]["frontend"]["default.main-menu-items"]["menuItems"]
    assert items == {name: {"enabled": False}
                     for name in ("default.apis", "default.learning-path", "default.my-group")}
    shown = yaml.safe_load(one(render("--set", "rhdh.hiddenMenuItems=null"), "ConfigMap", "saw-rhdh-app-config")
                           ["data"]["app-config-saw.yaml"])
    assert "dynamicPlugins" not in shown


@pytest.mark.ci_external
def test_the_home_page_has_actions_and_workspaces_only(docs):
    plugins = yaml.safe_load(one(docs, "ConfigMap", "saw-rhdh-dynamic-plugins")["data"]["dynamic-plugins.yaml"])
    (home,) = [p for p in plugins["plugins"] if "dynamic-home-page" in p["package"]]
    conf = home["pluginConfig"]["dynamicPlugins"]["frontend"]["red-hat-developer-hub.backstage-plugin-dynamic-home-page"]
    # The override replaces the default config: the route must be kept.
    # No other route: RHDH's own /catalog-import would win anyway.
    assert conf["dynamicRoutes"] == [{"path": "/", "importName": "DynamicHomePage"}]
    cards = [m["importName"] for m in conf["mountPoints"] if m["mountPoint"] == "home.page/cards"]
    assert cards == ["TemplateSection", "EntitySection"]           # no OnboardingSection
    titles = json.loads(one(docs, "ConfigMap", "saw-rhdh-templates")["data"]["translations.json"])
    assert titles["plugin.homepage"]["en"]["templates.title"] == "Actions"
    assert titles["plugin.homepage"]["en"]["entities.title"] == "Workspaces"
    config = yaml.safe_load(one(docs, "ConfigMap", "saw-rhdh-app-config")["data"]["app-config-saw.yaml"])
    assert config["i18n"]["overrides"] == ["/opt/app-root/src/saw/translations.json"]
    default = render("--set", "rhdh.homePage.enabled=false")
    plugins = yaml.safe_load(one(default, "ConfigMap", "saw-rhdh-dynamic-plugins")["data"]["dynamic-plugins.yaml"])
    assert not [p for p in plugins["plugins"] if "dynamic-home-page" in p["package"]]
    assert "translations.json" not in one(default, "ConfigMap", "saw-rhdh-templates")["data"]


@pytest.mark.ci_external
def test_the_portal_is_branded_and_unused_plugins_are_off(docs):
    import base64
    config = yaml.safe_load(one(docs, "ConfigMap", "saw-rhdh-app-config")["data"]["app-config-saw.yaml"])
    assert config["app"]["title"] == "Secure Agent Workspace Self Service"
    assert config["catalog"]["orphanStrategy"] == "delete"
    for mode in ("light", "dark"):
        uri = config["app"]["branding"]["fullLogo"][mode]
        assert uri.startswith("data:image/svg+xml;base64,")
        assert b"Secure Agent Workspace" in base64.b64decode(uri.split(",", 1)[1])
    plugins = yaml.safe_load(one(docs, "ConfigMap", "saw-rhdh-dynamic-plugins")["data"]["dynamic-plugins.yaml"])
    off = {p["package"] for p in plugins["plugins"] if p["disabled"]}
    assert "./dynamic-plugins/dist/backstage-plugin-techdocs" in off
    assert "./dynamic-plugins/dist/red-hat-developer-hub-backstage-plugin-quickstart" in off


@pytest.mark.ci_external
def test_admins_get_templates_for_another_user():
    docs = render("--set", "portal.admins[0]=admin")
    cm = one(docs, "ConfigMap", "saw-rhdh-templates")
    create = yaml.safe_load(cm["data"]["create-workspace-for-user.yaml"])
    delete = yaml.safe_load(cm["data"]["delete-workspace-for-user.yaml"])
    assert create["metadata"]["name"] == "create-saw-workspace-for-user"
    assert create["spec"]["parameters"][0]["required"] == ["forUser"]
    body = create["spec"]["steps"][0]["input"]["body"]["stringData"]
    assert body["forUser"] == "${{ parameters.forUser }}"
    run = create["spec"]["steps"][1]["input"]["body"]
    assert run["metadata"]["labels"]["backstage.io/kubernetes-id"] == "saw-${{ parameters.forUser }}"
    status = next(s for s in create["spec"]["steps"] if s["id"] == "status")
    assert status["input"]["path"] == "/proxy/saw-status/workspace?user=${{ parameters.forUser }}"
    assert delete["spec"]["parameters"][0]["properties"]["workspace"]["ui:field"] == "EntityPicker"
    config = yaml.safe_load(one(docs, "ConfigMap", "saw-rhdh-app-config")["data"]["app-config-saw.yaml"])
    targets = [loc["target"] for loc in config["catalog"]["locations"]]
    assert "/opt/app-root/src/saw/create-workspace-for-user.yaml" in targets
    task = one(docs, "Task", "saw-workspace")
    env = {e["name"]: e.get("value") for e in next(s for s in task["spec"]["steps"] if s["name"] == "run")["env"]}
    assert env["PORTAL_ADMINS"] == "admin"
    none = render("--set", "portal.admins=null")
    assert "create-workspace-for-user.yaml" not in one(none, "ConfigMap", "saw-rhdh-templates")["data"]


@pytest.mark.ci_external
def test_no_status_call_outlives_the_router_timeout(docs):
    """The scaffolder reaches RHDH's proxy through RHDH's route; the OpenShift
    router drops a request quiet for 30 s (found live: a delete step waiting
    50 s failed with 'network error')."""
    import re
    cm = one(docs, "ConfigMap", "saw-rhdh-templates")["data"]
    waits = [int(w) for name, text in cm.items() if name.endswith(".yaml")
             for w in re.findall(r"wait=(\d+)", text)]
    assert waits and max(waits) < 30


# -- TLS (review of #57: verification was off by default) -------------------------

def _envs(container):
    return {e["name"]: e.get("value") for e in container.get("env", [])}


@pytest.mark.ci_external
@pytest.mark.parametrize("rbac", ["true", "false"])
def test_readiness_uses_the_ingress_ca_in_generator_and_pipeline(rbac):
    docs = render("--set", f"rhdh.rbac.enabled={rbac}")
    generator = one(docs, "Deployment", "saw-workspaces-generator")["spec"]["template"]["spec"]
    task = one(docs, "Task", "saw-workspace")["spec"]
    run = next(s for s in task["steps"] if s["name"] == "run")
    for container in (generator["containers"][0], run):
        assert _envs(container)["SSL_CERT_FILE"] == "/opt/saw-ca/ca-bundle.crt"
        assert {"name": "saw-ca", "mountPath": "/opt/saw-ca", "readOnly": True} in container["volumeMounts"]
    init = task["steps"][0]
    assert init["name"] == "saw-ca-bundle"
    expected = dict(generator["initContainers"][0])
    expected["computeResources"] = expected.pop("resources")
    assert init == expected
    ca_volumes = [v for v in generator["volumes"] if v["name"].startswith("saw-")]
    assert all(v in task["volumes"] for v in ca_volumes)


def tls_settings(docs):
    backstage = next(d for d in docs if d["kind"] == "Backstage")
    config = yaml.safe_load(one(docs, "ConfigMap", "saw-rhdh-app-config")["data"]["app-config-saw.yaml"])
    generator = one(docs, "Deployment", "saw-workspaces-generator")["spec"]["template"]["spec"]
    job = one(docs, "Job", "saw-rhdh-keycloak-client")["spec"]["template"]["spec"]
    task = next(s for s in one(docs, "Task", "saw-workspace")["spec"]["steps"] if s["name"] == "run")
    return {
        "node": {e["name"]: e["value"] for e in backstage["spec"]["application"]["extraEnvs"]["envs"]},
        "patch": (backstage["spec"].get("deployment") or {}).get("patch"),
        "proxy": [ep.get("secure") for ep in config["proxy"]["endpoints"].values() if ep["target"].startswith("https")],
        "kubernetes": config["kubernetes"]["clusterLocatorMethods"][0]["clusters"][0],
        "generator": generator, "job": job, "task": _envs(task)}


@pytest.mark.ci_external
def test_tls_is_verified_everywhere_by_default(docs):
    s = tls_settings(docs)
    assert "NODE_TLS_REJECT_UNAUTHORIZED" not in s["node"]
    assert s["node"]["NODE_EXTRA_CA_CERTS"] == "/opt/saw-ca/ca-bundle.crt"
    pod = s["patch"]["spec"]["template"]["spec"]
    assert [c["name"] for c in pod["initContainers"]] == ["saw-ca-bundle", "saw-oidc-discovery"]
    gate = pod["initContainers"][1]
    assert gate["command"][2] == "https://openshell-keycloak-ingress-saw-keycloak.apps.example.com/realms/openshell"
    assert gate["command"][3] == "/opt/saw-ca/ca-bundle.crt"
    assert {v["name"] for v in gate["volumeMounts"]} == {"saw-ca", "saw-ca-sources"}
    assert all(v["readOnly"] for v in gate["volumeMounts"])
    assert gate["securityContext"]["allowPrivilegeEscalation"] is False
    assert pod["containers"][0]["name"] == "backstage-backend"
    assert {"name": "saw-ca", "mountPath": "/opt/saw-ca", "readOnly": True} in pod["containers"][0]["volumeMounts"]
    assert s["proxy"] == [True, True]
    assert s["kubernetes"]["skipTLSVerify"] is False
    assert s["kubernetes"]["caFile"] == "/opt/saw-ca/ca-bundle.crt"
    gen_env = _envs(s["generator"]["containers"][0])
    assert gen_env["KEYCLOAK_SKIP_VERIFY"] == "false" and gen_env["KEYCLOAK_CA_FILE"] == "/opt/saw-ca/ca-bundle.crt"
    assert [c["name"] for c in s["generator"]["initContainers"]] == ["saw-ca-bundle"]
    job_env = _envs(s["job"]["containers"][0])
    assert job_env["INSECURE"] == "false" and job_env["CA_FILE"] == "/opt/saw-ca/ca-bundle.crt"
    assert [c["name"] for c in s["job"]["initContainers"]] == ["saw-ca-bundle"]
    assert s["task"]["VAULT_SKIP_VERIFY"] == "false"
    assert s["task"]["VAULT_CACERT"].endswith("/service-ca.crt")


@pytest.mark.ci_external
def test_one_switch_turns_verification_off(docs):
    s = tls_settings(render("--set", "tls.insecureSkipVerify=true"))
    assert s["node"]["NODE_TLS_REJECT_UNAUTHORIZED"] == "0"
    tpl = s["patch"]["spec"]["template"]
    assert "spec" not in tpl and len(tpl["metadata"]["annotations"]["saw.redhat.com/portal-templates"]) == 64
    assert s["proxy"] == [False, False]
    assert s["kubernetes"]["skipTLSVerify"] is True and "caFile" not in s["kubernetes"]
    assert _envs(s["generator"]["containers"][0])["KEYCLOAK_SKIP_VERIFY"] == "true"
    assert _envs(s["job"]["containers"][0])["INSECURE"] == "true"
    assert s["task"]["VAULT_SKIP_VERIFY"] == "true"


@pytest.mark.ci_external
def test_the_ca_bundle_gets_the_api_ca_without_a_service_account_mount(docs):
    # The RHDH operator's pod has no service account mount: the init
    # container gets the token and the API and service CAs projected.
    s = tls_settings(docs)
    for pod in (s["patch"]["spec"]["template"]["spec"], s["generator"], s["job"]):
        init = pod["initContainers"][0]
        assert _envs(init)["SA_DIR"] == "/opt/saw-ca-sa"
        assert {"name": "saw-ca-sa", "mountPath": "/opt/saw-ca-sa", "readOnly": True} in init["volumeMounts"]
        vol = next(v for v in pod["volumes"] if v["name"] == "saw-ca-sa")["projected"]["sources"]
        assert vol[0]["serviceAccountToken"]["path"] == "token"
        assert vol[1]["configMap"] == {"name": "kube-root-ca.crt", "items": [{"key": "ca.crt", "path": "ca.crt"}]}
        assert vol[2]["configMap"]["name"] == "openshift-service-ca.crt"
        # Only the init container sees the token.
        assert all(m["name"] != "saw-ca-sa" for c in pod["containers"] for m in c.get("volumeMounts", []))


@pytest.mark.ci_external
def test_the_ca_bundle_sources_are_in_each_namespace(docs):
    for ns in ("rhdh", "saw-portal"):
        sources = [d for d in docs if d["kind"] == "ConfigMap" and d["metadata"]["name"] == "saw-ca-sources"
                   and d["metadata"]["namespace"] == ns]
        assert len(sources) == 1 and "ca-bundle.py" in sources[0]["data"]
        trusted = [d for d in docs if d["kind"] == "ConfigMap" and d["metadata"]["name"] == "saw-trusted-ca"
                   and d["metadata"]["namespace"] == ns]
        assert trusted[0]["metadata"]["labels"]["config.openshift.io/inject-trusted-cabundle"] == "true"
    binding = one(docs, "RoleBinding", "saw-portal-ingress-ca")
    assert binding["metadata"]["namespace"] == "openshift-config-managed"
    assert {s["name"] for s in binding["subjects"]} == {"system:serviceaccounts:rhdh",
                                                        "system:serviceaccounts:saw-portal"}
    role = one(docs, "Role", "saw-portal-ingress-ca")
    assert role["rules"] == [{"apiGroups": [""], "resources": ["configmaps"],
                              "resourceNames": ["default-ingress-cert"], "verbs": ["get"]}]


@pytest.mark.ci_external
def test_extra_cas_reach_the_bundle(tmp_path):
    pem = "-----BEGIN CERTIFICATE-----\nMIIB\n-----END CERTIFICATE-----"
    values = tmp_path / "v.yaml"
    values.write_text(yaml.safe_dump({"tls": {"extraCaBundle": pem}}))
    docs = render("-f", str(values))
    sources = next(d for d in docs if d["metadata"]["name"] == "saw-ca-sources")
    assert sources["data"]["extra-ca.crt"].strip() == pem


@pytest.mark.ci_external
def test_tekton_resources_compare_with_their_webhook_defaults(docs):
    """Tekton's admission webhook fills in defaults, so a plain diff never
    matches: the app stayed OutOfSync after every successful sync and the
    pattern install's health check never passed (fresh cluster)."""
    tekton = [d for d in docs if d.get("apiVersion", "").startswith("tekton.dev/")
              and d["kind"] in ("Task", "Pipeline")]
    assert {d["kind"] for d in tekton} == {"Task", "Pipeline"}
    for d in tekton:
        options = d["metadata"]["annotations"]["argocd.argoproj.io/compare-options"]
        assert set(options.split(",")) == {"ServerSideDiff=true", "IncludeMutationWebhook=true"}, \
            d["metadata"]["name"]


@pytest.mark.ci_external
@pytest.mark.parametrize("portal_override", [False, True])
def test_portal_workspaces_inherit_the_shared_proxy_image_pin(tmp_path, portal_override):
    shared = "registry.example.test/proxy@sha256:" + "a" * 64
    explicit = "registry.example.test/proxy@sha256:" + "b" * 64
    values = {"users": [{"name": "git-listed-user"}], "defaults": {
        "openshellSaw": {"credentialProxy": {"image": shared}, "vm": {"memory": "12Gi"}}}}
    if portal_override:
        values["sawUsers"] = {"defaults": {"openshellSaw": {"credentialProxy": {"image": explicit}}}}
    path = tmp_path / "shared-users.yaml"
    path.write_text(yaml.safe_dump(values))
    result = generator_defaults(render("-f", str(path)))
    machine = result["defaults"]["openshellSaw"]
    assert machine["credentialProxy"]["image"] == (explicit if portal_override else shared)
    assert machine["vm"]["memory"] == "12Gi"
    assert "users" not in result, "the portal generates its own single-user list"
    pattern = yaml.safe_load((ROOT / "values-prod.yaml").read_text())
    for app_name in ["saw-users", "openshell-rhdh"]:
        assert "/overrides/saw-users.yaml" in pattern["clusterGroup"]["applications"][app_name]["extraValueFiles"]


@pytest.mark.ci_external
@pytest.mark.parametrize("enabled", [False, "false", True])
def test_portal_workspaces_inherit_shared_credential_mode(tmp_path, enabled):
    path = tmp_path / "shared-credential-mode.yaml"
    path.write_text(yaml.safe_dump({"defaults": {"openshellSaw": {
        "credentialProxy": {"enabled": enabled}}}}))
    result = generator_defaults(render("-f", str(path)))
    assert result["defaults"]["openshellSaw"]["credentialProxy"]["enabled"] == enabled


@pytest.mark.ci_external
@pytest.mark.parametrize("modes", [["vm"], ["vm", "container"], ["vm", "kata"]])
def test_operator_mode_policy_reaches_both_forms_and_server(modes):
    docs = render("--set-json", f"portal.deploymentModes={json.dumps(modes)}",
                  "--set-json", 'portal.admins=["admin"]')
    templates = one(docs, "ConfigMap", "saw-rhdh-templates")["data"]
    for name in ("create-workspace.yaml", "create-workspace-for-user.yaml"):
        form = yaml.safe_load(templates[name])
        field = form["spec"]["parameters"][-1]["properties"]["deploymentMode"]
        # An operator allowlist alone does not make a container profile usable.
        assert field["enum"] == ["vm"] and field["default"] == "vm"
        request = form["spec"]["steps"][0]["input"]["body"]["stringData"]
        assert request["deploymentMode"] == "${{ parameters.deploymentMode }}"
        assert "runtimeClassName" not in str(form)
    task = one(docs, "Task", "saw-workspace")
    step = next(s for s in task["spec"]["steps"] if s["name"] == "run")
    dep = one(docs, "Deployment", "saw-workspaces-generator")
    for container in [step, dep["spec"]["template"]["spec"]["containers"][0]]:
        env = {e["name"]: e.get("value") for e in container["env"]}
        assert json.loads(env["SAW_DEPLOYMENT_MODES"]) == modes


@pytest.mark.ci_external
@pytest.mark.parametrize("modes", [[], ["container"], ["vm", "vm"], ["vm", "confidential"], ["vm", "kata", "kata"],
                                  ["vm", "bogus"], ["vm", {}], "vm"])
def test_invalid_operator_mode_policy_rejects_chart(modes):
    result = run_helm([HELM, "template", "openshell-rhdh", str(CHART), "-n", "rhdh",
                       "--set-json", f"portal.deploymentModes={json.dumps(modes)}"],
                      capture_output=True, text=True)
    assert result.returncode != 0
    assert "portal.deploymentModes" in result.stderr
    assert not result.stdout.strip()


def _deployment_profiles(form):
    step = form["spec"]["parameters"][-1]
    assert "profile" not in step["properties"], "a broad base enum would undo UI filtering"
    return step, {branch["properties"]["deploymentMode"]["enum"][0]:
                  branch["properties"]["profile"]
                  for branch in step["dependencies"]["deploymentMode"]["oneOf"]}


@pytest.mark.ci_external
def test_container_choices_are_approved_catalog_profiles_in_both_forms():
    sites = {
        "alice": {"subject": "11111111-1111-1111-1111-111111111111",
                  "automaticEnrollment": {"approvedProfiles": {"custom-inference": "a" * 64,
                                                               "not-in-catalog": "b" * 64}}},
        "bob": {"subject": "22222222-2222-2222-2222-222222222222",
                "automaticEnrollment": {"approvedProfiles": {"data-science": "c" * 64}}},
        "unregistered": {"automaticEnrollment": {"approvedProfiles": {"ci-nvidia": "d" * 64}}},
    }
    docs = render("--set-json", 'portal.deploymentModes=["vm","container"]',
                  "--set-json", 'portal.admins=["admin"]',
                  "--set-json", "portal.containerSites=" + json.dumps(sites))
    templates = one(docs, "ConfigMap", "saw-rhdh-templates")["data"]
    generated = yaml.safe_load((CHART / "files/create-workspace.yaml").read_text())
    original = generated["spec"]["parameters"][-1]
    for name in ("create-workspace.yaml", "create-workspace-for-user.yaml"):
        step, fields = _deployment_profiles(yaml.safe_load(templates[name]))
        assert fields["container"]["enum"] == ["custom-inference", "data-science"]
        assert fields["container"]["default"] == "custom-inference"
        assert "your account" in fields["container"]["description"]
        assert fields["vm"]["enum"] == [p for p in original["properties"]["profile"]["enum"]
                                         if p != "audited-openclaw"]
        assert fields["vm"]["default"] == original["properties"]["profile"]["default"]
        # Credential widgets still come from the single generated BOM form.
        assert step["dependencies"]["profile"] == original["dependencies"]["profile"]
        for field in fields.values():
            assert len(field["enum"]) == len(field["enumNames"])
            assert all(label.startswith(profile + ":")
                       for profile, label in zip(field["enum"], field["enumNames"]))


@pytest.mark.ci_external
@pytest.mark.parametrize("mode", ["container", "kata"])
# Pattern parameters can arrive as strings; enrollment accepts both spellings.
@pytest.mark.parametrize("auto_approve", [True, "true"])
def test_inline_auto_enrollment_exposes_catalog_profiles(mode, auto_approve):
    site = {"subject": "11111111-1111-1111-1111-111111111111",
            "automaticEnrollment": {"autoApprove": auto_approve}}
    if mode == "kata":
        site["kataRuntimeClass"] = {"name": "saw-kata", "uid": site["subject"], "sha256": "a" * 64}
    docs = render("--set-json", "portal.deploymentModes=" + json.dumps(["vm", mode]),
                  "--set-json", "portal.containerSites=" + json.dumps({"alice": site}))
    form = yaml.safe_load(one(docs, "ConfigMap", "saw-rhdh-templates")["data"]["create-workspace.yaml"])
    step, profiles = _deployment_profiles(form)
    assert step["properties"]["deploymentMode"]["enum"] == ["vm", mode]
    assert profiles[mode]["enum"] == profiles["vm"]["enum"]


@pytest.mark.ci_external
def test_secret_backed_site_approvals_feed_runtime_and_kata_form():
    docs = render("--set-string", "portal.containerSitesSecretName=site-approvals",
                  "--set-json", 'portal.admins=["admin"]')
    secret_ref = {"secretKeyRef": {"name": "site-approvals", "key": "container-sites.json"}}

    task = one(docs, "Task", "saw-workspace")
    task_step = next(s for s in task["spec"]["steps"] if s["name"] == "run")
    generator = one(docs, "Deployment", "saw-workspaces-generator")
    generator_container = generator["spec"]["template"]["spec"]["containers"][0]
    for container in (task_step, generator_container):
        env = {entry["name"]: entry for entry in container["env"]}
        assert env["SAW_CONTAINER_SITES"]["valueFrom"] == secret_ref
        assert "value" not in env["SAW_CONTAINER_SITES"]
    assert any(volume["name"] == "owner-directory" for volume in task["spec"]["volumes"])

    templates = one(docs, "ConfigMap", "saw-rhdh-templates")["data"]
    for name in ("create-workspace.yaml", "create-workspace-for-user.yaml"):
        form = yaml.safe_load(templates[name])
        step, profiles = _deployment_profiles(form)
        assert step["properties"]["deploymentMode"]["enum"] == ["vm", "kata"]
        assert "data-science" in profiles["kata"]["enum"]
        assert profiles["kata"]["default"] in profiles["kata"]["enum"]


@pytest.mark.ci_external
def test_kata_preflight_read_access_includes_the_rhdh_generator():
    docs = render("--set-json", 'portal.deploymentModes=["vm","kata"]')
    role = one(docs, "ClusterRole", "saw-portal-kata-preflight")
    runtime_rule = next(rule for rule in role["rules"]
                        if rule.get("apiGroups") == ["node.k8s.io"]
                        and rule.get("resources") == ["runtimeclasses"])
    assert runtime_rule["verbs"] == ["get"]
    admission_rule = next(rule for rule in role["rules"]
                          if rule.get("apiGroups") == ["admissionregistration.k8s.io"]
                          and set(rule.get("resources", [])) == {
                              "validatingadmissionpolicies",
                              "validatingadmissionpolicybindings",
                          })
    assert admission_rule["verbs"] == ["get"]

    binding = one(docs, "ClusterRoleBinding", "saw-portal-kata-preflight")
    subjects = {(subject["kind"], subject["name"], subject["namespace"])
                for subject in binding["subjects"]}
    assert subjects == {
        ("ServiceAccount", "saw-portal-provisioner", "saw-portal"),
        ("ServiceAccount", "saw-workspaces-generator", "saw-portal"),
    }
    olm = one(docs, "Role", "saw-portal-osc-preflight")
    assert olm["metadata"]["namespace"] == "openshift-sandboxed-containers-operator"
    assert olm["rules"] == [{"apiGroups": ["operators.coreos.com"],
                             "resources": ["subscriptions", "clusterserviceversions"], "verbs": ["list"]}]
    olm_binding = one(docs, "RoleBinding", "saw-portal-osc-preflight")
    assert olm_binding["subjects"] == binding["subjects"]


@pytest.mark.ci_external
def test_site_approval_values_cannot_mix_inline_data_and_secret_reference():
    result = run_helm([HELM, "template", "openshell-rhdh", str(CHART), "-n", "rhdh",
                       "--set-json", 'portal.containerSites={"alice":{"subject":"11111111-1111-1111-1111-111111111111"}}',
                       "--set-string", "portal.containerSitesSecretName=site-approvals"],
                      capture_output=True, text=True)
    assert result.returncode != 0
    assert "set only one of portal.containerSites and portal.containerSitesSecretName" in result.stderr


@pytest.mark.ci_external
@pytest.mark.parametrize("automatic,expected", [
    ({"profileSHA256": "a" * 64}, []),
    ({"profileSHA256": "a" * 64, "approvedProfiles": {}}, []),
    ({"approvedProfiles": {"custom-inference": ""}}, []),
    ({"approvedProfiles": {"not-in-catalog": "a" * 64}}, []),
])
def test_container_choice_requires_known_reviewed_profile(automatic, expected):
    sites = {"alice": {"subject": "11111111-1111-1111-1111-111111111111",
                       "automaticEnrollment": automatic}}
    docs = render("--set-json", 'portal.deploymentModes=["vm","container"]',
                  "--set-json", "portal.containerSites=" + json.dumps(sites))
    form = yaml.safe_load(one(docs, "ConfigMap", "saw-rhdh-templates")["data"]["create-workspace.yaml"])
    step, fields = _deployment_profiles(form)
    if expected:
        assert fields["container"]["enum"] == expected
        assert "container" in step["properties"]["deploymentMode"]["enum"]
    else:
        assert "container" not in fields
        assert "container" not in step["properties"]["deploymentMode"]["enum"]


@pytest.mark.ci_external
def test_rhdh_identity_bootstrap_can_repair_unhealthy_consumers(docs):
    cm = one(docs, "ConfigMap", "saw-rhdh-keycloak-client")
    assert cm["data"]["saw_keycloak_admin.py"] == (CHART / "files/saw_keycloak_admin.py").read_text()
    job = one(docs, "Job", "saw-rhdh-keycloak-client")
    # A 401 makes the AppSet unhealthy; PostSync would prevent the bootstrap
    # that repairs it from running. PreSync would miss first-install inputs.
    assert job["metadata"]["annotations"]["argocd.argoproj.io/hook"] == "Sync"
    def wave(resource):
        return int(resource["metadata"].get("annotations", {}).get("argocd.argoproj.io/sync-wave", "0"))

    secret = one(docs, "ExternalSecret", "rhdh-oidc")
    dependencies = [cm, one(docs, "ServiceAccount", "saw-rhdh-keycloak"), secret,
                    one(docs, "Role", "saw-rhdh-keycloak-admin"),
                    one(docs, "RoleBinding", "saw-rhdh-keycloak-admin"),
                    one(docs, "Role", "saw-portal-ingress-ca"),
                    one(docs, "RoleBinding", "saw-portal-ingress-ca")]
    dependencies.extend(r for r in docs if r["kind"] == "ConfigMap"
                        and r["metadata"]["name"] in ("saw-ca-sources", "saw-trusted-ca")
                        and r["metadata"]["namespace"] == job["metadata"]["namespace"])
    for resource in dependencies:
        assert not resource["metadata"].get("annotations", {}).get("argocd.argoproj.io/hook")
        assert wave(resource) < wave(job)
    consumers = [r for r in docs if r["kind"] in ("Backstage", "ApplicationSet")]
    assert {r["kind"] for r in consumers} == {"Backstage", "ApplicationSet"}
    assert all(wave(job) < wave(r) for r in consumers)
    client = job["spec"]["template"]["spec"]["containers"][0]
    ref = next(e["valueFrom"]["secretKeyRef"] for e in client["env"] if e["name"] == "CLIENT_SECRET")
    assert ref == {"name": secret["spec"]["target"]["name"], "key": "AUTH_OIDC_CLIENT_SECRET"}
    assert 0 < job["spec"]["activeDeadlineSeconds"] <= 900
    assert any(v.get("configMap", {}).get("name") == cm["metadata"]["name"]
               for v in job["spec"]["template"]["spec"]["volumes"])


@pytest.mark.parametrize("modes,minutes,task_minutes,pipeline", [
    ("{vm}", 60, 12, "1h30m"), ("{vm,container}", 1, 12, "1h30m0s"),
    ("{vm,container}", 30, 32, "1h40m0s"), ("{vm,container}", 60, 62, "2h40m0s"),
])
def test_container_enrollment_budget_reaches_task_form_and_pipeline(modes, minutes, task_minutes, pipeline):
    docs = render("--set", f"portal.deploymentModes={modes}", "--set", f"portal.sandboxReadyTimeoutMinutes={minutes}")
    tasks = one(docs, "Pipeline", "saw-workspace-create")["spec"]["tasks"]
    task = next(t for t in tasks if t["name"] == "vm")
    assert task["timeout"] == (f"{task_minutes}m0s" if task_minutes < 60 else "1h2m0s")
    assert next(p["value"] for p in task["params"] if p["name"] == "timeout") == "600"
    cm = one(docs, "ConfigMap", "saw-rhdh-templates")
    for name in ("create-workspace.yaml", "create-workspace-for-user.yaml"):
        if name not in cm["data"]:
            continue
        steps = {s["id"]: s for s in yaml.safe_load(cm["data"][name])["spec"]["steps"]}
        assert len(steps["task-vm"]["each"]) == 3 * task_minutes
        assert steps["run"]["input"]["body"]["spec"]["timeouts"]["pipeline"] == pipeline


def test_portal_allows_cold_plugin_and_backend_startup(docs):
    spec = one(docs, "Backstage", "developer-hub")["spec"]["deployment"]["patch"]["spec"]
    assert spec["progressDeadlineSeconds"] == 1800
    backend = next(c for c in spec["template"]["spec"]["containers"] if c["name"] == "backstage-backend")
    assert backend["startupProbe"] == {"failureThreshold": 15}


@pytest.mark.ci_external
def test_kata_forms_offer_only_profiles_approved_for_that_placement():
    uid = "11111111-1111-1111-1111-111111111111"
    sites = {
        "alice": {"subject": uid, "automaticEnrollment": {"approvedProfiles": {"custom-inference": "1"*64}}},
        "bob": {"subject": "22222222-2222-2222-2222-222222222222",
                "kataRuntimeClass": {"name": "site-kata", "uid": uid, "sha256": "2"*64},
                "automaticEnrollment": {"approvedProfiles": {"data-science": "3"*64}}},
    }
    docs = render("--set-json", 'portal.deploymentModes=["vm","container","kata"]',
                  "--set-json", 'portal.admins=["admin"]', "--set-json", "portal.containerSites="+json.dumps(sites))
    templates = one(docs, "ConfigMap", "saw-rhdh-templates")["data"]
    for name in ("create-workspace.yaml", "create-workspace-for-user.yaml"):
        step, fields = _deployment_profiles(yaml.safe_load(templates[name]))
        assert step["properties"]["deploymentMode"]["enumNames"] == ["Virtual machine", "Container", "Kata"]
        assert fields["container"]["enum"] == ["custom-inference"]
        assert fields["kata"]["enum"] == ["data-science"]
        assert "site-kata" not in templates[name]
