"""scripts/kata_enable.py: sets only global.kata.enabled on the Pattern."""
import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("kata_enable", ROOT / "scripts/kata_enable.py")
kata_enable = importlib.util.module_from_spec(spec)
spec.loader.exec_module(kata_enable)


def pattern(params=None):
    spec = {} if params is None else {"extraParameters": params}
    return {"metadata": {"uid": "u-1"}, "spec": spec}


def test_adds_the_key_and_keeps_other_parameters():
    other = {"name": "global.governance.engine", "value": "apf"}
    patch = kata_enable.edits(pattern([other]), "true")
    assert patch == [
        {"op": "test", "path": "/metadata/uid", "value": "u-1"},
        {"op": "add", "path": "/spec/extraParameters/-",
         "value": {"name": "global.kata.enabled", "value": "true"}},
    ]


def test_creates_the_list_when_the_pattern_has_none():
    patch = kata_enable.edits(pattern(), "true")
    assert {"op": "add", "path": "/spec/extraParameters", "value": []} in patch
    assert patch[-1]["value"] == {"name": "global.kata.enabled", "value": "true"}


def test_replaces_an_existing_value_in_place():
    params = [{"name": "a", "value": "1"}, {"name": "global.kata.enabled", "value": "false"}]
    patch = kata_enable.edits(pattern(params), "true")
    assert patch[-1] == {"op": "replace", "path": "/spec/extraParameters/1/value", "value": "true"}


def test_no_change_when_already_set():
    assert kata_enable.edits(pattern([{"name": "global.kata.enabled", "value": "true"}]), "true") == []


def test_refuses_a_duplicated_key():
    params = [{"name": "global.kata.enabled", "value": "true"}] * 2
    with pytest.raises(RuntimeError):
        kata_enable.edits(pattern(params), "false")


def test_probes_the_same_workers_the_chart_selects():
    import yaml
    values = yaml.safe_load((ROOT / "charts/saw-kata/values.yaml").read_text())
    expected = []
    for e in values["poolSelector"]["matchExpressions"]:
        expected.append(e["key"] if e["operator"] == "Exists" else "!" + e["key"])
    assert kata_enable.WORKERS.split(",") == expected


def test_workers_without_kvm_stop_before_any_change(monkeypatch, capsys):
    calls = []
    def oc(*args, body=None):
        calls.append(args)
        if args[:2] == ("whoami", "--show-server"):
            return "https://api.example:6443\n"
        if args[0] == "get":
            return '{"metadata": {"uid": "u-1"}, "spec": {}}'
        if args[0] == "patch" and "--dry-run=server" in args:
            return ""
        raise AssertionError(f"unexpected oc call {args}")
    monkeypatch.setattr(kata_enable, "oc", oc)
    monkeypatch.setattr(kata_enable.subprocess, "run", lambda *a, **k: type("R", (), {"returncode": 0})())
    def no_kvm(server):
        assert server == "https://api.example:6443"
        raise SystemExit("Kata can't run on these workers: worker-1: missing-KVM")
    monkeypatch.setattr(kata_enable, "kvm_workers", no_kvm)
    monkeypatch.setattr(kata_enable.sys, "argv", ["kata_enable.py", "--yes"])
    with pytest.raises(SystemExit, match="missing-KVM"):
        kata_enable.main()
    assert all("--dry-run=server" in c for c in calls if c[0] == "patch")


def test_pattern_admission_denial_stops_before_worker_checks(monkeypatch):
    denial = ("Error from server (Forbidden): ValidatingAdmissionPolicy 'patterns-cr-creation' "
              "denied request: Pattern resources can only be managed by cluster administrators")

    def oc(*args, body=None):
        if args[:2] == ("get", kata_enable.PATTERNS):
            return '{"metadata": {"uid": "u-1"}, "spec": {}}'
        if args[0] == "patch" and "--dry-run=server" in args:
            raise RuntimeError(denial)
        pytest.fail(f"unexpected oc call after admission denial: {args}")

    monkeypatch.setattr(kata_enable, "oc", oc)
    monkeypatch.setattr(kata_enable, "kvm_workers", lambda server: pytest.fail("probed workers"))
    monkeypatch.setattr(kata_enable.sys, "argv", ["kata_enable.py", "--yes"])
    with pytest.raises(SystemExit, match="oc auth whoami") as exc:
        kata_enable.main()
    assert denial in str(exc.value)


def test_authorized_pattern_update_applies_after_confirmation(monkeypatch):
    changes = []

    def oc(*args, body=None):
        if args[:2] == ("get", kata_enable.PATTERNS):
            return '{"metadata": {"uid": "u-1"}, "spec": {}}'
        if args[:2] == ("whoami", "--show-server"):
            return "https://api.example:6443\n"
        if args[:2] == ("get", "nodes"):
            return '{"items": [{"metadata": {"name": "worker-1"}}]}'
        if args[0] == "patch":
            changes.append(("--dry-run=server" in args, body))
            return ""
        pytest.fail(f"unexpected oc call: {args}")

    def confirm(enable, server, nodes):
        assert not enable and server == "https://api.example:6443" and nodes == ["worker-1"]
        assert changes == [(True, kata_enable.edits(pattern(), "false"))]
        return True

    monkeypatch.setattr(kata_enable, "oc", oc)
    monkeypatch.setattr(kata_enable, "confirm", confirm)
    monkeypatch.setattr(kata_enable.sys, "argv", ["kata_enable.py", "--disable"])
    kata_enable.main()
    patch = kata_enable.edits(pattern(), "false")
    assert changes == [(True, patch), (False, patch)]


