"""The two-profile demo (docs/demo-two-profiles.md): the personal assistant
over on-cluster sources in a VM workspace, and opencode in a container
workspace limited to one GitHub repository."""

import base64
import copy
import importlib.util
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
HELM = shutil.which("helm")
pytestmark = pytest.mark.skipif(not HELM, reason="helm is not installed")
GLOBAL = {"clusterDomain": "cluster.example.com", "repoURL": "https://github.com/example/saw",
          "targetRevision": "test", "vpArgoNamespace": "vp-gitops"}


def helm(chart, values, *args):
    return subprocess.run([HELM, "template", "t", str(ROOT / chart), "-f", "-", *args],
                          input=json.dumps(values), text=True, capture_output=True)


def render(chart, values, *args):
    result = helm(chart, values, *args)
    assert result.returncode == 0, result.stderr
    return [d for d in yaml.safe_load_all(result.stdout) if d]


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# -- personal assistant (VM) ---------------------------------------------------

def test_demo_assistant_harness_gets_the_owner_scope_from_saw_users():
    users = render("charts/saw-users", {"global": GLOBAL, "users": [
        {"name": "alice", "profiles": ["demo-assistant"], "vaultPrefix": "secret/data/hub/saw-alice"}]},
        "-f", str(ROOT / "overrides/saw-container-defaults.yaml"))
    apps = {d["spec"]["source"]["path"].rsplit("/", 1)[-1]: d for d in users if d["kind"] == "Application"}
    helm_values = apps["saw-bom"]["spec"]["source"]["helm"]
    bom_values = helm_values.get("valuesObject") or yaml.safe_load(helm_values["values"])
    assert bom_values["demoAssistant"] == {"clusterDomain": "cluster.example.com",
                                           "demoId": "alice", "tenantUser": "alice"}
    assert bom_values["harnessEnabled"] is True
    secrets_values = apps["pattern-secrets"]["spec"]["source"]["helm"]
    secrets = (secrets_values.get("valuesObject") or yaml.safe_load(secrets_values["values"]))["secrets"]
    assert {"mailpit", "mattermost", "calendar", "inference"} <= set(secrets)

    bom = render("charts/saw-bom", bom_values)
    data = next(d["data"] for d in bom if d["kind"] == "ConfigMap")
    files = json.loads(base64.b64decode(data["harness__demo-assistant__map"]))
    config_hash = next(h for h, rel in files.items() if rel == "config.json")
    config = json.loads(base64.b64decode(data[f"harness__demo-assistant__{config_hash}"]))
    assert config == bom_values["demoAssistant"]
    assert {"mcp/briefing-lib.mjs", "mcp/briefing-writer.mjs"} <= set(files.values())


def test_demo_assistant_harness_requires_its_scope():
    result = helm("charts/saw-bom", {"profiles": ["demo-assistant"], "harnessEnabled": True})
    assert result.returncode != 0
    assert "demoAssistant is required" in result.stderr


def test_other_profiles_get_no_demo_scope():
    users = render("charts/saw-users", {"global": GLOBAL, "users": [{"name": "alice", "profiles": ["data-science"]}]},
                   "-f", str(ROOT / "overrides/saw-container-defaults.yaml"))
    bom = next(d for d in users if d["kind"] == "Application" and d["spec"]["source"]["path"].endswith("saw-bom"))
    helm_values = bom["spec"]["source"]["helm"]
    assert "demoAssistant" not in (helm_values.get("valuesObject") or yaml.safe_load(helm_values["values"]))


def test_the_demo_needs_no_installer_entries():
    """The harness declares its own tool actions (applied on VMs and in
    containers), so neither tool policy nor the installer names anything of
    the demo."""
    harness = yaml.safe_load((ROOT / "charts/saw-bom/harness/demo-assistant/harness.yaml").read_text())
    declared = {f"{s['name']}__{t['name']}": t["action"]
                for s in harness["spec"]["mcpServers"] for t in s.get("tools", [])}
    assert declared == {"mailpit_reader__saw_read_email": "allow", "mattermost_reader__saw_read_chat": "allow",
                        "calendar_reader__saw_read_calendar": "allow", "briefing_writer__save_briefing": "allow"}
    for path in ("charts/governance-policy/tool-actions.yaml", "charts/openshell-saw/files/installer/tool-actions.yaml"):
        text = (ROOT / path).read_text()
        assert not any(tool in text for tool in declared), path
    installer = (ROOT / "charts/openshell-saw/files/installer/apply_bom.py").read_text()
    assert "mattermost" not in installer and "mailpit" not in installer


