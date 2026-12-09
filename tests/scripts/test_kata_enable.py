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
    assert not [c for c in calls if c[0] == "patch"]
