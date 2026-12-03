"""A stale Kata API must not qualify an absent or failed OSC installation."""
import copy
import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("preflight", ROOT / "charts/saw-users/files/preflight.py")
preflight = importlib.util.module_from_spec(spec)
spec.loader.exec_module(preflight)


def facts():
    metadata = {"name": "sandboxed-containers-operator.v1.13.1", "namespace": preflight.OSC_NAMESPACE}
    return ([{"metadata": {"name": "sandboxed-containers", "namespace": preflight.OSC_NAMESPACE},
              "spec": {"name": "sandboxed-containers-operator"},
              "status": {"installedCSV": metadata["name"]}}],
            [{"metadata": metadata, "status": {"phase": "Succeeded"}}])


def test_subscription_must_resolve_to_its_succeeded_csv():
    assert preflight.sandboxed_operator_ready(*facts())


@pytest.mark.parametrize("change", ["absent-subscription", "absent-csv", "failed", "wrong-csv",
                                    "wrong-package", "other-namespace", "deleting", "resolution-failed",
                                    "malformed"])
def test_missing_failed_or_unrelated_operator_is_not_ready(change):
    subscriptions, csvs = copy.deepcopy(facts())
    if change == "absent-subscription":
        subscriptions = []
    elif change == "absent-csv":
        csvs = []
    elif change == "failed":
        csvs[0]["status"]["phase"] = "Failed"
    elif change == "wrong-csv":
        subscriptions[0]["status"]["installedCSV"] = "another.v1"
    elif change == "wrong-package":
        subscriptions[0]["spec"]["name"] = "another-operator"
    elif change == "other-namespace":
        csvs[0]["metadata"]["namespace"] = "other"
    elif change == "deleting":
        subscriptions[0]["metadata"]["deletionTimestamp"] = "2026-12-01T00:00:00Z"
    elif change == "resolution-failed":
        subscriptions[0]["status"]["conditions"] = [{"type": "ResolutionFailed", "status": "True"}]
    else:
        subscriptions = None
    assert not preflight.sandboxed_operator_ready(subscriptions, csvs)