def test_a_degraded_mco_is_reported():
    degraded = {"status": {"conditions": [
        {"type": "Available", "status": "True"},
        {"type": "Degraded", "status": "True", "message": "controllerconfig is not completed"}]}}
    assert kata_enable.mco_problem(degraded) == "controllerconfig is not completed"
    assert kata_enable.mco_problem({"status": {"conditions": [{"type": "Degraded", "status": "False"}]}}) is None


def kataconfig(total, ready, installing, waiting=None):
    status = {"kataNodes": {"nodeCount": total, "readyNodeCount": ready},
              "conditions": [{"type": "InProgress", "status": "True" if installing else "False"}]}
    if waiting is not None:
        status["waitingForMcoToStart"] = waiting
    return {"status": status}


def test_kata_state():
    assert kata_enable.kata_state(None) is None
    assert kata_enable.kata_state(kataconfig(0, 0, True, waiting=True))[:2] == (False, False)
    assert kata_enable.kata_state(kataconfig(3, 1, True))[:2] == (True, False)
    assert kata_enable.kata_state(kataconfig(3, 3, False))[:2] == (True, True)


def test_wait_for_start_warns_when_the_mco_never_starts(monkeypatch):
    clock = [0]
    def get_json(kind, name):
        if kind == "kataconfig":
            return kataconfig(0, 0, True, waiting=True)
        return {"status": {"conditions": [{"type": "Degraded", "status": "True", "message": "rhel-10 stream"}]}}
    monkeypatch.setattr(kata_enable, "get_json", get_json)
    def sleep(seconds): clock[0] += seconds
    warning = kata_enable.wait_for_start(timeout=30, sleep=sleep, monotonic=lambda: clock[0])
    assert "Machine Config Operator has not started" in warning and "rhel-10 stream" in warning


def test_wait_for_start_returns_once_nodes_are_selected(monkeypatch):
    states = iter([None, kataconfig(0, 0, True, waiting=True), kataconfig(3, 0, True, waiting=False)])
    monkeypatch.setattr(kata_enable, "get_json", lambda kind, name: next(states))
    assert kata_enable.wait_for_start(timeout=300, sleep=lambda s: None, monotonic=lambda: 0) is None


def test_enable_refuses_when_the_mco_is_degraded(monkeypatch):
    calls = []
    def oc(*args, body=None):
        calls.append(args)
        if args[:2] == ("whoami", "--show-server"):
            return "https://api.example:6443\n"
        if args[:2] == ("get", kata_enable.PATTERNS):
            return '{"metadata": {"uid": "u-1"}, "spec": {}}'
        if args[:3] == ("get", "clusteroperator", "machine-config"):
            return '{"status": {"conditions": [{"type": "Degraded", "status": "True", "message": "stuck"}]}}'
        if args[0] == "patch" and "--dry-run=server" in args:
            return ""
        raise AssertionError(f"unexpected oc call {args}")
    monkeypatch.setattr(kata_enable, "oc", oc)
    monkeypatch.setattr(kata_enable.subprocess, "run", lambda *a, **k: type("R", (), {"returncode": 0})())
    monkeypatch.setattr(kata_enable, "kvm_workers", lambda server: pytest.fail("probed workers"))
    monkeypatch.setattr(kata_enable.sys, "argv", ["kata_enable.py", "--yes"])
    with pytest.raises(SystemExit, match="Machine Config Operator is degraded"):
        kata_enable.main()
    assert all("--dry-run=server" in c for c in calls if c[0] == "patch")


def test_single_node_uses_the_named_node(monkeypatch):
    calls = []
    class Check:
        @staticmethod
        def check(server, selector, *, single_node=None):
            calls.append((server, selector, single_node))
            return [single_node]
    monkeypatch.setenv("KATA_SINGLE_NODE", "sno-1")
    monkeypatch.setattr(kata_enable.importlib.util, "module_from_spec", lambda spec: Check)
    monkeypatch.setattr(kata_enable.importlib.util, "spec_from_file_location",
                        lambda name, path: type("S", (), {"loader": type("L", (), {"exec_module": staticmethod(lambda m: None)})})())
    assert kata_enable.kvm_workers("https://api:6443") == ["sno-1"]
    assert calls == [("https://api:6443", "kubernetes.io/hostname=sno-1", "sno-1")]
    assert kata_enable.selector() == "kubernetes.io/hostname=sno-1"
    monkeypatch.delenv("KATA_SINGLE_NODE")
    assert kata_enable.selector() == kata_enable.WORKERS


