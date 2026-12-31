"""Find one attributed synthetic agent span in the isolated debug collector."""

import argparse
import json
import re
import sys


def attribute(text, key, value):
    return re.search(r"(?m)^\s*-> " + re.escape(key) + r": Str\(" + re.escape(value) + r"\)\s*$", text) is not None


def find_trace(text, trace_id, sandbox_id, case_id):
    for resource in re.split(r"(?m)^ResourceSpans #\d+\s*$", text)[1:]:
        resource = re.split(r"(?m)^ResourceLogs #", resource)[0]
        header = re.split(r"(?m)^ScopeSpans #", resource)[0]
        if not ("Resource attributes:" in header and re.search(r"(?m)^ScopeSpans #", resource)
                and attribute(header, "openshell.sandbox.id", sandbox_id)
                and attribute(header, "openshell.telemetry.source", "agent")):
            continue
        for span in re.split(r"(?m)^Span #\d+\s*$", resource)[1:]:
            span = re.split(r"(?m)^ScopeSpans #", span)[0]
            if (re.search(r"(?m)^\s*Trace ID\s*:\s*" + re.escape(trace_id) + r"\s*$", span)
                    and re.search(r"(?m)^\s*Name\s*:\s*" + re.escape(case_id) + r"\s*$", span)
                    and attribute(span, "appeng7289.case_id", case_id)):
                return True
    return False


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trace-id", required=True)
    parser.add_argument("--sandbox-id", required=True)
    parser.add_argument("--case-id", required=True)
    args = parser.parse_args()
    if not (re.fullmatch(r"[a-f0-9]{32}", args.trace_id)
            and re.fullmatch(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", args.sandbox_id)
            and re.fullmatch(r"A7289-[a-f0-9]{12}-(?:container|vm)-T2", args.case_id)):
        parser.error("Use the synthetic trace ID, observed sandbox UUID, and matching T2 case")
    text = sys.stdin.read(1_048_577)
    if len(text.encode()) > 1_048_576:
        parser.error("The collector window exceeded 1 MiB")
    found = find_trace(text, args.trace_id, args.sandbox_id, args.case_id)
    print(json.dumps({"case_id": args.case_id, "trace_id": args.trace_id,
                      "sandbox_id": args.sandbox_id, "resource_source": "agent",
                      "native_relay_attribution": found}))
    return 0 if found else 1


if __name__ == "__main__":
    raise SystemExit(main())
