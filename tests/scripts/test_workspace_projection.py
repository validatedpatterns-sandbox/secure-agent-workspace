"""The portal adapter and other installation entry points share one projection."""
import copy
import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location("shared_workspace", ROOT / "charts/saw-users/files/workspace.py")
workspace = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(workspace)
CATALOG = json.loads((ROOT / "charts/saw-users/files/profile-catalog.json").read_text())["profiles"]


def inputs():
    owner = dict(name="alice", ownerSubject="11111111-1111-4111-8111-111111111111",
                 installationID="22222222-2222-4222-8222-222222222222", registration="a"*16,
                 profiles=["data-science"], values={"deployment": {"mode": "container"}},
                 lifecycleVersion=1, initialModelInputs={"inference.model": "first"},
                 modelInputs={"inference.model": "second"}, desiredState="Running", restartGeneration=2)
    site = dict(subject=owner["ownerSubject"], auditReceipts=True,
                automaticEnrollment={"approvedProfiles": {"data-science": "b"*64}},
                profileImageOverrides={"data-science": {"default": {"notebook": "example/agent@sha256:"+"c"*64}}})
    return owner, site


def test_projection_uses_catalog_targets_and_preserves_callers_inputs():
    owner, site = inputs()
    before = copy.deepcopy((owner, site))
    result = workspace.project_workspace(owner, {"defaults": {}}, site, CATALOG)
    projected = result["containerSites"]["alice"]
    assert set(projected["targets"]) == {"default/notebook", "cuda-dev/cuda-sandbox"}
    assert projected["modelInputs"] == {"inference.model": "first"}
    assert projected["requestedModels"] == {"inference.model": "second"}
    assert projected["restartGeneration"] == 2
    assert projected["selectedDigest"] == "b"*64
    assert result["users"][0]["imageOverrides"] == site["profileImageOverrides"]["data-science"]
    assert (owner, site) == before
    assert "enrollment" not in projected


@pytest.mark.parametrize("mode", ["container", "kata"])
@pytest.mark.parametrize("site_override", [None, {}, {"notebook": "example/site-agent@sha256:" + "d" * 64}])
def test_user_image_override_matches_the_admission_target(mode, site_override):
    owner, site = inputs()
    owner["values"]["deployment"]["mode"] = mode
    owner["imageOverrides"] = {"notebook": "example/owner-agent@sha256:" + "e" * 64}
    site.pop("profileImageOverrides")
    if site_override is not None:
        site["profileImageOverrides"] = {"data-science": site_override}
    if mode == "kata":
        site["kataRuntimeClass"] = {"name": "saw-kata", "uid": owner["installationID"],
                                    "sha256": "f" * 64}
    before = copy.deepcopy((owner, site))

    result = workspace.project_workspace(owner, {}, site, CATALOG)

    # The BOM chart consumes the user map; admission consumes the slot image.
    # These must agree before an immutable boundary can be enrolled.
    effective = site_override or owner["imageOverrides"]
    assert result["users"][0]["imageOverrides"] == effective
    targets = result["containerSites"]["alice"]["targets"]
    assert targets["default/notebook"]["image"] == effective["notebook"]
    original = workspace.sandbox_targets("alice", owner["registration"], CATALOG["data-science"])
    assert targets["cuda-dev/cuda-sandbox"]["image"] == original["cuda-dev/cuda-sandbox"]["image"]
    assert (owner, site) == before


@pytest.mark.parametrize("fault", ["subject", "profile", "identity", "endpoint"])
def test_projection_rejects_unbound_input(fault):
    owner, site = inputs()
    if fault == "subject": site["subject"] = "replacement-owner"
    if fault == "profile": owner["profiles"] = ["personal-assistant"]
    if fault == "identity": del owner["installationID"]
    if fault == "endpoint": owner["customInferenceURL"] = "https://unexpected.example/v1"
    with pytest.raises(workspace.WorkspaceError):
        workspace.project_workspace(owner, {}, site, CATALOG)


