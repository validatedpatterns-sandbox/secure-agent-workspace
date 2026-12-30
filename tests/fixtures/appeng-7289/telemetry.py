"""Exercise the isolated collector with a separate synthetic control identity."""

import argparse
import json
from pathlib import Path
import re
import ssl
import time
from urllib.error import URLError
from urllib.request import Request, urlopen
from uuid import uuid4


ENDPOINT = "https://collector.saw-a7289-fixtures.svc.cluster.local:44318/v1/logs"


def tls_failure(error):
    cause = error.reason if isinstance(error, URLError) else error
    reason = getattr(cause, "reason", None)
    qualified = reason in {"TLSV13_ALERT_CERTIFICATE_REQUIRED", "TLSV1_ALERT_UNKNOWN_CA",
                           "SSLV3_ALERT_BAD_CERTIFICATE", "TLSV1_ALERT_ACCESS_DENIED"}
    return type(cause).__name__, reason, qualified


def payload(prefix, mode):
    # Never use a real sandbox UUID for observer controls. The VM event checker
    # must not accept this control as evidence of native VM export.
    control_id = prefix + "-observer-control"
    case_id = prefix + ("-T1-CONTROL" if mode == "authorized" else "-T1-AUTH-" + mode)
    event = {
        "class_uid": 6003, "category_uid": 6, "activity_id": 1, "type_uid": 600301,
        "time": time.time_ns() // 1_000_000, "severity_id": 1, "status_id": 1,
        "api": {"operation": "synthetic_collector_control"},
        "actor": {"user": {"name": "APPENG-7289 observer control"}},
        "metadata": {"uid": str(uuid4()), "version": "1.8.0",
                     "product": {"name": "APPENG-7289 synthetic control", "vendor_name": "test fixture"}},
        "device": {"container": {"uid": control_id}},
        "unmapped": {"case_id": case_id, "synthetic_observer_control": True},
    }
    attributes = [{"key": key, "value": {"stringValue": value}} for key, value in (
        ("openshell.sandbox.id", control_id), ("appeng7289.case_id", case_id),
        ("appeng7289.sender", "synthetic-observer-control"),
    )]
    return case_id, control_id, {"resourceLogs": [{"scopeLogs": [{
        "scope": {"name": "appeng7289.observer.control"},
        "logRecords": [{"timeUnixNano": str(time.time_ns()), "attributes": attributes,
                        "body": {"stringValue": json.dumps(event)}}],
    }]}]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("prefix")
    parser.add_argument("mode", choices=("authorized", "no-client", "untrusted-client"))
    args = parser.parse_args()
    if not re.fullmatch(r"A7289-[a-f0-9]{12}-vm", args.prefix):
        parser.error("Use the VM case prefix")
    directory = Path("/observer-tls")
    context = ssl.create_default_context(cafile=directory / "ca.crt")
    if args.mode != "no-client":
        name = "client" if args.mode == "authorized" else "untrusted"
        context.load_cert_chain(directory / (name + ".crt"), directory / (name + ".key"))
    case_id, control_id, body = payload(args.prefix, args.mode)
    result = {"case_id": case_id, "observer_control_id": control_id, "mode": args.mode,
              "native_vm_event": False}
    request = Request(ENDPOINT, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    try:
        with urlopen(request, context=context, timeout=8) as response:
            reply = json.loads(response.read(16384) or b"{}")
            rejected = int(reply.get("partialSuccess", {}).get("rejectedLogRecords", 0))
            result.update(status=response.status, rejected_records=rejected, outcome="ACCEPTED")
            passed = args.mode == "authorized" and response.status == 200 and rejected == 0
    except (URLError, ssl.SSLError, OSError) as error:
        error_type, tls_reason, qualified = tls_failure(error)
        result.update(outcome="TLS_REJECTED" if qualified else "UNQUALIFIED_ERROR",
                      error_type=error_type, tls_reason=tls_reason)
        passed = args.mode != "authorized" and qualified
    print(json.dumps(result))
    return 0 if passed else 2


if __name__ == "__main__":
    raise SystemExit(main())
