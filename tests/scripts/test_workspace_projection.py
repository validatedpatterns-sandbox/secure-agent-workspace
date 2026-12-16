import importlib.util
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location("shared_workspace", ROOT / "charts/saw-users/files/workspace.py")
workspace = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(workspace)


def test_portal_uses_the_exact_shared_catalog_helpers():
    assert (ROOT / "charts/openshell-rhdh/files/workspace.py").read_bytes() == Path(SPEC.origin).read_bytes()


@pytest.mark.parametrize("entry, expected", [
    ({"providers": ["custom-inference", "brave"]}, ["custom-inference", "brave"]),
    ({"providers": "custom-inference"}, ["custom-inference"]),
    ({"providers": "extended-custom-inference-v2"}, ["extended-custom-inference-v2"]),
    ({"providers": None}, []),
    ({"providers": None, "provider": "brave"}, ["brave"]),
    ({"provider": "custom-inference"}, ["custom-inference"]),
    ({}, []),
])
def test_secret_providers_are_a_list(entry, expected):
    # null must not crash the projection, and one name is not a substring test.
    assert workspace.secret_providers(entry) == expected