def test_legacy_vm_remains_vm_and_reserved_modes_never_fall_back():
    result = workspace.project_workspace({"name": "alice"}, {}, {}, CATALOG)
    assert result["users"][0]["values"]["deployment"]["mode"] == "vm"
    for mode in ("unknown", "confidential"):
        with pytest.raises(workspace.WorkspaceError, match="unsupported"):
            workspace.project_workspace({"name": "alice", "values": {"deployment": {"mode": mode}}}, {}, {}, CATALOG)


def test_packaged_projector_is_exactly_the_canonical_source():
    assert (ROOT / "charts/openshell-rhdh/files/workspace.py").read_bytes() == Path(SPEC.origin).read_bytes()


def test_disabling_enrollment_cannot_silently_prune_an_existing_runtime():
    owner, site = inputs()
    site["automaticEnrollment"]["enabled"] = False
    observed = {"immutable": True, "metadata": {"labels": {"saw.redhat.com/runtime-owner": owner["installationID"]}},
                "data": {"binding.json": "{}"}}
    with pytest.raises(workspace.WorkspaceError, match="cannot disable"):
        workspace.project_workspace(owner, {}, site, CATALOG, lambda _: observed)
    projected = workspace.project_workspace(owner, {}, site, CATALOG, lambda _: {})
    assert "enrollment" not in projected["containerSites"]["alice"]


def test_foundation_requires_no_synthetic_approval_hash():
    owner, site = inputs()
    site["automaticEnrollment"] = {"enabled": False}
    result = workspace.project_workspace(owner, {}, site, CATALOG, lambda _: {})
    assert not result["containerSites"]["alice"]["selectedDigest"]
    site["automaticEnrollment"]["enabled"] = True
    with pytest.raises(workspace.WorkspaceError):
        workspace.project_workspace(owner, {}, site, CATALOG, lambda _: {})


def auto_site(owner):
    return dict(subject=owner["ownerSubject"], auditReceipts=True, automaticEnrollment={
        "autoApprove": True, "revision": "main", "image": "example/runtime@sha256:" + "d"*64,
        "buildNamespace": "saw-builds", "relay": {"revision": "main"}})


def published(owner, subject=None):
    intent = {"bindings": {"ownerID": owner["installationID"], "namespace": "saw-" + owner["name"],
                           "ownerSubject": subject or owner["ownerSubject"]},
              "profileRef": {"name": "saw-bom-profiles", "sha256": "e"*64}}
    binding = {"registration": owner["registration"], "intent": intent,
               "approved": {"observed": "f"*64}, "gatewayCA": "ca"}
    return {"immutable": True, "metadata": {"labels": {"saw.redhat.com/runtime-owner": owner["installationID"]}},
            "data": {"binding.json": json.dumps(binding)}}


def test_auto_approve_needs_no_reference_or_profile_digest():
    owner, _ = inputs()
    result = workspace.project_workspace(owner, {}, auto_site(owner), CATALOG, lambda _: {})
    projected = result["containerSites"]["alice"]
    assert not projected["selectedDigest"] and "enrollment" not in projected


def test_auto_approve_accepts_the_observed_enrollment_but_still_binds_the_owner():
    owner, _ = inputs()
    projected = workspace.project_workspace(owner, {}, auto_site(owner), CATALOG,
                                            lambda _: published(owner))["containerSites"]["alice"]
    assert projected["enrollment"]["approved"] == {"observed": "f"*64}
    assert projected["enrollment"]["revision"] == "main"
    with pytest.raises(workspace.WorkspaceError, match="does not belong"):
        workspace.project_workspace(owner, {}, auto_site(owner), CATALOG,
                                    lambda _: published(owner, subject="33333333-3333-4333-8333-333333333333"))


