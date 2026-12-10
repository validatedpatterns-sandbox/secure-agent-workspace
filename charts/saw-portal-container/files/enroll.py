"""Registration bootstrap: compare reviewed configuration, then publish public, fenced runtime inputs."""
import json
import os
import ssl
import time
import urllib.error
import urllib.request as h
from pathlib import Path
from saw_kubernetes.adapters import KubernetesResourceVerifier
from saw_kubernetes.audit import capture
from saw_kubernetes.compiler import compile_profile_files, digest
from saw_kubernetes.intent import build_intent
from preflight import PreflightError, api_resources_available, crd_established, verify_kata_platform
from preflight import OSC_SUBSCRIPTIONS_PATH, OSC_CSVS_PATH, sandboxed_operator_ready
from portal_contract import verify_contract
from receipt import receipt_key
from gateway_ca import read_public_ca
from http_errors import format_http_error
from kube_api import request_headers

S=Path("/var/run/secrets/kubernetes.io/serviceaccount")
class NoRedirect(h.HTTPRedirectHandler):
    def redirect_request(self,*args): raise ValueError("redirect")
client=h.build_opener(h.ProxyHandler({}),NoRedirect(),h.HTTPSHandler(context=ssl.create_default_context(cafile=str(S/"ca.crt"))))
def api(path, patch=None):
    req=h.Request("https://kubernetes.default.svc"+path,method="PATCH" if patch is not None else "GET",
        headers=request_headers((S/"token").read_text().strip(), patch is not None),data=json.dumps(patch).encode() if patch is not None else None)
    with client.open(req,timeout=9) as response:return json.load(response)

def build_slot(key, target, x, u, pvc, harnesses, receipt):
    """One sandbox's storage, gate and browser binding. Only a gated slot
    mounts (and so requires) the gate and audit claims; a generic slot
    (toolGate: false) binds its workspace volume alone."""
    base=target["base"]
    slot={"workspace":pvc("workspace-"+base,False),"resources":x["resources"]}
    if target.get("toolGate", True):
        gate={"ownerLogin":u,"trusted":pvc("saw-gate-"+base,True),"audit":pvc("saw-audit-"+base,False)}
        if x.get("auditReceipts"):
            # Fail-closed: each approved tool action waits for the writer's signed receipt.
            gate["receiptKey"]=receipt(base)
        else:
            gate["localAudit"]=True  # best-effort log on the sandbox's own audit volume
        slot["toolGate"]=gate
        if x.get("lifecycleVersion") == 1 and target.get("modelInput"):
            slot["toolGate"]["modelSelector"] = True
        if key in harnesses:
            slot["toolGate"]["harness"] = harnesses[key]
    elif key in harnesses or target["ui"] or target.get("modelInput"):
        raise ValueError("a harness, UI or model selection needs the tool gate")
    if target["ui"]:
        host="-".join((u,target["workspace"],target["sandbox"],"ui"))
        slot["browser"]={"ownerLogin":u,"origin":"https://"+host+".apps."+x["domain"]}
    return slot
