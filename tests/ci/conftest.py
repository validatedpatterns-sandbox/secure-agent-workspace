from validatedpatterns_tests.interop.conftest_openshift import *  # noqa: F401,F403,RUF100

import importlib.util
import os
from pathlib import Path
import tempfile

import pytest

_spec = importlib.util.spec_from_file_location("vp_workspace_smoke", Path(__file__).with_name("workspace_smoke.py"))
_smoke = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_smoke)


@pytest.fixture(scope="session")
def ci_workspaces():
    kubeconfig = os.environ.get("VP_HUBCONFIG")
    if not kubeconfig or not Path(kubeconfig).is_file():
        pytest.fail("VP_HUBCONFIG must point to the installed CI cluster's kubeconfig")
    with tempfile.TemporaryDirectory(prefix="saw-vp-ci-") as directory:
        smoke = _smoke.WorkspaceSmoke(directory, Path(kubeconfig).resolve())
        try:
            smoke.setup()
            yield smoke
        finally:
            smoke.cleanup()