def test_multi_ui_projection_validates_each_control_namespace_subject():
    owner, _ = inputs()
    site = auto_site(owner)
    prefix = f"/api/v1/namespaces/saw-ctl-{owner['registration']}/configmaps/"
    publication = published(owner)
    targets = workspace.sandbox_targets(owner["name"], owner["registration"], CATALOG["data-science"])
    subjects = {slot["subjectMap"]: f"33333333-3333-4333-8333-33333333333{i}"
                for i, slot in enumerate(targets.values()) if slot["ui"]}
    assert len(subjects) == 2
    objects = {prefix + "saw-portal-enrollment": publication}
    for name, subject in subjects.items():
        objects[prefix + name] = {**publication, "data": {"subject": subject}}
    projected = workspace.project_workspace(owner, {}, site, CATALOG, objects.get)["containerSites"]["alice"]
    assert projected["subjects"] == subjects
    assert {target["relayID"] for target in projected["targets"].values()} == {
        target["relayID"] for target in targets.values()}

    path = prefix + next(iter(subjects))
    objects[path]["data"]["subject"] = owner["ownerSubject"]
    with pytest.raises(workspace.WorkspaceError, match="invalid relay subject"):
        workspace.project_workspace(owner, {}, site, CATALOG, objects.get)


def test_custom_inference_uses_the_owners_own_url():
    owner, _ = inputs()
    owner.update(profiles=["custom-inference"])
    for key in ("lifecycleVersion", "initialModelInputs", "modelInputs", "desiredState", "restartGeneration"):
        owner.pop(key)
    owner["modelInputs"] = {"inference.model": "org/model"}
    site = auto_site(owner)
    # No site-level URL: the entry names its own; the governance profile approves the host at run time.
    with pytest.raises(workspace.WorkspaceError, match="set customInferenceURL"):
        workspace.project_workspace(owner, {}, site, CATALOG, lambda _: {})
    owner["customInferenceURL"] = "https://api.inference.example/v1"
    result = workspace.project_workspace(owner, {}, site, CATALOG, lambda _: {})
    projected = result["containerSites"]["alice"]
    assert projected["customInferenceURL"] == "https://api.inference.example/v1"
    assert "profileBoundaries" not in projected or "custom-inference" not in projected["profileBoundaries"]
    assert "reference" not in projected["automaticEnrollment"]
    assert result["users"][0]["webSearch"] == {"enabled": False}  # dedicated endpoint, as in the portal
    for bad in ("http://api.inference.example/v1", "https://api.inference.example/v2",
                "https://api.inference.example:8443/v1", "https://10.0.0.1/v1",
                "https://-api.inference.example/v1", "https://api-.inference.example/v1"):
        owner["customInferenceURL"] = bad
        with pytest.raises(workspace.WorkspaceError, match="HTTPS base URL ending in /v1"):
            workspace.project_workspace(owner, {}, site, CATALOG, lambda _: {})
    owner["customInferenceURL"] = "https://api.inference.example/v1"
    del owner["modelInputs"]
    with pytest.raises(workspace.WorkspaceError, match="set modelInputs.inference.model"):
        workspace.project_workspace(owner, {}, site, CATALOG, lambda _: {})


@pytest.mark.parametrize("receipts", [False, None])
def test_mutable_models_are_rejected_before_reading_enrollment_without_receipts(receipts):
    owner, site = inputs()
    site.pop("auditReceipts")
    if receipts is not None:
        site["auditReceipts"] = receipts
    def unexpected_read(_):
        pytest.fail("invalid audit configuration must be rejected before enrollment reads")
    with pytest.raises(workspace.WorkspaceError, match="model selection requires auditReceipts=true"):
        workspace.project_workspace(owner, {}, site, CATALOG, unexpected_read)
    # Fixed models keep the default best-effort audit path.
    owner.pop("lifecycleVersion")
    result = workspace.project_workspace(owner, {}, site, CATALOG)
    assert all("modelInput" not in target for target in result["containerSites"]["alice"]["targets"].values())