def once(x):
    u,r,sub,ident=x["user"],x["registration"],x["subject"],x["installation"]
    conf=x.get("confidential")
    if conf is not None and (not isinstance(conf,dict) or conf.get("registrationID")!=r):
        raise ValueError("confidential approval must match the workspace registration")
    ns,t,hist="saw-"+u,x.get("controlNamespace","saw-ctl-"+r),"saw-history-"+r
    runtime=x.get("kataRuntimeClass")
    mode="kata" if runtime else "container"
    def obj(kind,name,namespace=ns):
        if kind=="runtimeclass" and runtime and name in (runtime["name"],x.get("supervisorRuntimeClass")):
            return api("/apis/node.k8s.io/v1/runtimeclasses/"+name)
        if kind=="namespace":return api("/api/v1/namespaces/"+name)
        plural={"persistentvolumeclaim":"persistentvolumeclaims","configmap":"configmaps"}[kind]
        return api("/api/v1/namespaces/"+namespace+"/"+plural+"/"+name)
    nsobj=obj("namespace",ns)["metadata"]
    if nsobj["labels"].get("saw.redhat.com/runtime-owner")!=ident or nsobj.get("deletionTimestamp"):raise ValueError("namespace ownership")
    if nsobj["labels"].get("saw.redhat.com/control-namespace", "saw-ctl-"+r)!=t:raise ValueError("control namespace ownership")
    if x.get("autoApprove"):
        # autoApprove publishes the first observation once. A rerun (new chart
        # inputs) must not compare it with today's, which includes the running
        # workspace; the reconciler still rejects later boundary changes.
        published=api(f"/api/v1/namespaces/{t}/configmaps/saw-portal-enrollment")
        binding=(published.get("data") or {}).get("binding.json")
        enrolled=json.loads(binding) if binding else {}
        if ((published["metadata"].get("labels") or {}).get("saw.redhat.com/runtime-owner")==ident
                and binding and enrolled.get("registration")==r):
            previous=enrolled.get("intent",{}).get("bindings",{}).get("confidential")
            if previous!=conf:
                raise ValueError("confidential enrollment must match the registration approval")
            print("Registration "+r+" is already enrolled",flush=True)
            return
    if runtime:
        try:
            runtime_class=obj("runtimeclass",runtime["name"])
        except urllib.error.HTTPError as exc:
            if exc.code == 404:raise PreflightError("RuntimeClassUnavailable") from None
            raise
        try:
            configs=api("/apis/kataconfiguration.openshift.io/v1/kataconfigs")["items"]
        except urllib.error.HTTPError as exc:
            if exc.code == 404:raise PreflightError("SandboxedContainersUnavailable") from None
            raise
        nodes=api("/api/v1/nodes")["items"]
        try:
            cluster_version=api("/apis/config.openshift.io/v1/clusterversions/version")
        except urllib.error.HTTPError as exc:
            if exc.code == 404:raise PreflightError("ClusterVersionUnavailable") from None
            raise
        api_readiness={}
        api_readiness["sandboxedOperator"]=sandboxed_operator_ready(
            api(OSC_SUBSCRIPTIONS_PATH).get("items"), api(OSC_CSVS_PATH).get("items"))
        for name in ("kataconfigs.kataconfiguration.openshift.io", "sandboxes.agents.x-k8s.io",
                     "externalsecrets.external-secrets.io", "adminnetworkpolicies.policy.networking.k8s.io"):
            try:
                api_readiness[name]=crd_established(api("/apis/apiextensions.k8s.io/v1/customresourcedefinitions/"+name))
            except urllib.error.HTTPError as exc:
                if exc.code == 404:api_readiness[name]=False
                else:raise
        try:
            admission_discovery=api("/apis/admissionregistration.k8s.io/v1")
        except urllib.error.HTTPError as exc:
            if exc.code == 404:admission_discovery={}
            else:raise
        api_readiness["admissionregistration.k8s.io/v1"] = api_resources_available(
            admission_discovery, "admissionregistration.k8s.io/v1",
            ("validatingadmissionpolicies", "validatingadmissionpolicybindings"))
        verify_kata_platform(x, runtime_class, configs, nodes, api_readiness, cluster_version)
        if x.get("supervisorRuntimeClass"):
            # A separate supervisor class (a confidential peer pod) must exist before
            # the gateway is told to use it; its pods fail closed without it anyway.
            try:obj("runtimeclass",x["supervisorRuntimeClass"])
            except urllib.error.HTTPError as exc:
                if exc.code == 404:raise PreflightError("SupervisorRuntimeClassUnavailable") from None
                raise
    if x.get("confidential"):
        from saw_kubernetes.confidential import verify_runtime, credential_bindings, verify_launches
        conf = x["confidential"]
        if not runtime or x.get("supervisorRuntimeClass") != conf["runtimeClass"]["name"]:
            raise ValueError("confidential supervisor placement required")
        verify_runtime(conf["runtimeClass"], obj("runtimeclass", x["supervisorRuntimeClass"]), conf["hardware"])
        credential_bindings({"confidential": conf, "mode": mode, "ownerID": ident, "ownerSubject": sub})
        verify_launches(conf, x.get("confidentialSupervisors"), x["targets"], u)
    cfg=dict(namespace=ns,namespaceUID=nsobj["uid"],ownerID=ident,mode=mode,trustedNamespace=t,registration=r,
             governanceNamespace=x["governance"],gateway=u,slotKeys=sorted(x["targets"]))
    if runtime: cfg["workloadRuntimeClass"]=runtime["name"]
    if runtime and x.get("supervisorRuntimeClass"): cfg["supervisorRuntimeClass"]=x["supervisorRuntimeClass"]
    elif x.get("supervisorRuntimeClass"): raise ValueError("a supervisor RuntimeClass needs kata placement")
    if x.get("confidential"): cfg["confidential"] = x["confidential"]
    cache={}
    def get(p):
        if p not in cache:cache[p]=api(p)
        return cache[p]
    approved=capture(cfg,get)["approved"]  # health, admission and network checks always run
    profile=obj("configmap","saw-bom-profiles")
    if not x.get("autoApprove"):
        # Reviewed sites compare the live boundary and BOM with the operator's approval.
        # autoApprove (an explicit cluster setting) publishes this first observation instead;
        # later changes to the enrolled boundary still fail closed.
        verify_contract(cfg,get,x["reference"])
        if digest(profile["data"])!=x["profileSHA256"]:raise ValueError("unapproved BOM")
    def pvc(name,ro):
        return dict(claimName=name,uid=obj("persistentvolumeclaim",name)["metadata"]["uid"],readOnly=ro)
    harnesses = {}
    if "harness-index.yaml" in profile["data"]:
        from saw_kubernetes.core import shared
        from saw_kubernetes.harness import binding_for, read_bundles
        documents, raw, index = shared.split_bom_files(profile["data"])
        bundles = read_bundles(raw, index)
        harnesses = {ws.name+"/"+sb.name: binding_for(sb, bundles)
                     for _, ws in shared.enabled_workspaces(shared.parse_profiles(documents))
                     for sb in ws.sandboxes if sb.enabled and sb.harness_ref}
    slots={key: build_slot(key, target, x, u, pvc, harnesses,
                           lambda base: receipt_key(base,hist,"/writer-ca/service-ca.crt"))
           for key, target in x["targets"].items()}
    bindings=dict(ownerID=ident,namespace=ns,namespaceUID=nsobj["uid"],ownerSubject=sub,mode=mode,
       gatewayVersion=x["gatewayVersion"],bindings=slots)
    if runtime:
        bindings.update(workloadRuntimeClass=runtime["name"],workloadRuntimeClassUID=runtime["uid"],
                        workloadRuntimeClassDigest=runtime["sha256"])
    if x.get("confidential"): bindings["confidential"] = x["confidential"]
    if x.get("credentialBindings"):
        bindings["credentialBindings"] = x["credentialBindings"]
    if x.get("customInferenceURL"):
        bindings["customInferenceURL"] = x["customInferenceURL"]
    if x.get("modelInputs"):
        bindings["modelInputs"]=x["modelInputs"]
    plan=compile_profile_files(profile["data"],bindings)
    KubernetesResourceVerifier(obj,lambda _:None)(plan)  # same snapshot verified above
    intent=json.loads(build_intent(profile,bindings,name="saw-runtime-intent",generation=1,pin_plan=True)["data"]["intent.json"])
    public_ca=read_public_ca(t,u,ident,get)
    ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT).load_verify_locations(cadata=public_ca)
    result=json.dumps(dict(registration=r,approved=approved,intent=intent,gatewayCA=public_ca),sort_keys=True)
    path=f"/api/v1/namespaces/{t}/configmaps/saw-portal-enrollment"
    current=api(path)
    if current["metadata"]["labels"].get("saw.redhat.com/runtime-owner")!=ident:raise ValueError("publication ownership")
    if current.get("data",{}).get("binding.json",result)!=result:raise ValueError("existing enrollment differs")
    # Immutable after publication. Neither the tenant nor the portal has write access.
    api(path,{"metadata":{"resourceVersion":current["metadata"]["resourceVersion"]},"immutable":True,"data":{"binding.json":result}})
    print("Published reviewed registration "+r,flush=True)

if __name__=="__main__":
    x=json.loads(Path("/bootstrap/config.json").read_text())
    for n in range(100):
        try:once(x);break
        except PreflightError as exc:
            print("Kata preflight failed: "+exc.reason,flush=True)
            raise SystemExit(1)
        except Exception as exc:
            # Never log an API body, credential, or other input.
            detail = format_http_error(exc) if isinstance(exc, urllib.error.HTTPError) else type(exc).__name__
            print("Waiting for reviewed inputs: "+detail+(" "+str(exc)[:120] if type(exc).__name__=="BoundaryError" else ""),flush=True)
            if n==99:raise SystemExit(1)
            time.sleep(5)
