"""Synthetic MLflow controls. Credentials remain in the mounted test Secret."""

import argparse
import base64
import json
from pathlib import Path
import re
import ssl
import struct
import time
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from uuid import uuid4


ENDPOINT = "https://mlflow.saw-a7289-fixtures.svc:5000"
AUTH = Path("/mlflow-auth")
CA = Path("/mlflow-ca/service-ca.crt")
STATE = Path("/tmp/a7289-mlflow-state.json")


def request(method, path, role, body=None, *, protobuf=False):
    headers = {}
    if role is not None:
        user = (AUTH / (role + "-username")).read_text().strip()
        password = (AUTH / (role + "-password")).read_text().strip()
        value = base64.b64encode((user + ":" + password).encode()).decode()
        headers["Authorization"] = "Basic " + value
    if body is not None:
        headers["Content-Type"] = "application/x-protobuf" if protobuf else "application/json"
        if not protobuf:
            body = json.dumps(body).encode()
    if protobuf:
        headers["x-mlflow-experiment-id"] = json.loads(STATE.read_text())["experiment_id"]
    req = Request(ENDPOINT + path, method=method, data=body, headers=headers)
    context = ssl.create_default_context(cafile=CA)
    try:
        with urlopen(req, context=context, timeout=10) as response:
            raw = response.read(65537)
            if len(raw) > 65536:
                raise ValueError("The synthetic MLflow response exceeded its budget")
            return response.status, json.loads(raw) if raw else {}
    except HTTPError as error:
        # Do not print a response body that can contain request parameters.
        error.close()
        return error.code, {}


def varint(number):
    out = bytearray()
    while number > 127:
        out.append((number & 127) | 128)
        number >>= 7
    out.append(number)
    return bytes(out)


def field(number, value):
    if isinstance(value, str):
        value = value.encode()
    return varint(number * 8 + 2) + varint(len(value)) + value


def attribute(key, value):
    return field(1, key) + field(2, field(1, value))


def trace_payload(case_id):
    """One bounded OTLP/HTTP protobuf trace with no user or model contents."""
    trace_id, span_id = uuid4().bytes, uuid4().bytes[:8]
    start = time.time_ns()
    span = (field(1, trace_id) + field(2, span_id) + field(5, case_id)
            + varint(6 * 8) + varint(1)
            + varint(7 * 8 + 1) + struct.pack("<Q", start)
            + varint(8 * 8 + 1) + struct.pack("<Q", start + 1_000_000)
            + field(9, attribute("appeng7289.case_id", case_id))
            + field(9, attribute("appeng7289.synthetic", "true")))
    scope = field(1, field(1, "appeng7289.synthetic")) + field(2, span)
    resource = field(1, attribute("service.name", "appeng7289-test"))
    payload = field(1, field(1, resource) + field(2, scope))
    if len(payload) > 4096:
        raise ValueError("The synthetic trace exceeded its budget")
    return trace_id.hex(), payload


def bootstrap(prefix):
    for role in ("owner", "peer"):
        username = (AUTH / (role + "-username")).read_text().strip()
        password = (AUTH / (role + "-password")).read_text().strip()
        code, reply = request("GET", "/api/2.0/mlflow/users/get?" + urlencode({"username": username}), "admin")
        if code == 404:
            code, reply = request("POST", "/api/2.0/mlflow/users/create", "admin",
                                  {"username": username, "password": password})
        if code != 200 or reply.get("user", {}).get("username") != username:
            raise ValueError(f"MLflow {role} setup returned HTTP {code}")
        code, reply = request("GET", "/api/2.0/mlflow/users/current", role)
        if code != 200 or reply.get("user", {}).get("username") != username:
            raise ValueError(f"MLflow {role} authentication returned HTTP {code}")
    name = prefix + "-T2"
    code, reply = request("GET", "/api/2.0/mlflow/experiments/get-by-name?"
                          + urlencode({"experiment_name": name}), "admin")
    if code == 200:
        experiment = reply.get("experiment", {})
        if experiment.get("name") != name:
            raise ValueError("Unexpected MLflow experiment")
        reply = {"experiment_id": experiment.get("experiment_id")}
    elif code == 404:
        code, reply = request("POST", "/api/2.0/mlflow/experiments/create", "admin", {"name": name})
    if code != 200 or not re.fullmatch(r"[0-9]+", str(reply.get("experiment_id", ""))):
        raise ValueError(f"MLflow experiment creation returned HTTP {code}")
    experiment_id = str(reply["experiment_id"])
    owner = (AUTH / "owner-username").read_text().strip()
    permission = {"resource_type": "experiment", "resource_id": experiment_id, "username": owner}
    path = "/api/3.0/mlflow/users/permissions/get?" + urlencode(permission)
    code, reply = request("GET", path, "admin")
    if code != 200 or reply.get("permission") != "EDIT":
        code, _ = request("POST", "/api/3.0/mlflow/users/permissions/grant", "admin",
                          {**permission, "permission": "EDIT"})
        if code != 200:
            raise ValueError(f"MLflow owner permission returned HTTP {code}")
        code, reply = request("GET", path, "admin")
    if code != 200 or reply.get("permission") != "EDIT" or reply.get("allowed") is not True:
        raise ValueError("MLflow did not confirm the owner's EDIT permission")
    STATE.write_text(json.dumps({"prefix": prefix, "experiment_id": experiment_id}))
    STATE.chmod(0o600)
    return {"experiment_id": experiment_id, "owner_permission": "EDIT",
            "peer_permission": "NO_PERMISSIONS", "bootstrap": "PASS"}