def test_a_generic_sandbox_with_a_custom_inference_provider_needs_the_url():
    # A generic sandbox bound to custom-inference has no endpoint input, but
    # the provider's Secret and the runtime plan still need the URL.
    catalog = copy.deepcopy(CATALOG)
    generic = copy.deepcopy(catalog["custom-inference"])
    for ws in generic["workspaces"]:
        ws["sandboxes"] = [{"name": "coder", "type": "generic", "enabled": True,
                            "image": "example/coder@sha256:" + "e"*64, "uiRoute": False,
                            "harnessRequired": False}]
    catalog["generic-coder"] = generic
    owner, _ = inputs()
    owner.update(profiles=["generic-coder"])
    for key in ("lifecycleVersion", "initialModelInputs", "modelInputs", "desiredState", "restartGeneration"):
        owner.pop(key)
    site = auto_site(owner)
    with pytest.raises(workspace.WorkspaceError, match="set customInferenceURL"):
        workspace.project_workspace(owner, {}, site, catalog, lambda _: {})
    owner["customInferenceURL"] = "https://api.inference.example/v1"
    result = workspace.project_workspace(owner, {}, site, catalog, lambda _: {})
    assert result["containerSites"]["alice"]["customInferenceURL"] == "https://api.inference.example/v1"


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


def test_a_null_secret_providers_entry_does_not_crash_the_projection():
    catalog = copy.deepcopy(CATALOG)
    catalog["data-science"].setdefault("secrets", {})["extra"] = {"providers": None}
    owner, _ = inputs()
    result = workspace.project_workspace(owner, {}, auto_site(owner), catalog, lambda _: {})
    assert "customInferenceURL" not in result["containerSites"]["alice"]


def _opencode_owner(**lifecycle):
    owner, _ = inputs()
    owner.update(profiles=["opencode"], customInferenceURL="https://api.inference.example/v1")
    for key in ("lifecycleVersion", "initialModelInputs", "modelInputs", "desiredState", "restartGeneration"):
        owner.pop(key)
    owner.update(lifecycle)
    return owner


def test_model_lifecycle_is_only_for_gated_sandboxes():
    # coder (generic) reads inference.model but has no tool gate: its model
    # is part of its compiled setup command, fixed for the registration.
    assert CATALOG["opencode"]["workspaces"][0]["sandboxes"][0]["modelInput"] == "inference.model"
    assert not workspace.model_lifecycle_supported(CATALOG["opencode"])
    assert workspace.model_lifecycle_supported(CATALOG["custom-inference"])
    targets = workspace.sandbox_targets("bob", "a"*16, CATALOG["opencode"], model_lifecycle=True)
    assert targets["default/coder"]["toolGate"] is False
    assert "modelInput" not in targets["default/coder"]


def test_a_generic_sandbox_model_is_fixed_at_registration():
    owner = _opencode_owner(lifecycleVersion=1, initialModelInputs={"inference.model": "org/model"},
                            modelInputs={"inference.model": "org/model"}, desiredState="Running",
                            restartGeneration=0)
    with pytest.raises(workspace.WorkspaceError, match="takes its model at registration"):
        workspace.project_workspace(owner, {}, auto_site(owner), CATALOG, lambda _: {})
    # Receipts do not change that: there is no gate to publish a new model.
    site = auto_site(owner)
    site["auditReceipts"] = True
    with pytest.raises(workspace.WorkspaceError, match="takes its model at registration"):
        workspace.project_workspace(owner, {}, site, CATALOG, lambda _: {})


def test_a_fixed_model_generic_sandbox_projects_without_a_gate_or_receipts():
    owner = _opencode_owner(modelInputs={"inference.model": "org/model"})
    site = auto_site(owner)
    site["auditReceipts"] = False
    result = workspace.project_workspace(owner, {}, site, CATALOG, lambda _: {})
    projected = result["containerSites"]["alice"]
    assert projected["targets"]["default/coder"]["toolGate"] is False
    assert "modelInput" not in projected["targets"]["default/coder"]
    assert projected["modelInputs"] == {"inference.model": "org/model"}
    assert "lifecycleVersion" not in projected


def test_only_an_endpoint_profile_takes_a_custom_inference_url():
    owner, _ = inputs()
    owner["customInferenceURL"] = "https://api.inference.example/v1"
    with pytest.raises(workspace.WorkspaceError, match="only a profile with an endpoint input"):
        workspace.project_workspace(owner, {}, auto_site(owner), CATALOG, lambda _: {})


