"""scripts/apf-bundle.py: translation, signing and the bundle layout APF reads."""
import base64
import hashlib
import importlib.util
import io
import shutil
import subprocess
import tarfile
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "apf-bundle.py"

pytest.importorskip("cryptography")


def load_script(policy_dir=None, apf_dir=None, seed=None):
    """The script as a module; with paths, it works on copies under tmp."""
    spec = importlib.util.spec_from_file_location(f"apf_bundle_{id(seed)}", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    if policy_dir is not None:
        if not Path(policy_dir).exists():
            shutil.copytree(ROOT / "charts" / "governance-policy", policy_dir)
        mod.ROOT = Path(policy_dir).parent
        mod.POLICY_DIR = Path(policy_dir)
        mod.APF_DIR = Path(apf_dir)
        mod.BUNDLE = mod.APF_DIR / "bundle.tar.gz"
        mod.PUBKEY = mod.APF_DIR / "apf.pub"
        mod.SEED = Path(seed)
    return mod


class Args:
    def __init__(self, **kw):
        self.force = self.bump = self.integrity_only = False
        self.__dict__.update(kw)


@pytest.fixture
def work(tmp_path):
    mod = load_script(tmp_path / "governance-policy", tmp_path / "chart" / "files" / "apf",
                      tmp_path / "keys" / "apf.seed")
    mod.cmd_keygen(Args())
    return mod


def members(mod):
    return mod.unpack(mod.BUNDLE)


def manifest(mod):
    body, sig = mod.split_signed(members(mod)["manifest.yaml"].decode())
    return yaml.safe_load(body), sig, body


def test_keygen_keeps_the_seed_out_of_the_chart(work):
    assert work.SEED.stat().st_mode & 0o777 == 0o600
    assert not list(work.APF_DIR.glob("*.seed"))
    assert work.PUBKEY.read_text().splitlines()[-1].startswith("ed25519:")
    with pytest.raises(SystemExit):
        work.cmd_keygen(Args())          # no silent key replacement


def test_bundle_layout_matches_the_apf_chart(work):
    work.cmd_build(Args())
    with tarfile.open(work.BUNDLE, "r:gz") as tar:
        names = tar.getnames()
    # The chart's init container untars as non-root: no "./" entries.
    assert not [n for n in names if n.startswith(("./", "/"))]
    profiles = sorted(p.name for p in (work.POLICY_DIR / "profiles").glob("*.yaml")
                      if not work.unsupported(yaml.safe_load(p.read_text())))
    values = yaml.safe_load((work.POLICY_DIR / "values.yaml").read_text())
    profiles += [f"{pid}.yaml" for pid in values["deploymentProfiles"]]
    assert sorted(n.removeprefix("bundle/") for n in names) == sorted(["manifest.yaml", "sandbox/default-policy.yaml"]
                                   + [f"provider-profiles/{p}" for p in profiles])


def test_manifest_lists_every_member_with_its_digest(work):
    work.cmd_build(Args())
    files = members(work)
    doc, sig, _ = manifest(work)
    assert doc["apiVersion"] == "nvidia.agent-policy-fabric.policy/v1alpha1"
    assert doc["kind"] == "PolicyBundle" and doc["policy_revision"] == 1
    listed = {m["path"]: m["sha256"] for m in doc["manifest"]}
    assert set(listed) == set(files) - {"manifest.yaml"}
    for path, digest in listed.items():
        assert hashlib.sha256(files[path]).hexdigest() == digest
    assert sig["schema"] == "YamlSigilSignature.v1alpha1"
    assert sig["alg"] == "ED25519_PUREEDDSA_RAW_RS64_CANONICAL"
    assert sig["keyid"] == "apf-dev"


def test_signature_covers_the_manifest_bytes(work):
    """apf-compile genfixture signs the manifest document's bytes (up to and
    including its last newline) and appends the signature document."""
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    work.cmd_build(Args())
    _, sig, body = manifest(work)
    assert body.endswith("\n")
    pub = Ed25519PublicKey.from_public_bytes(work.read_key(work.PUBKEY))
    raw = base64.urlsafe_b64decode(sig["signature"] + "==")
    pub.verify(raw, body.encode())
    assert "=" not in sig["signature"]      # unpadded base64url
    assert work.verify(policy_dir=work.POLICY_DIR) == []


def test_translation_keeps_what_openshell_needs(work):
    work.cmd_build(Args())
    files = members(work)
    policy = yaml.safe_load(files["sandbox/default-policy.yaml"])
    source = yaml.safe_load((work.POLICY_DIR / "policy.yaml").read_text())
    assert (policy["apiVersion"], policy["kind"]) == ("nvidia.agent-policy-fabric.sandbox/v1alpha1", "SandboxPolicy")
    assert policy["spec"]["filesystem"] == source["filesystem_policy"]
    assert policy["spec"]["process"] == source["process"]
    assert policy["spec"]["landlock"] == source["landlock"]
    # No network_middlewares: that is tier 2, which SAW does not run.
    assert "network_middlewares" not in policy["spec"]

    openai = yaml.safe_load(files["provider-profiles/openai.yaml"])
    assert openai["kind"] == "Provider" and openai["metadata"]["name"] == "openai"
    assert openai["spec"]["type"] == "openai"
    # OpenShell 0.1.x: no inference routing, so the profile names the host and
    # the binaries that may call it.
    assert [e["host"] for e in openai["spec"]["endpoints"]] == ["api.openai.com"]
    assert "/usr/bin/node-*" in openai["spec"]["binaries"]
    assert openai["spec"]["credentials"][0] == {
        "name": "api_key", "envVars": ["OPENAI_API_KEY"], "required": True,
        "style": "bearer", "header": "authorization",
        "source": {"kind": "host-env", "name": "OPENAI_API_KEY"}}
    # A profile without provider_type: its id is the type users create.
    brave = yaml.safe_load(files["provider-profiles/brave.yaml"])
    assert brave["spec"]["type"] == "brave"
    assert brave["spec"]["binaries"][0] == "/usr/bin/curl"


def test_the_policy_carries_the_agent_driver_config_rules(work):
    """The default policy keeps the two existing VM mount combinations."""
    policy = yaml.safe_load(work.members()["sandbox/default-policy.yaml"])
    rule = policy["spec"]["driver_config"]
    assert rule == {
        "deny_templates": True,
        "allowed": [
            {"require_role": "openshell-admin", "drivers": ["podman"], "max_mounts": 2,
             "mounts": [
                 {"type": "volume", "source_prefix": "saw-gate-",
                  "target": "/sandbox/.saw/trusted", "read_only": True},
                 {"type": "volume", "source_prefix": "saw-audit-",
                  "target": "/sandbox/.saw/audit", "read_only": False}]},
            {"require_role": "openshell-admin", "drivers": ["podman"], "max_mounts": 3,
             "mounts": [
                 {"type": "volume", "source_prefix": "saw-harness-",
                  "target": "/sandbox/harness", "read_only": True},
                 {"type": "volume", "source_prefix": "saw-gate-",
                  "target": "/sandbox/.saw/trusted", "read_only": True},
                 {"type": "volume", "source_prefix": "saw-audit-",
                  "target": "/sandbox/.saw/audit", "read_only": False}]},
        ],
    }


def test_kubernetes_bundle_adds_the_operator_pvc_rules_without_changing_vm_rules(work):
    work.cmd_build(Args())
    original = yaml.safe_load(members(work)["sandbox/default-policy.yaml"])["spec"]["driver_config"]
    assert work.verify() == []
    work.cmd_build(Args(include_kubernetes=True))
    policy = yaml.safe_load(members(work)["sandbox/default-policy.yaml"])["spec"]["driver_config"]
    assert policy["deny_templates"]
    *vm, kubernetes = policy["allowed"]
    assert vm == original["allowed"]
    assert kubernetes == {
        "require_role": "saw:gateway-operator", "drivers": ["kubernetes"], "max_mounts": 5,
        "mounts": [
            {"type": "volume", "source_prefix": "workspace-", "target": "/sandbox/workspace", "read_only": False},
            {"type": "volume", "source_prefix": "saw-gate-", "target": "/sandbox/.saw/trusted", "read_only": True},
            {"type": "volume", "source_prefix": "saw-audit-", "target": "/sandbox/.saw/audit", "read_only": False},
            {"type": "volume", "source_prefix": "saw-gate-", "target": "/sandbox/harness", "read_only": True},
            {"type": "volume", "source_prefix": "workspace-", "target": "/sandbox/briefing", "read_only": False},
        ],
    }
    assert work.verify() == []


GMAIL = {
    "id": "gmail",
    "credentials": [{
        "name": "access_token", "env_vars": ["GMAIL_ACCESS_TOKEN"], "required": True,
        "auth_style": "bearer", "header_name": "authorization",
        "refresh": {"strategy": "oauth2_refresh_token",
                    "token_url": "https://oauth2.googleapis.com/token",
                    "refresh_before_seconds": 300, "max_lifetime_seconds": 3600,
                    "material": [{"name": "client_id"}, {"name": "client_secret", "secret": True},
                                 {"name": "refresh_token", "secret": True}]}}],
    "endpoints": [{"host": "gmail.googleapis.com", "port": 443}],
}


def test_an_expiring_token_gets_an_oauth2_refresh_source(work):
    """host-env is a static value, so a Google access token served that way
    stops working after about an hour (seen live). APF must mint and refresh
    it: oauth2 with the refresh-token grant, from the profile's material."""
    (work.POLICY_DIR / "profiles" / "gmail.yaml").write_text(yaml.safe_dump(GMAIL))
    gmail = yaml.safe_load(work.members()["provider-profiles/gmail.yaml"])
    assert gmail["spec"]["credentials"][0]["source"] == {
        "kind": "oauth2", "grant": "refresh-token",
        "tokenUrl": "https://oauth2.googleapis.com/token", "refreshBeforeSeconds": 300, "maxLifetimeSeconds": 3600,
        "parameters": {"client_id": "GMAIL_CLIENT_ID", "client_secret": "GMAIL_CLIENT_SECRET",
                       "refresh_token": "GMAIL_REFRESH_TOKEN"}}


def test_a_static_token_stays_host_env(work):
    """No refresh, or an optional one (a Slack xoxb- token never expires)."""
    slack = {**GMAIL, "id": "slack", "credentials": [{
        **GMAIL["credentials"][0], "name": "api_token", "env_vars": ["SLACK_BOT_TOKEN", "SLACK_TOKEN"],
        "refresh": {**GMAIL["credentials"][0]["refresh"], "token_url": "https://slack.com/api/oauth.v2.access"}}]}
    (work.POLICY_DIR / "profiles" / "slack.yaml").write_text(yaml.safe_dump(slack))
    files = work.members()
    source = yaml.safe_load(files["provider-profiles/slack.yaml"])["spec"]["credentials"][0]["source"]
    assert source == {"kind": "host-env", "name": "SLACK_BOT_TOKEN"}
    nvidia = yaml.safe_load(files["provider-profiles/nvidia.yaml"])["spec"]["credentials"][0]
    assert nvidia["source"] == {"kind": "host-env", "name": nvidia["envVars"][0]}


def test_profiles_apf_cannot_express_stay_out(work, capsys):
    """Query-auth credentials have no place for the parameter name in APF, and
    OpenShell rejects the whole catalog without it (seen live with gemini)."""
    work.cmd_build(Args())
    assert "provider-profiles/gemini.yaml" not in members(work)
    assert "leaving out gemini.yaml: credential 'api_key' uses query auth" in capsys.readouterr().err
    assert "provider-profiles/nvidia.yaml" in members(work)
    assert work.verify(policy_dir=work.POLICY_DIR) == []


def test_providers_use_only_fields_apf_accepts(work):
    """APF 0.2.0 refuses the whole bundle on an unknown field, e.g.
    'spec: unknown field `category`, expected one of type, endpoints,
    binaries, credentials' (seen live)."""
    work.cmd_build(Args())
    files = members(work)
    for path, data in files.items():
        if not path.startswith("provider-profiles/"):
            continue
        doc = yaml.safe_load(data)
        assert set(doc) == {"apiVersion", "kind", "metadata", "spec"}, path
        assert set(doc["metadata"]) <= {"name", "title", "description"}, path
        assert set(doc["spec"]) <= {"type", "endpoints", "binaries", "credentials"}, path
        for cred in doc["spec"].get("credentials", []):
            assert set(cred) <= {"name", "envVars", "required", "style", "header", "source"}, path


def test_rebuild_is_idempotent_and_bumps_the_revision_on_change(work, capsys):
    work.cmd_build(Args())
    first = work.BUNDLE.read_bytes()
    work.cmd_build(Args())
    assert work.BUNDLE.read_bytes() == first
    assert "up to date" in capsys.readouterr().out
    (work.POLICY_DIR / "profiles" / "brave.yaml").write_text(
        (work.POLICY_DIR / "profiles" / "brave.yaml").read_text().replace("display_name: Brave Search", "display_name: Brave"))
    assert work.verify(policy_dir=work.POLICY_DIR) == [
        "out of date with charts/governance-policy; run `make apf-bundle`"]
    work.cmd_build(Args())
    assert manifest(work)[0]["policy_revision"] == 2
    assert work.verify(policy_dir=work.POLICY_DIR) == []


def test_verify_catches_tampering(work):
    work.cmd_build(Args())
    files = members(work)
    files["provider-profiles/github.yaml"] = files["provider-profiles/github.yaml"].replace(
        b"access: read-only", b"access: read-write", 1)
    work.BUNDLE.write_bytes(work.pack(files))
    assert work.verify(policy_dir=work.POLICY_DIR, check_current=False) == [
        "provider-profiles/github.yaml: sha256 mismatch"]


def test_build_refuses_a_seed_for_another_public_key(work, tmp_path):
    other = load_script(tmp_path / "governance-policy", tmp_path / "other", tmp_path / "keys" / "other.seed")
    other.cmd_keygen(Args())
    work.SEED = other.SEED
    with pytest.raises(SystemExit, match="does not match"):
        work.cmd_build(Args())


def test_build_re_signs_after_a_new_key(work):
    """keygen --force with an unchanged policy: the bundle must be re-signed,
    not reported up to date with the old key's signature."""
    work.cmd_build(Args())
    assert manifest(work)[0]["policy_revision"] == 1
    work.cmd_keygen(Args(force=True))
    assert work.verify(check_current=False) == [
        "signature does not verify against the committed public key"]
    work.cmd_build(Args())
    assert work.verify(policy_dir=work.POLICY_DIR) == []
    assert manifest(work)[0]["policy_revision"] == 2


def test_build_skips_an_unchanged_bundle(work, capsys):
    work.cmd_build(Args())
    before = work.BUNDLE.read_bytes()
    work.cmd_build(Args())
    assert work.BUNDLE.read_bytes() == before
    assert "up to date" in capsys.readouterr().out


def git(cwd, *args):
    subprocess.run(["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@t", *args],
                   check=True, capture_output=True)


@pytest.fixture
def repo(work):
    git(work.ROOT, "init", "-q")
    return work


def commit(mod, msg):
    git(mod.ROOT, "add", "-A", str(mod.APF_DIR))
    git(mod.ROOT, "commit", "-q", "-m", msg)


def test_reverting_the_bundle_fails_the_check(repo):
    """Catch a reversion before the runtime rejects it."""
    repo.cmd_build(Args())
    commit(repo, "r1")
    old = repo.BUNDLE.read_bytes()
    repo.cmd_build(Args(bump=True))
    commit(repo, "r2")
    assert repo.history_problems() == []
    repo.BUNDLE.write_bytes(old)                         # git revert of the bundle
    [problem] = repo.history_problems()
    assert "working tree: policy_revision 1 does not go above 2" in problem
    commit(repo, "revert")
    assert repo.history_problems()                       # still flagged once committed


def test_build_after_a_revert_goes_above_history(repo):
    repo.cmd_build(Args())
    commit(repo, "r1")
    old = repo.BUNDLE.read_bytes()
    repo.cmd_build(Args(bump=True))
    commit(repo, "r2")
    repo.BUNDLE.write_bytes(old)
    repo.cmd_build(Args())                               # same policy, but must not stay at 1
    assert manifest(repo)[0]["policy_revision"] == 3
    commit(repo, "r3")
    # 1, 2, 3: the revert never reached a commit, so history is clean.
    assert repo.history_problems() == []


def test_keygen_force_tightens_the_seed_permissions(work):
    work.SEED.chmod(0o644)
    work.cmd_keygen(Args(force=True))
    assert work.SEED.stat().st_mode & 0o777 == 0o600


ENDPOINT = {"host": "x.example.com", "port": 443, "protocol": "rest", "enforcement": "enforce"}


def test_the_deployment_values_file_is_signed_too(work):
    """overrides/governance-profiles.yaml is merged over the chart's values as
    Argo CD does (maps merge, lists replace), so the bundle carries what the
    interceptor's ConfigMap serves."""
    overrides = work.ROOT / "overrides" / "governance-profiles.yaml"
    overrides.parent.mkdir(parents=True, exist_ok=True)
    overrides.write_text(yaml.safe_dump({"deploymentProfiles": {
        "custom-inference": {"endpoints": [dict(ENDPOINT, host="models.example.org")]},
        "github-demo": {"id": "github-demo", "endpoints": [dict(ENDPOINT, host="api.github.com")]},
    }}))
    work.cmd_build(Args())
    files = members(work)
    custom = yaml.safe_load(files["provider-profiles/custom-inference.yaml"])
    assert [e["host"] for e in custom["spec"]["endpoints"]] == ["models.example.org"]
    assert custom["spec"]["credentials"], "the chart's credentials survive the merge"
    assert "provider-profiles/github-demo.yaml" in files
    assert work.verify(policy_dir=work.POLICY_DIR) == []


def test_helm_merge_matches_helm(work):
    base = {"a": {"b": 1, "c": [1, 2]}, "d": 1}
    assert work.helm_merge(base, {"a": {"c": [3]}, "d": None}) == {"a": {"b": 1, "c": [3]}}


def test_deployment_profiles_are_in_the_bundle(work):
    """The ConfigMap serves profiles/*.yaml and deploymentProfiles; APF
    serves the same set (custom-inference is the chart's default)."""
    work.cmd_build(Args())
    files = members(work)
    values = yaml.safe_load((work.POLICY_DIR / "values.yaml").read_text())
    for pid, profile in values["deploymentProfiles"].items():
        doc = yaml.safe_load(files[f"provider-profiles/{pid}.yaml"])
        assert doc["kind"] == "Provider" and doc["metadata"]["name"] == pid
        assert doc["spec"]["type"] == pid
        assert doc["spec"]["endpoints"] == profile["endpoints"]
    assert work.verify(policy_dir=work.POLICY_DIR) == []


def test_a_changed_deployment_profile_needs_a_re_signed_bundle(work):
    work.cmd_build(Args())
    path = work.POLICY_DIR / "values.yaml"
    path.write_text(path.read_text().replace("api.inference.example.com", "models.example.org"))
    assert work.verify(policy_dir=work.POLICY_DIR) != []
    work.cmd_build(Args())
    doc = yaml.safe_load(members(work)["provider-profiles/custom-inference.yaml"])
    assert doc["spec"]["endpoints"][0]["host"] == "models.example.org"


@pytest.mark.parametrize("profiles, error", [
    ({"production-inference": {"id": "production-inference", "endpoints": [ENDPOINT]}},
     "at most 19 characters"),
    ({"slack": {"id": "slack", "endpoints": [ENDPOINT]}}, "a shipped profile has this id"),
    ({"mine": {"id": "other", "endpoints": [ENDPOINT]}}, "its id must be 'mine'"),
    ({"mine": {"id": "mine"}}, "endpoints are required"),
    ({"mine": {"id": "mine", "endpoints": [{"host": "x"}]}}, r"endpoints\[0\]: port is required"),
])
def test_a_bad_deployment_profile_stops_the_build(work, profiles, error):
    """The same rules as the chart's template, so a bundle never carries a
    profile the ConfigMap would refuse."""
    path = work.POLICY_DIR / "values.yaml"
    path.write_text(yaml.safe_dump({"deploymentProfiles": profiles}))
    with pytest.raises(SystemExit, match=error):
        work.cmd_build(Args())


def test_profile_ids_must_match_file_names(work):
    path = work.POLICY_DIR / "profiles" / "brave.yaml"
    path.write_text(path.read_text().replace("id: brave", "id: brave-search"))
    with pytest.raises(SystemExit, match="id must match"):
        work.cmd_build(Args())


# -- scripts/governance-apf.sh (quickstart) ---------------------------------------

import os  # noqa: E402
import subprocess  # noqa: E402


def run_quickstart(tmp_path, **env):
    full = {"PATH": os.environ["PATH"], "HOME": str(tmp_path), **env}
    return subprocess.run(["bash", str(ROOT / "scripts" / "governance-apf.sh")],
                          capture_output=True, text=True, env=full)


def test_quickstart_requires_a_workspace(tmp_path):
    result = run_quickstart(tmp_path, OPENSHELL_SAW_NAME="")
    assert result.returncode != 0
    assert "OPENSHELL_SAW_NAME is required" in result.stderr


def test_middleware_is_signed_for_exact_inspected_hosts(work):
    profiles = yaml.safe_load((work.POLICY_DIR / "profiles" / "github.yaml").read_text())
    host = next(e["host"] for e in profiles["endpoints"] if e["protocol"] == "rest")
    (work.POLICY_DIR / "apf-middleware-hosts.yaml").write_text(yaml.safe_dump([host]))
    rules = work.POLICY_DIR / "apf-rules"
    rules.mkdir()
    (rules / "control.yaml").write_text("kind: PolicyRule\n")
    work.cmd_build(Args())
    files = members(work)
    policy = yaml.safe_load(files["sandbox/default-policy.yaml"])
    [middleware] = policy["spec"]["network_middlewares"].values()
    assert middleware["endpoints"] == {"include": [host]}
    assert middleware["on_error"] == "fail_closed"
    assert files["rules/control.yaml"] == b"kind: PolicyRule\n"
    assert work.verify() == []


@pytest.mark.parametrize("host", ["*.github.com", "unlisted.example.com"])
def test_middleware_cannot_expand_network_policy(work, host):
    (work.POLICY_DIR / "apf-middleware-hosts.yaml").write_text(yaml.safe_dump([host]))
    with pytest.raises(SystemExit, match="existing, inspected REST hosts"):
        work.cmd_build(Args())
