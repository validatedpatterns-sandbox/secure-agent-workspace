"""charts/saw-kata: the KataConfig is opt-in and never selects control-plane nodes."""
from pathlib import Path
import subprocess

import yaml

ROOT = Path(__file__).resolve().parents[2]
CHART = ROOT / "charts/saw-kata"


def render(*args):
    result = subprocess.run(["helm", "template", "saw-kata", str(CHART), *args], capture_output=True, text=True)
    return result, [d for d in yaml.safe_load_all(result.stdout or "") if d]


def test_off_by_default():
    result, docs = render()
    assert result.returncode == 0, result.stderr
    assert docs == []


def test_string_values_from_the_global_switch():
    # values-prod.yaml forwards global.kata.enabled as a string.
    _, docs = render("--set-string", "enabled=false")
    assert docs == []
    _, docs = render("--set-string", "enabled=true")
    assert {d["kind"] for d in docs} == {"KataConfig", "RuntimeClass"}
    # Any other string is refused by the schema rather than read as "on".
    result, _ = render("--set-string", "enabled=yes")
    assert result.returncode != 0


def test_install_hold_defers_kata_and_confidential_machine_configs():
    flags = ("--set-string", "enabled=true", "--set", "global.confidential.enabled=true",
             "--set-string", "global.confidential.hardware=intel-tdx")
    for hold in ("true", "false"):
        result, docs = render(*flags, "--set-string", f"installDeferred={hold}")
        assert result.returncode == 0, result.stderr
        changes = {"KataConfig", "RuntimeClass", "MachineConfig"} & {doc["kind"] for doc in docs}
        assert changes == (set() if hold == "true" else {"KataConfig", "RuntimeClass", "MachineConfig"})


def test_enabled_selects_plain_workers_only():
    result, docs = render("--set", "enabled=true")
    assert result.returncode == 0, result.stderr
    config, = [d for d in docs if d["kind"] == "KataConfig"]
    assert config["kind"] == "KataConfig" and config["spec"]["enablePeerPods"] is False
    # Eligibility needs NFD labels; without NFD an enabled check blocks the install.
    assert config["spec"]["checkNodeEligibility"] is False
    _, (checked, _runtime) = render("--set", "enabled=true", "--set", "checkNodeEligibility=true")
    assert checked["spec"]["checkNodeEligibility"] is True
    expressions = config["spec"]["kataConfigPoolSelector"]["matchExpressions"]
    assert {"key": "node-role.kubernetes.io/control-plane", "operator": "DoesNotExist"} in expressions
    assert {"key": "node-role.kubernetes.io/master", "operator": "DoesNotExist"} in expressions


def test_enabled_ships_an_attachable_copy_of_the_operator_class():
    result, docs = render("--set", "enabled=true")
    runtime, = [d for d in docs if d["kind"] == "RuntimeClass"]
    assert runtime["metadata"]["name"] == "saw-kata"
    # OpenShell refuses a class without this label; nobody labels it by hand.
    assert runtime["metadata"]["labels"] == {"openshell.ai/sandbox-attachable": "true"}
    assert runtime["handler"] == "kata"
    assert runtime["overhead"] == {"podFixed": {"cpu": "250m", "memory": "350Mi"}}
    assert runtime["scheduling"] == {"nodeSelector": {"node-role.kubernetes.io/kata-oc": ""}}


def test_the_class_must_stay_kata_and_placed():
    for override in (["--set", "runtimeClass.handler=runc"], ["--set-json", "runtimeClass.nodeSelector=null"]):
        result, _ = render("--set", "enabled=true", *override)
        assert result.returncode != 0


def test_an_empty_selector_is_refused():
    result, _ = render("--set", "enabled=true", "--set-json", "poolSelector=null")
    assert result.returncode != 0


def test_the_pattern_installs_the_operator_and_leaves_the_pool_off():
    values = yaml.safe_load((ROOT / "values-prod.yaml").read_text())["clusterGroup"]
    assert values["subscriptions"]["sandboxed-containers"]["name"] == "sandboxed-containers-operator"
    namespace = values["namespaces"]["openshift-sandboxed-containers-operator"]
    assert namespace["targetNamespaces"] == ["openshift-sandboxed-containers-operator"]
    app = values["applications"]["saw-kata"]
    assert app["path"] == "charts/saw-kata"
    # Enabling reboots nodes: a per-cluster choice (make kata-enable), never
    # the shared default. The only switch is global.kata.enabled, off.
    enabled = [o for o in app.get("overrides", []) if o["name"] == "enabled"]
    assert enabled == [{"name": "enabled", "value": "{{ .Values.global.kata.enabled }}", "forceString": True}]
    hold = [o for o in app.get("overrides", []) if o["name"] == "installDeferred"]
    assert hold == [{"name": "installDeferred", "value": "{{ .Values.global.kata.installDeferred | default false }}",
                     "forceString": True}]
    global_values = yaml.safe_load((ROOT / "values-global.yaml").read_text())["global"]
    assert global_values["kata"]["enabled"] is False


def test_single_node_example_selects_the_master_only():
    # overrides/kata-single-node.example.yaml: the operator installs Kata on a
    # single node's master pool; saw-kata must select that node, not kata-oc.
    result, docs = render("--set-string", "enabled=true",
                          "-f", str(ROOT / "overrides/kata-single-node.example.yaml"))
    assert result.returncode == 0, result.stderr
    runtime, = [d for d in docs if d["kind"] == "RuntimeClass"]
    assert runtime["scheduling"]["nodeSelector"] == {"node-role.kubernetes.io/master": ""}
    assert runtime["handler"] == "kata"
    assert runtime["metadata"]["labels"]["openshell.ai/sandbox-attachable"] == "true"
