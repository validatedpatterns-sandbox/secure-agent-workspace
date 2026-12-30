#!/usr/bin/env python3
"""Generate executable OPA allow/deny tests for the actual Trustee policies."""
import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "charts/saw-trustee/files"))
import configure


def generate(directory):
    for hardware, evidence_name in (("amd-snp", "snp"), ("intel-tdx", "tdx"), ("azure-peerpods", "az-snp-vtpm")):
        folder = directory / hardware
        folder.mkdir(parents=True, exist_ok=True)
        bindings = [{"resource": "saw-cc-" + resource * 56,
                     "initData": measured * 64 + ("0" * 32 if hardware == "intel-tdx" else ""),
                     "initdataSHA256": measured * 64, "registrationID": resource * 16,
                     "owner": {"issuer": "https://identity.apps.cluster.example/realms/confidential-workspaces",
                               "subject": f"{resource * 8}-{resource * 4}-{resource * 4}-{resource * 4}-{resource * 12}"}}
                    for resource, measured in zip("abc", "bcd")]
        binding = bindings[0]
        resource_policy = configure.resource_policy(hardware, bindings, "2099-01-01T00:00:00Z")
        assert max(map(len, resource_policy.splitlines())) <= 1024, "Trustee policy parser line limit exceeded"
        (folder / "resource.rego").write_text(resource_policy)
        evidence = {"init_data": binding["initData"], evidence_name: {"verified": True}}
        token = {"submods": {"cpu0": {"ear.trustworthiness-vector": {
            "executables": 3, "hardware": 2, "configuration": 2}, "ear.veraison.annotated-evidence": evidence}}}
        data = {"plugin": "resource", "resource-path": ["default", binding["resource"], "value"]}
        tests = []
        def case(name, value, allowed=False, context=None):
            tests.append("test_" + name + " if { " + ("" if allowed else "not ") +
                         "allow with input as " + json.dumps(value) + " with data.plugin as " +
                         json.dumps((context or data)["plugin"]) + " with data[\"resource-path\"] as " +
                         json.dumps((context or data)["resource-path"]) + " }")
        clone = lambda: json.loads(json.dumps(token))
        case("approved", token, True)
        for i, current in enumerate(bindings):
            changed = clone()
            changed["submods"]["cpu0"]["ear.veraison.annotated-evidence"]["init_data"] = current["initData"]
            context = {"plugin": "resource", "resource-path": ["default", current["resource"], "value"]}
            case(f"approved_registration_{i}", changed, True, context)
            for j, foreign in enumerate(bindings):
                if i == j:
                    continue
                case(f"registration_{i}_cannot_read_{j}", changed, context={
                    "plugin": "resource", "resource-path": ["default", foreign["resource"], "value"]})
        case("missing_submods", {})
        case("empty_submods", {"submods": {}})
        for claim in ("executables", "hardware", "configuration"):
            changed = clone(); del changed["submods"]["cpu0"]["ear.trustworthiness-vector"][claim]
            case("missing_" + claim, changed)
            changed = clone(); changed["submods"]["cpu0"]["ear.trustworthiness-vector"][claim] = 97
            case("failing_" + claim, changed)
        changed = clone(); changed["submods"]["cpu0"]["ear.veraison.annotated-evidence"]["init_data"] = "c" * 64
        case("other_registration_initdata", changed)
        changed = clone(); del changed["submods"]["cpu0"]["ear.veraison.annotated-evidence"][evidence_name]
        case("missing_selected_evidence", changed)
        changed = clone(); changed["submods"]["cpu1"] = changed["submods"]["cpu0"]
        case("extra_submodule", changed)
        case("foreign_resource", token, context={"plugin": "resource", "resource-path": ["default", "other", "value"]})
        case("non_resource_plugin", token, context={"plugin": "other", "resource-path": data["resource-path"]})
        tests.append('test_expired_approval if { not allow with input as ' + json.dumps(token) +
                     ' with data.plugin as "resource" with data["resource-path"] as ' + json.dumps(data["resource-path"]) +
                     ' with time.now_ns as 4102444800000000000 }')
        (folder / "resource_test.rego").write_text("package policy\nimport rego.v1\n" + "\n".join(tests) + "\n")
        if hardware == "azure-peerpods":
            retired = configure.resource_policy(hardware, bindings[1:], "2099-01-01T00:00:00Z")
            (folder / "retired.rego").write_text(retired.replace("package policy", "package retired", 1))
            tests.clear()
            case("revoked_registration", token)
            remaining = clone()
            remaining["submods"]["cpu0"]["ear.veraison.annotated-evidence"]["init_data"] = bindings[1]["initData"]
            case("remaining_registration", remaining, True, {
                "plugin": "resource", "resource-path": ["default", bindings[1]["resource"], "value"]})
            (folder / "retired_test.rego").write_text("package retired\nimport rego.v1\n" + "\n".join(tests) + "\n")
        # The production AS supplies query_reference_value. This executable
        # fixture supplies independently selected references to the same policy.
        if hardware == "amd-snp":
            claims = {"measurement": "measurement", "policy_debug_allowed": False, "policy_migrate_ma": False,
                      "reported_tcb_bootloader": 1, "reported_tcb_microcode": 2, "reported_tcb_snp": 3, "reported_tcb_tee": 0}
            refs = {"snp_launch_measurement": ["measurement"], "snp_bootloader": [1],
                    "snp_microcode": [2], "snp_snp_svn": [3], "snp_tee_svn": [0]}
        elif hardware == "intel-tdx":
            body = {name: name for name in ("mr_td", "rtmr_1", "rtmr_2", "xfam")}
            claims = {"quote": {"body": body, "header": {"tee_type": "81000000", "vendor_id": "939a7233f79c4ca9940a0db3957f0607"}},
                      "td_attributes": {"debug": False}, "tcb_status": "UpToDate", "collateral_expiration_status": "0"}
            refs = {key: [value] for key, value in body.items()}
        else:
            claims = {"tpm": {"pcr" + pcr: pcr for pcr in ("03", "08", "09", "11", "12")},
                      "policy_debug_allowed": False, "policy_migrate_ma": False}
            refs = {"snp_pcr" + pcr: [pcr] for pcr in ("03", "08", "09", "11", "12")}
        cpu_input = {evidence_name: claims, "init_data": binding["initData"]}
        refs["init_data"] = [entry["initData"] for entry in bindings]
        if hardware == "azure-peerpods":
            claims["tpm"]["pcr08"] = cpu_input["init_data"]
            refs["snp_pcr08"] = refs["init_data"]
        cpu = configure.cpu_policy(hardware).replace("package policy", "package cpu_policy", 1)
        cpu += "\nquery_reference_value(name) := " + json.dumps(refs) + "[name]\n"
        (folder / "cpu.rego").write_text(cpu)
        # Rego `with` belongs to each expression; use the common approved rule.
        cpu_tests = ["test_approved_cpu if { approved with input as " + json.dumps(cpu_input) + " }"]
        for field in claims:
            changed = json.loads(json.dumps(cpu_input))
            del changed[evidence_name][field]
            cpu_tests.append("test_missing_" + field + " if { not approved with input as " + json.dumps(changed) + " }")
        changed = dict(cpu_input, init_data="foreign-initdata")
        cpu_tests.append("test_foreign_initdata if { not approved with input as " + json.dumps(changed) + " }")
        cpu_tests.append("test_empty_evidence if { not approved with input as {} }")
        if hardware == "azure-peerpods":
            for field in claims["tpm"]:
                changed = json.loads(json.dumps(cpu_input))
                changed[evidence_name]["tpm"][field] = "unapproved"
                cpu_tests.append(f"test_wrong_{field} if {{ not approved with input as {json.dumps(changed)} }}")
            mixed = dict(cpu_input, init_data=bindings[1]["initData"])
            cpu_tests.append(f"test_mixed_approved_owners if {{ not approved with input as {json.dumps(mixed)} }}")
        if hardware == "amd-snp":
            for field in ("reported_tcb_bootloader", "reported_tcb_microcode", "reported_tcb_snp", "reported_tcb_tee"):
                for variant, value in (("foreign", 255), ("string", str(claims[field]))):
                    changed = json.loads(json.dumps(cpu_input))
                    changed["snp"][field] = value
                    cpu_tests.append("test_" + variant + "_" + field + " if { not approved with input as " + json.dumps(changed) + " }")
        (folder / "cpu_test.rego").write_text("package cpu_policy\nimport rego.v1\n" + "\n".join(cpu_tests) + "\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    generate(args.output)


if __name__ == "__main__":
    main()
