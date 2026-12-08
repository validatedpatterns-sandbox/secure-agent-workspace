import importlib.util
import json
from pathlib import Path

import pytest


path = Path(__file__).resolve().parents[2] / "scripts/kata_worker_check.py"
spec = importlib.util.spec_from_file_location("kata_worker_check", path)
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)


def node(*roles):
    labels = {"kubernetes.io/arch": "amd64"}
    labels.update({"node-role.kubernetes.io/" + role: "" for role in roles})
    return {"metadata": {"name": "worker-1", "labels": labels}, "spec": {},
            "status": {"conditions": [{"type": "Ready", "status": "True"}]}}


@pytest.mark.parametrize("items", [[], [node("worker", "control-plane")],
                                   [node("worker", "master")], [node()]])
def test_reject_unsafe_target(items):
    with pytest.raises(ValueError):
        check.workers(items)


def test_explicit_single_node_approval_keeps_worker_and_health_checks():
    single = node("worker", "master", "control-plane")
    assert check.workers([single], single_node="worker-1") == ["worker-1"]
    for items, name in [([single], "other"), ([single, node("worker")], "worker-1"),
                         ([node("master")], "worker-1")]:
        with pytest.raises(ValueError):
            check.workers(items, single_node=name)
    single["spec"]["unschedulable"] = True
    with pytest.raises(ValueError, match="unavailable"):
        check.workers([single], single_node="worker-1")


def test_single_node_probe_checks_complete_inventory_before_host_access(monkeypatch):
    calls = []
    def oc(*args):
        calls.append(args)
        if args == ("whoami", "--show-server"): return "https://cluster"
        if args == ("get", "nodes", "-o", "json"):
            return json.dumps({"items": [node("master", "worker"), node("worker")]})
        raise AssertionError("must reject before selected-node or host access")
    monkeypatch.setattr(check, "oc", oc)
    with pytest.raises(ValueError, match="exactly that one node"):
        check.check("https://cluster", "role=explicit", single_node="worker-1")
    assert len(calls) == 2


@pytest.mark.parametrize("facts, passes", [("legacy-BIOS\nKVM", True), ("UEFI\nmissing-KVM", False),
                                           ("", False), ("UEFI\nKVM", True)])
def test_probe(monkeypatch, facts, passes):
    monkeypatch.setenv("KATA_NODE_SELECTOR", "role=dedicated")
    monkeypatch.setenv("KATA_API_SERVER", "https://cluster")
    pod = {"metadata": {"name": "mcd"}, "status": {"containerStatuses": [
        {"name": "machine-config-daemon", "ready": True}]}}
    replies = iter(["https://cluster", json.dumps({"items": [node("worker")]}),
                    json.dumps({"items": [pod]}), facts])
    monkeypatch.setattr(check, "oc", lambda *args: next(replies))
    if passes:
        check.main()
    else:
        with pytest.raises(ValueError, match="must expose /dev/kvm"):
            check.main()