def test_demo_source_profiles_carry_a_header_credential_and_read_only_endpoints():
    for name, env in (("mailpit", "MAILPIT_AUTHORIZATION"), ("calendar", "CALENDAR_AUTHORIZATION"),
                      ("mattermost", "MM_TOKEN")):
        profile = yaml.safe_load((ROOT / "demo/profiles" / f"{name}.yaml").read_text())
        assert env in profile["credentials"][0]["env_vars"]
        assert all(e["host"].endswith(".apps.CLUSTER_DOMAIN") and e["access"] == "read-only"
                   for e in profile["endpoints"])


@pytest.mark.parametrize("chart", ["mailpit", "radicale"])
def test_demo_source_auth_is_optional_and_from_a_secret(chart):
    plain = render(f"demo/charts/{chart}", {})
    assert "saw-demo-sources-auth" not in json.dumps(plain)
    authed = render(f"demo/charts/{chart}", {"auth": {"secretName": "saw-demo-sources-auth"}})
    assert "saw-demo-sources-auth" in json.dumps(authed)


# -- opencode (container) -------------------------------------------------------

def test_generic_sandboxes_get_no_tool_gate_target():
    workspace = load("charts/saw-users/files/workspace.py", "saw_workspace")
    catalog = json.loads((ROOT / "charts/saw-users/files/profile-catalog.json").read_text())["profiles"]
    developer = workspace.sandbox_targets("bob", "a" * 16, catalog["demo-developer"])
    assert developer["default/coder"]["toolGate"] is False
    assistant = workspace.sandbox_targets("alice", "b" * 16, catalog["data-science"])
    assert all("toolGate" not in t for t in assistant.values())


def enrolled(target, slot):
    site = copy.deepcopy(yaml.safe_load((ROOT / "tests/fixtures/container-site.yaml").read_text())
                         ["portal"]["containerSites"]["alice"])
    site["targets"] = {"default/coder": target}
    site["selectedDigest"] = "a" * 64
    site["enrollment"] = dict(
        registration="a8cb6cbd0eb62f31", image="ghcr.io/example/runtime@sha256:" + "b" * 64,
        buildNamespace="builds", revision="1" * 40, approved={},
        intent={"profileRef": {"name": "saw-bom-profiles"}, "bindings": {
            "ownerID": "802fe583-9329-54b6-b5b4-7be58ec171f3", "ownerSubject": site["subject"],
            "namespace": "saw-alice", "namespaceUID": "uid", "mode": "container",
            "bindings": {"default/coder": slot}}})
    return helm("charts/saw-portal-container", dict(
        site=site, owner="alice", ownerSubject=site["subject"], registration="a8cb6cbd0eb62f31",
        installationID="802fe583-9329-54b6-b5b4-7be58ec171f3", intentGeneration=1,
        vaultPrefix="secret/data/hub/saw-alice", **{"global": GLOBAL}),
        "--namespace", "saw-alice", "--api-versions", "agents.x-k8s.io/v1beta1",
        "--api-versions", "policy.networking.k8s.io/v1alpha1/AdminNetworkPolicy",
        "--api-versions", "admissionregistration.k8s.io/v1/ValidatingAdmissionPolicy")


def test_generic_slot_enrolls_without_gate_preparation():
    target = {"workspace": "default", "sandbox": "coder", "ui": False, "image": "x", "base": "alice",
              "relayID": "a8cb6cbd0eb62f31", "subjectMap": "saw-portal-relay-subject", "toolGate": False}
    result = enrolled(target, {"workspace": {"claimName": "workspace-alice"}})
    assert result.returncode == 0, result.stderr
    docs = [d for d in yaml.safe_load_all(result.stdout) if d]
    assert not [d for d in docs if d["kind"] == "Job" and d["metadata"]["name"].startswith("saw-gate-preparation")]
    gated = enrolled(target, {"workspace": {"claimName": "workspace-alice"},
                              "toolGate": {"trusted": {"claimName": "saw-gate-alice"},
                                           "audit": {"claimName": "saw-audit-alice"},
                                           "ownerLogin": "alice", "localAudit": True}})
    assert gated.returncode != 0 and "takes no tool gate" in gated.stderr


