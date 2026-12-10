import copy
import hashlib
import subprocess
from functools import lru_cache

import pytest
from saw_kubernetes.boundary import BoundaryError, objects
from saw_kubernetes.portal_contract import contract, verify_contract


@lru_cache(maxsize=1)
def public_test_ca():
    return subprocess.check_output(["openssl","req","-x509","-newkey","ec","-pkeyopt","ec_paramgen_curve:P-256","-nodes","-subj","/CN=saw-test","-keyout","/dev/null"],stderr=subprocess.DEVNULL,text=True)


def resources(reg="0123456789abcdef", owner="12345678-1234-4123-a123-123456789012", address="10.0.0.18"):
    cfg=dict(namespace="runtime",trustedNamespace="saw-ctl-"+reg,ownerID=owner,governanceNamespace="gov",gateway="gw")
    refs=objects(cfg)
    data={p:{"metadata":{"uid":key},"spec":{},"data":{}} for key,(p,_) in refs.items()}
    data[refs["gatewayRole"][0]]["rules"] = []
    def obj(k):return data[refs[k][0]]
    obj("gateway")["spec"]={"template":{"metadata":{"annotations":{"checksum/config":"c"*64}}}}
    obj("gatewayService")["spec"]={"type":"ClusterIP","clusterIP":address,"clusterIPs":[address],"ipFamilies":["IPv4"],"ports":[{"port":17670}]}
    return cfg,data,obj


def test_rebind_only_per_registration_identifiers():
    first,old,_=resources()
    second,new,_=resources("fedcba9876543210","87654321-1234-4123-a123-123456789012","10.0.0.99")
    verify_contract(second,new.__getitem__,contract(first,old.__getitem__))


def test_reviewed_boundary_accepts_owner_control_namespace():
    first, old, before = resources()
    second, new, after = resources("fedcba9876543210")
    second["registration"] = "fedcba9876543210"
    second["trustedNamespace"] = "saw-ctl-" + hashlib.sha256(b"gw").hexdigest()[:20]
    before("validation")["spec"] = {"namespace": first["trustedNamespace"]}
    after("validation")["spec"] = {"namespace": second["trustedNamespace"]}
    verify_contract(second, new.__getitem__, contract(first, old.__getitem__))
    second["trustedNamespace"] = "saw-ctl-" + hashlib.sha256(b"another-owner").hexdigest()[:20]
    with pytest.raises(BoundaryError, match="InvalidControlNamespace"):
        verify_contract(second, new.__getitem__, contract(first, old.__getitem__))


@pytest.mark.parametrize("change",["gatewayImage","servicePort","governanceUID","replacementIssuer","extra"])
def test_unreviewed_differences_rejected(change):
    cfg,live,obj=resources()
    expected=copy.deepcopy(contract(cfg,live.__getitem__))
    if change=="gatewayImage":obj("gateway")["spec"]["image"]="foreign"
    if change=="servicePort":obj("gatewayService")["spec"]["ports"][0]["port"]=80
    if change=="governanceUID":obj("governance")["metadata"]["uid"]="foreign"
    if change=="replacementIssuer":obj("gatewayConfig")["data"]["issuer"]="foreign"
    if change=="extra":expected["newKey"]="injected"
    with pytest.raises(BoundaryError):verify_contract(cfg,live.__getitem__,expected)


@pytest.mark.parametrize("keys", [["w/a"], ["w/a", "w/b"]])
def test_admission_rebinds_only_the_same_slot(keys):
    import hashlib

    def fixture(registration):
        config, live, obj = resources(registration)
        config["slotKeys"] = keys
        rules = []
        for slot in keys:
            relay = hashlib.sha256((registration + "/" + slot).encode()).hexdigest()[:16] if len(keys) > 1 else registration
            rules.append({"slot": slot, "proof": f"ui-{relay}-browser-proof",
                          "prep": f"gate-{relay}-" if len(keys) > 1 else "saw-gate-preparation-",
                          "claim": "gw-" + relay[:8] if len(keys) > 1 else "gw"})
        obj("validation")["spec"] = {"rules": rules}
        return config, live, rules

    first, old, _ = fixture("0123456789abcdef")
    second, new, rules = fixture("fedcba9876543210")
    approved = contract(first, old.__getitem__)
    verify_contract(second, new.__getitem__, approved)
    rules[0]["proof"] = "ui-0123456789abcdef-browser-proof"
    with pytest.raises(BoundaryError, match="validation"):
        verify_contract(second, new.__getitem__, approved)