def test_disable_refuses_while_confidential_hardware_keeps_kata_on(monkeypatch):
    params = [{"name": "global.kata.enabled", "value": "true"},
              {"name": "global.confidential.enabled", "value": "true"},
              {"name": "global.confidential.hardware", "value": "intel-tdx"}]
    calls = []
    def oc(*args, body=None):
        calls.append(args)
        if args[:2] == ("get", kata_enable.PATTERNS):
            return __import__("json").dumps(pattern(params))
        raise AssertionError(f"unexpected oc call {args}")
    monkeypatch.setattr(kata_enable, "oc", oc)
    monkeypatch.setattr(kata_enable.sys, "argv", ["kata_enable.py", "--disable", "--yes"])
    with pytest.raises(SystemExit, match="confidential containers \\(intel-tdx\\)"):
        kata_enable.main()
    assert not [c for c in calls if c[0] == "patch"]


@pytest.mark.parametrize("params, expected", [
    ([{"name": "global.confidential.enabled", "value": "true"},
      {"name": "global.confidential.hardware", "value": "amd-snp"}], "amd-snp"),
    ([{"name": "global.confidential.enabled", "value": "false"},
      {"name": "global.confidential.hardware", "value": "amd-snp"}], None),
    ([{"name": "global.confidential.enabled", "value": "true"}], None),
    ([], None),
])
def test_confidential_hardware_matches_the_chart(params, expected):
    assert kata_enable.confidential_hardware(pattern(params)) == expected


def test_confidential_hardware_list_matches_the_chart():
    helpers = (ROOT / "charts/saw-kata/templates/_helpers.tpl").read_text()
    assert 'list "amd-snp" "intel-tdx" "azure-peerpods"' in helpers
    assert kata_enable.CONFIDENTIAL_HARDWARE == ("amd-snp", "intel-tdx", "azure-peerpods")


def test_mco_hint_names_the_single_node_pool(monkeypatch):
    clock = [0]
    def get_json(kind, name):
        return kataconfig(0, 0, True, waiting=True) if kind == "kataconfig" else {"status": {}}
    monkeypatch.setattr(kata_enable, "get_json", get_json)
    def sleep(seconds): clock[0] += seconds
    monkeypatch.setenv("KATA_SINGLE_NODE", "sno-1")
    assert "oc get mcp master" in kata_enable.wait_for_start(timeout=10, sleep=sleep, monotonic=lambda: clock[0])
    monkeypatch.delenv("KATA_SINGLE_NODE")
    clock[0] = 0
    assert "oc get mcp kata-oc" in kata_enable.wait_for_start(timeout=10, sleep=sleep, monotonic=lambda: clock[0])


def node(name, labels, ready=True, unschedulable=False):
    return {"metadata": {"name": name, "labels": labels},
            "spec": {"unschedulable": unschedulable},
            "status": {"conditions": [{"type": "Ready", "status": "True" if ready else "False"}]}}


def status_with(monkeypatch, nodes, selector):
    """Wire report() to a ready KataConfig, a saw-kata RuntimeClass and these nodes."""
    def get_json(kind, name):
        if kind == "kataconfig":
            return kataconfig(1, 1, False)
        return {"scheduling": {"nodeSelector": selector}}
    def oc(*args, body=None):
        assert args[:3] == ("get", "nodes", "--selector")
        wanted = dict(kv.split("=", 1) if "=" in kv else (kv, "") for kv in args[3].split(","))
        items = [n for n in nodes if all(n["metadata"]["labels"].get(k) == v for k, v in wanted.items())]
        return __import__("json").dumps({"items": items})
    monkeypatch.setattr(kata_enable, "get_json", get_json)
    monkeypatch.setattr(kata_enable, "oc", oc)


def test_status_needs_a_node_the_runtime_class_can_use(monkeypatch, capsys):
    # Single-node cluster: Kata installed on the master, saw-kata still selects kata-oc.
    sno = [node("sno-1", {"node-role.kubernetes.io/master": "", "node-role.kubernetes.io/worker": ""})]
    status_with(monkeypatch, sno, {"node-role.kubernetes.io/kata-oc": ""})
    assert kata_enable.report() == 1
    out = capsys.readouterr().out
    assert "no Ready node" in out and "kata-single-node.example.yaml" in out
    # With overrides/kata-single-node.example.yaml the RuntimeClass selects the master.
    status_with(monkeypatch, sno, {"node-role.kubernetes.io/master": ""})
    assert kata_enable.report() == 0
    assert "Kata is ready" in capsys.readouterr().out


def test_status_ignores_nodes_that_cannot_run_pods(monkeypatch):
    pool = {"node-role.kubernetes.io/kata-oc": ""}
    status_with(monkeypatch, [node("w-1", pool, ready=False), node("w-2", pool, unschedulable=True)], pool)
    assert kata_enable.report() == 1
    status_with(monkeypatch, [node("w-1", pool, ready=False), node("w-3", pool)], pool)
    assert kata_enable.report() == 0