def test_agent_slot_still_requires_its_gate():
    target = {"workspace": "default", "sandbox": "coder", "ui": False, "image": "x", "base": "alice",
              "relayID": "a8cb6cbd0eb62f31", "subjectMap": "saw-portal-relay-subject"}
    result = enrolled(target, {"workspace": {"claimName": "workspace-alice"}})
    assert result.returncode != 0 and "invalid storage binding" in result.stderr


def test_github_profile_reaches_one_repository_without_graphql_merge_or_delete():
    profile = deployment_profiles()["github-demo"]
    # Published by the deployment (a deploymentProfiles entry of the
    # governance-policy chart), not shipped: the container runtime accepts it
    # without a new image.
    assert not (ROOT / "charts/openshell-saw/files/provider-profiles/github-demo.yaml").exists()
    assert not (ROOT / "charts/governance-policy/profiles/github-demo.yaml").exists()
    assert profile["id"] == "github-demo"
    assert len(profile["credentials"]) == 1 and profile["credentials"][0]["env_vars"][0] == "GH_TOKEN"
    for endpoint in profile["endpoints"]:
        assert endpoint["enforcement"] == "enforce" and "access" not in endpoint
        prefix = "/repos/REPLACE-ME/github-demo" if endpoint["host"] == "api.github.com" else "/REPLACE-ME/github-demo"
        for rule in endpoint["rules"]:
            allow = rule["allow"]
            assert allow["path"] == prefix or allow["path"].startswith(prefix + ("/" if "repos" in prefix else "")), allow
            assert allow["method"] in {"GET", "POST", "PATCH"}
            assert not allow["path"].endswith("/merge") and "graphql" not in allow["path"]
            # Exact segments or a single-segment `*` after the repository, never
            # `**`, and never a wildcard as the last segment of the repository
            # prefix: no allowed path can carry `../<other repository>`.
            rest = allow["path"][len(prefix):].split("/")[1:]
            assert "**" not in allow["path"], allow
            assert all(part == "*" or "*" not in part for part in rest), allow
            assert not rest or rest[0] != "*", allow
    assert {e["host"] for e in profile["endpoints"]} == {"api.github.com", "github.com"}
    reads = {r["allow"]["path"].removeprefix("/repos/REPLACE-ME/github-demo") or "/"
             for r in profile["endpoints"][0]["rules"] if r["allow"]["method"] == "GET"}
    assert reads == {"/", "/issues", "/issues/*", "/issues/*/comments", "/labels", "/pulls", "/pulls/*",
                     "/actions/runs", "/actions/runs/*", "/actions/runs/*/jobs",
                     "/check-runs/*/annotations"}


def test_the_boundary_check_probes_the_one_repository_rule():
    script = (ROOT / "demo/github-demo/scripts/boundary-check.sh").read_text()
    assert "--path-as-is" in script
    for probe in ('similar name, same owner', 'a read not on the list', '* is one segment',
                  'dot segments to', 'encoded dot segments', 'encoded slash'):
        assert f'probe "{probe}' in script, probe


DEPLOYMENT_PROFILES = "overrides/governance-profiles.yaml"


def deployment_profiles(root=ROOT):
    return yaml.safe_load((root / DEPLOYMENT_PROFILES).read_text())["deploymentProfiles"]


def _demo_sources_copy(tmp_path):
    """A repository copy holding what `demo-sources.sh github` reads and writes."""
    root = tmp_path / "repo"
    for rel in ["demo/demo-sources.sh", DEPLOYMENT_PROFILES]:
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(ROOT / rel, root / rel)
    shutil.copytree(ROOT / "demo/github-demo", root / "demo/github-demo")
    return root


def test_the_demo_repository_is_a_placeholder_until_github_profile_names_it(tmp_path):
    for path in [ROOT / DEPLOYMENT_PROFILES,
                 *(ROOT / "demo/github-demo").rglob("*")]:
        if path.is_file():
            assert "sauagarwa" not in path.read_text(errors="ignore"), path
    root = _demo_sources_copy(tmp_path)
    for repo in ["acme/kudos", "other-org/github-demo"]:  # a second run replaces the first
        result = subprocess.run(["bash", str(root / "demo/demo-sources.sh"), "github-profile", repo],
                                capture_output=True, text=True)
        assert result.returncode == 0, result.stderr
        text = (root / DEPLOYMENT_PROFILES).read_text()
        assert "REPLACE-ME/github-demo" not in text
        if repo != "acme/kudos":
            assert "acme/kudos" not in text
        github = deployment_profiles(root)["github-demo"]
        paths = [r["allow"]["path"] for e in github["endpoints"] for r in e["rules"]]
        assert paths and all(p.startswith((f"/repos/{repo}", f"/{repo}")) for p in paths), paths
    bad = subprocess.run(["bash", str(root / "demo/demo-sources.sh"), "github-profile", "not a repo"],
                         capture_output=True, text=True)
    assert bad.returncode != 0 and "owner/name" in bad.stderr