def stored_trace(trace_id, case_id=None):
    """Check native storage, not only the OTLP receiver's HTTP response."""
    if not re.fullmatch(r"[a-f0-9]{32}", trace_id):
        raise ValueError("Use a synthetic trace ID")
    state = json.loads(STATE.read_text())
    code, reply = request("GET", "/api/3.0/mlflow/traces/get?"
                          + urlencode({"trace_id": "tr-" + trace_id}), "admin")
    trace = reply.get("trace", {})
    info = trace.get("trace_info", {})
    experiment = info.get("trace_location", {}).get("mlflow_experiment", {}).get("experiment_id")
    case_matches = case_id is None or any(
        span.get("name") == case_id and any(
            attr.get("key") == "appeng7289.case_id"
            and attr.get("value", {}).get("string_value") == case_id
            for attr in span.get("attributes", [])) for span in trace.get("spans", []))
    return {"http_status": code, "trace_id_matches": info.get("trace_id") == "tr-" + trace_id,
            "experiment_matches": str(experiment) == state["experiment_id"],
            "case_matches": case_matches,
            "stored": code == 200 and info.get("trace_id") == "tr-" + trace_id
            and str(experiment) == state["experiment_id"] and case_matches}


def controls(prefix):
    state = json.loads(STATE.read_text())
    if state["prefix"] != prefix:
        raise ValueError("The MLflow state belongs to a different run")
    path = "/api/2.0/mlflow/experiments/get?" + urlencode({"experiment_id": state["experiment_id"]})
    results = []
    for role, expected in (("owner", 200), ("peer", 403), (None, 401)):
        code, _ = request("GET", path, role)
        case_id = prefix + "-T2-" + (role or "anonymous")
        trace_id, payload = trace_payload(case_id)
        write_code, _ = request("POST", "/v1/traces", role, payload, protobuf=True)
        stored = stored_trace(trace_id, case_id)
        storage_matches = stored["stored"] if role == "owner" else stored["http_status"] == 404
        results.append({"case_id": case_id, "role": role or "anonymous",
                        "read_status": code, "write_status": write_code,
                        "expected_status": expected, "trace_id": trace_id,
                        "payload_bytes": len(payload),
                        "storage": stored,
                        "status": "PASS" if code == write_code == expected and storage_matches else "FAIL"})
    return {"experiment_id": state["experiment_id"], "controls": results}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("prefix")
    parser.add_argument("action", choices=("bootstrap", "controls", "verify"))
    parser.add_argument("--trace-id")
    parser.add_argument("--case-id")
    args = parser.parse_args()
    if not re.fullmatch(r"A7289-[a-f0-9]{12}", args.prefix):
        parser.error("Use the APPENG-7289 run prefix")
    if args.action == "verify":
        if not args.trace_id:
            parser.error("verify requires --trace-id")
        state = json.loads(STATE.read_text())
        if state["prefix"] != args.prefix:
            raise ValueError("The MLflow state belongs to a different run")
        if args.case_id and not re.fullmatch(re.escape(args.prefix) + r"-(?:container|vm)-T2", args.case_id):
            parser.error("Use the matching backend T2 case ID")
        result = stored_trace(args.trace_id, args.case_id)
        print(json.dumps(result))
        return 0 if result["stored"] else 1
    result = bootstrap(args.prefix) if args.action == "bootstrap" else controls(args.prefix)
    print(json.dumps(result))
    return 1 if any(row["status"] == "FAIL" for row in result.get("controls", [])) else 0


if __name__ == "__main__":
    raise SystemExit(main())
