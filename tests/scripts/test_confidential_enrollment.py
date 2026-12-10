"""Exercise enrollment's identity checks before publication or its cached fast path."""
import ast
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
REGISTRATION = "0123456789abcdef"


def enrollment_once(api):
    # The Job module reads its service-account CA at import. Compile its real
    # function without executing that unrelated in-cluster initialization.
    source = (ROOT / "charts/saw-portal-container/files/enroll.py").read_text()
    function = next(node for node in ast.parse(source).body
                    if isinstance(node, ast.FunctionDef) and node.name == "once")
    scope = {"api": api, "json": json}
    exec(compile(ast.Module(body=[function], type_ignores=[]), "enroll.py", "exec"), scope)
    return scope["once"]


def config():
    return {"user": "alice", "registration": REGISTRATION, "subject": "alice-subject",
            "installation": "owner-id", "autoApprove": True,
            "confidential": {"registrationID": REGISTRATION}}


def test_foreign_confidential_registration_is_rejected_before_api_reads():
    value = config()
    value["confidential"]["registrationID"] = "f" * 16
    def api(*_):
        pytest.fail("enrollment accessed the API before validating its registration")
    with pytest.raises(ValueError, match="confidential.*registration"):
        enrollment_once(api)(value)


@pytest.mark.parametrize("published_id", [REGISTRATION, "f" * 16, None])
def test_existing_enrollment_cannot_hide_a_foreign_or_missing_confidential_registration(published_id):
    value = config()
    bindings = {"confidential": {"registrationID": published_id}} if published_id else {}
    calls = []
    def api(path, *_):
        calls.append(path)
        if path == "/api/v1/namespaces/saw-alice":
            return {"metadata": {"labels": {"saw.redhat.com/runtime-owner": "owner-id"}}}
        assert path == f"/api/v1/namespaces/saw-ctl-{REGISTRATION}/configmaps/saw-portal-enrollment"
        return {"metadata": {"labels": {"saw.redhat.com/runtime-owner": "owner-id"}},
                "data": {"binding.json": json.dumps({"registration": REGISTRATION, "intent": {"bindings": bindings}})}}
    if published_id == REGISTRATION:
        enrollment_once(api)(value)
    else:
        with pytest.raises(ValueError, match="confidential.*registration"):
            enrollment_once(api)(value)
    assert len(calls) == 2