def test_profiles_writes_the_source_profiles_into_deployment_profiles(tmp_path):
    """`demo-sources.sh profiles` renders mailpit, mattermost and calendar for
    the cluster domain into deploymentProfiles; a second run (a new domain)
    replaces them and leaves the other profiles as they were."""
    root = _demo_sources_copy(tmp_path)
    shutil.copytree(ROOT / "demo/profiles", root / "demo/profiles")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    oc = bindir / "oc"
    before = deployment_profiles(root)["github-demo"]
    for domain in ("one.example.com", "two.example.com"):
        oc.write_text(f"#!/bin/sh\necho apps.{domain}\n")
        oc.chmod(0o755)
        result = subprocess.run(["bash", str(root / "demo/demo-sources.sh"), "profiles"],
                                capture_output=True, text=True,
                                env={"PATH": f"{bindir}:/usr/bin:/bin", "HOME": str(tmp_path)})
        assert result.returncode == 0, result.stderr
        profiles = deployment_profiles(root)
        assert set(profiles) == {"github-demo", "mailpit", "mattermost", "calendar"}
        assert profiles["github-demo"] == before
        for name in ("mailpit", "mattermost", "calendar"):
            assert profiles[name]["id"] == name
            hosts = {e["host"] for e in profiles[name]["endpoints"]}
            assert hosts and all(domain in h or h.endswith(".svc") or "." not in h or "cluster.local" in h
                                 for h in hosts), hosts
    assert "one.example.com" not in (root / DEPLOYMENT_PROFILES).read_text()


def test_github_creates_and_populates_an_empty_repository(tmp_path):
    root = _demo_sources_copy(tmp_path)
    bindir, log, pushed = tmp_path / "bin", tmp_path / "gh.log", tmp_path / "pushed"
    bindir.mkdir()
    # gh: the repository is missing (then empty); every other call succeeds.
    (bindir / "gh").write_text(f"""#!/bin/sh
echo "$*" >> {log}
case "$*" in
  "api repos/acme/kudos"|"api repos/acme/kudos/commits?per_page=1") exit 1 ;;
  *"--input -"*) cat > /dev/null ;;
esac
exit 0
""")
    # git: everything real except the push, which keeps a copy of what it would send.
    real_git = shutil.which("git")
    (bindir / "git").write_text(f"""#!/bin/sh
if [ "$1" = "-C" ] && [ "$3" = "push" ]; then cp -R "$2" {pushed}; exit 0; fi
exec {real_git} "$@"
""")
    for tool in ("gh", "git"):
        (bindir / tool).chmod(0o755)
    env = {"PATH": f"{bindir}:/usr/bin:/bin", "HOME": str(tmp_path),
           "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com"}
    result = subprocess.run(["bash", str(root / "demo/demo-sources.sh"), "github", "acme/kudos"],
                            capture_output=True, text=True, env=env)
    assert result.returncode == 0, result.stderr
    calls = log.read_text()
    assert "repo create acme/kudos --public" in calls
    assert calls.count("api repos/acme/kudos/issues -f title=Feature") == 2
    assert "repos/acme/kudos/branches/main/protection" in calls
    # The pushed content names the repository, and the policy allows only it.
    agents = (pushed / "AGENTS.md").read_text()
    assert "acme/kudos" in agents and "REPLACE-ME" not in agents
    assert not any("REPLACE-ME" in p.read_text(errors="ignore") for p in pushed.rglob("*") if p.is_file())
    assert "/repos/acme/kudos/issues" in (root / DEPLOYMENT_PROFILES).read_text()