def test_reviewed_site_still_rejects_an_unreviewed_enrollment():
    owner, _ = inputs()
    site = auto_site(owner)
    site["automaticEnrollment"].update(autoApprove=False, reference={"other": "0"*64},
                                       approvedProfiles={"data-science": "e"*64})
    with pytest.raises(workspace.WorkspaceError, match="invalid published enrollment"):
        workspace.project_workspace(owner, {}, site, CATALOG, lambda _: published(owner))


@pytest.mark.parametrize("mode", ["vm", "container"])
def test_operator_revision_pin_is_shared_and_does_not_change_repository(mode):
    owner, site = inputs()
    owner["values"]["deployment"]["mode"] = mode
    # Registration fields are not an authority to select source code.
    owner["workspaceRevisions"] = {"alice": "c"*40}
    owner["values"]["global"] = {"targetRevision": "tenant-branch", "repoURL": "https://foreign.example/repo"}
    defaults = {"global": {"repoURL": "https://approved.example/repo", "targetRevision": "site-main"},
                "workspaceRevisions": {"alice": "a"*40, "bob": "b"*40}}
    before = copy.deepcopy((owner, defaults, site))
    result = workspace.project_workspace(owner, defaults, site, CATALOG)
    assert result["global"] == {"repoURL": defaults["global"]["repoURL"], "targetRevision": "a"*40}
    assert "workspaceRevisions" not in result
    assert (owner, defaults, site) == before
    del defaults["workspaceRevisions"]["alice"]
    assert workspace.project_workspace(owner, defaults, site, CATALOG)["global"] == defaults["global"]


@pytest.mark.parametrize("pins", [None, [], {"alice": "main"}, {"alice": "a"*39},
    {"alice": "A"*40}, {"alice": {"repoURL": "https://foreign.example/repo", "revision": "a"*40}},
    {"../alice": "a"*40}, {"alice": 123}])
def test_revision_pin_requires_operator_mapping_of_owner_to_full_commit(pins):
    with pytest.raises(workspace.WorkspaceError, match="workspaceRevisions"):
        workspace.project_workspace({"name": "alice"}, {"workspaceRevisions": pins}, {}, CATALOG)


def test_kata_requires_reviewed_placement_and_reuses_the_same_targets():
    owner, site = inputs()
    targets = workspace.project_workspace(owner, {}, site, CATALOG)["containerSites"]["alice"]["targets"]
    owner["values"]["deployment"]["mode"] = "kata"
    with pytest.raises(workspace.WorkspaceError, match="RuntimeClass"):
        workspace.project_workspace(owner, {}, site, CATALOG)
    site["kataRuntimeClass"] = {"name": "saw-kata", "uid": owner["installationID"], "sha256": "f"*64}
    actual = workspace.project_workspace(owner, {}, site, CATALOG)["containerSites"]["alice"]
    assert actual["targets"] == targets
    assert actual["kataRuntimeClass"] == site["kataRuntimeClass"]
    owner["values"]["deployment"]["mode"] = "container"
    with pytest.raises(workspace.WorkspaceError, match="Kata approval"):
        workspace.project_workspace(owner, {}, site, CATALOG)


def test_generic_sandboxes_enroll_without_a_tool_gate():
    # A generic sandbox has no OpenClaw tool hook; agent sandboxes keep theirs.
    profile = copy.deepcopy(CATALOG["data-science"])
    for ws in profile["workspaces"]:
        for sb in ws["sandboxes"]:
            sb["enabled"] = sb["type"] in ("openclaw", "generic")
    targets = workspace.sandbox_targets("alice", "a" * 16, profile)
    by_type = {sb["type"]: f'{ws["name"]}/{sb["name"]}' for ws in profile["workspaces"]
               for sb in ws["sandboxes"] if sb["enabled"]}
    assert targets[by_type["generic"]]["toolGate"] is False
    assert "toolGate" not in targets[by_type["openclaw"]]