def test_developer_profile_configures_opencode_and_has_no_package_registry():
    sandbox = yaml.safe_load((ROOT / "charts/saw-bom/profiles/demo-developer/default/sandbox.yaml").read_text())
    coder = sandbox["spec"]["sandboxes"][0]
    assert coder["type"] == "generic" and "env" not in coder
    # The opencode profile's setup (opencode's model), plus git's placeholder
    # auth for the demo repository. The general opencode profile is unchanged
    # and has no GitHub provider, so its workspaces need no new credential.
    opencode = yaml.safe_load((ROOT / "charts/saw-bom/profiles/opencode/default/sandbox.yaml").read_text())
    assert coder["inference"] == opencode["spec"]["sandboxes"][0]["inference"]
    assert coder["setup"] == {"before": [{"source": "scripts/configure-opencode.sh"}]}
    assert "github-demo" not in opencode["spec"]["sandboxes"][0]["providers"]
    script = "default/scripts/configure-opencode.sh"
    mine = (ROOT / "charts/saw-bom/profiles/demo-developer" / script).read_text()
    assert mine.startswith((ROOT / "charts/saw-bom/profiles/opencode" / script).read_text())
    assert "x-access-token:" in mine and "Authorization: Basic" in mine
    # No profile the deployment publishes lets a sandbox download packages.
    registries = {"pypi.org", "files.pythonhosted.org", "registry.npmjs.org"}
    chart = yaml.safe_load((ROOT / "charts/governance-policy/values.yaml").read_text())
    for pid, doc in {**chart["deploymentProfiles"], **deployment_profiles()}.items():
        assert not registries & {e.get("host") for e in doc.get("endpoints") or []}, pid
    for profile in ("demo-developer", "opencode"):
        providers = (ROOT / f"charts/saw-bom/profiles/{profile}/default/providers.yaml").read_text()
        assert "packages-readonly" not in providers, profile


def test_the_image_carries_the_demo_repository_test_packages():
    """The agent cannot install packages, so images/saw-opencode installs the
    demo repository's pinned requirements (hash-locked) and rg (checksummed
    release tarball) at build time."""
    lock = (ROOT / "images/saw-opencode/requirements-demo.txt").read_text()
    pinned = {line.split(" ")[0] for line in lock.splitlines() if "==" in line and not line.startswith(" ")}
    for name in ("requirements.txt", "requirements-dev.txt"):
        for line in (ROOT / "demo/github-demo" / name).read_text().splitlines():
            if line and not line.startswith(("#", "-r")):
                assert line.strip() in pinned, f"{name}: {line} is not in requirements-demo.txt"
    assert lock.count("--hash=sha256:") >= len(pinned)
    containerfile = (ROOT / "images/saw-opencode/Containerfile").read_text()
    assert "--require-hashes" in containerfile and "requirements-demo.txt" in containerfile
    assert "rg --version" in containerfile and "pytest --version" in containerfile
    assert 'echo "${rg_sum}  /tmp/rg.tgz" | sha256sum -c -' in containerfile


DEVELOPER_SETUP = ROOT / "charts/saw-bom/profiles/demo-developer/default/scripts/configure-opencode.sh"
SETUP_ENV = {"SAW_INFERENCE_BASE_URL": "https://llm.example.com/v1", "SAW_INFERENCE_MODEL": "qwen3-32b",
             "SAW_INFERENCE_KEY_ENV": "CUSTOM_INFERENCE_API_KEY"}


@pytest.mark.skipif(not shutil.which("node") or not shutil.which("git"), reason="needs node and git")
def test_the_developer_setup_configures_git_with_the_token_placeholder(tmp_path):
    placeholder = "openshell:resolve:env:v1_GH_TOKEN"
    env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path), **SETUP_ENV, "GH_TOKEN": placeholder}
    subprocess.run(["sh", str(DEVELOPER_SETUP)], env=env, check=True, capture_output=True, text=True)
    header = subprocess.run(["git", "config", "--global", "--get", "http.https://github.com/.extraheader"],
                            env=env, check=True, capture_output=True, text=True).stdout.strip()
    # GitHub's git endpoint refuses Bearer; the supervisor decodes Basic.
    encoded = base64.b64encode(f"x-access-token:{placeholder}".encode()).decode()
    assert header == f"Authorization: Basic {encoded}"


@pytest.mark.skipif(not shutil.which("node"), reason="needs node")
def test_the_developer_setup_leaves_git_alone_without_a_token(tmp_path):
    env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path), **SETUP_ENV}
    subprocess.run(["sh", str(DEVELOPER_SETUP)], env=env, check=True, capture_output=True, text=True)
    assert not (tmp_path / ".gitconfig").exists()


def test_the_demo_scripts_are_executable():
    """The README runs them directly (demo/demo-sources.sh github ...)."""
    for path in ("demo/demo-sources.sh", *(f"demo/github-demo/scripts/{n}" for n in
                 ("boundary-check.sh", "create-demo-issues.sh", "reset-demo.sh"))):
        assert os.access(ROOT / path, os.X_OK), path
