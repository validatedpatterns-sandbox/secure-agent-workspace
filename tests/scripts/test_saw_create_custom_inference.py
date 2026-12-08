"""scripts/openshell-saw-create.sh with fake oc/helm: ENDPOINT_URL goes into
the inference Secret's `url`, PROFILES selects the SAW-BOM profiles."""
import os
import base64
import json
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "openshell-saw-create.sh"
PROXY_IMAGE = "quay.io/example/saw-credential-proxy@sha256:" + "0" * 64


@pytest.fixture(autouse=True)
def proxy_image(monkeypatch):
    monkeypatch.setenv("CREDENTIAL_PROXY_IMAGE", PROXY_IMAGE)

FAKE_OC = r'''#!/usr/bin/env bash
echo "oc $*" >> "$FAKE_LOG"
if [[ "${KC_API_FAILURE:-}" == true && "$1" == get &&
      ( "$2" == keycloaks || "$2" == routes ) ]]; then
  echo "Error: Kubernetes API unavailable" >&2
  exit 2
fi
case "$1" in
  whoami) echo admin ;;
  # Secrets in the namespace: EXISTING_SECRETS, plus those this run creates.
  get) if [[ "$2" == namespace ]]; then
         [[ -n "${EXISTING_SECRETS:-}" ]] && echo "namespace/$3"
       elif [[ "$2" == ingress.config.openshift.io ]]; then
         printf '%s' "${FAKE_APPS_DOMAIN:-}"
       elif [[ "$2" == network.config ]]; then
         echo '{"status":{"clusterNetwork":[{"cidr":"10.232.0.0/14"}],"serviceNetwork":["172.231.0.0/16"]}}'
       elif [[ "$2" == service && "$3" == kubernetes ]]; then
         echo '{"spec":{"clusterIP":"172.231.0.1","ports":[{"port":443,"protocol":"TCP"}]}}'
       elif [[ "$2" == endpointslice ]]; then
         echo '{"items":[{"addressType":"IPv4","ports":[{"port":6443,"protocol":"TCP"}],"endpoints":[{"addresses":["10.10.10.10"],"conditions":{"ready":true}}]}]}'
       elif [[ "$2" == secret ]]; then
         if [[ " ${EXISTING_SECRETS:-} " == *" $3 "* ]]; then
           if [[ " $* " == *" -o json "* ]]; then
             if [[ "$3" == inference-openai ]]; then
               echo '{"metadata":{"namespace":"saw-cinf"},"data":{"provider":"b3BlbmFp","model":"Z3B0LTRv","api_key":"VEVTVC1LRVk=","client_secret":"c2VjcmV0"}}'
             else
               echo '{"metadata":{"namespace":"default"},"data":{}}'
             fi
           else
             echo "secret/$3"
           fi
         fi
       elif [[ "$2" == externalsecret ]]; then
         [[ " ${EXISTING_EXTERNAL_SECRETS:-} " == *" $3 "* ]] && echo "externalsecret/$3"
       elif [[ "$2" == keycloak ]]; then
         echo '{"items":[{"metadata":{"name":"openshell-keycloak"}}]}'
       elif [[ "$2" == secrets ]]; then
         if [[ -f "$FAKE_DIR/secrets" ]]; then
           sed 's#^#secret/#' "$FAKE_DIR/secrets"
         fi
         for name in ${EXISTING_SECRETS:-}; do printf 'secret/%s\n' "$name"; done
       fi ;;
  create) if [[ " $* " == *" -o json "* ]]; then
            python3 - "$@" <<'PY'
import sys, json, base64
from pathlib import Path
data = {}
for arg in sys.argv[1:]:
    if arg.startswith(("--from-file=", "--from-literal=")):
        option, pair = arg.split("=", 1)
        key, value = pair.split("=", 1)
        raw = Path(value).read_bytes() if option == "--from-file" else value.encode()
        data[key] = base64.b64encode(raw).decode()
print(json.dumps({"data": data}))
PY
          else echo "kind: Secret # $*"; fi
          [[ "$2" == secret ]] && echo "$4" >> "$FAKE_DIR/secrets" ;;
  patch) for arg in "$@"; do
           if [[ "$arg" == --patch-file=* ]]; then cat "${arg#--patch-file=}" >> "$FAKE_LOG"; fi
         done ;;
  apply) cat >> "$FAKE_LOG" ;;
esac
exit 0
'''
FAKE_HELM = r'''#!/usr/bin/env bash
echo "helm $*" >> "$FAKE_LOG"
prev=""
for a in "$@"; do
  if [[ "$prev" == "-f" && "$3" == "saw-bom" ]]; then cp "$a" "$FAKE_DIR/bom-values.yaml"; fi
  if [[ "$prev" == "-f" && "$3" == "cinf" ]]; then cp "$a" "$FAKE_DIR/saw-values.yaml"; fi
  prev="$a"
done
exit 0
'''


@pytest.fixture
def run(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, body in (("oc", FAKE_OC), ("helm", FAKE_HELM),
                       ("uv", "#!/bin/sh\nprintf '%s\\n' \"${SANDBOX_UI_VALUES:-[]}\"\n")):
        (bin_dir / name).write_text(body)
        (bin_dir / name).chmod(0o755)
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    (scripts / "keycloak-host.sh").write_text(
        '#!/bin/sh\nif [ -n "${LOCAL_KC_HOST:-}" ]; then echo "$LOCAL_KC_HOST"; else exit 1; fi\n')
    (scripts / "keycloak-host.sh").chmod(0o755)
    (scripts / "keycloak-users.sh").write_text(
        '#!/bin/sh\n'
        'printf "keycloak-users %s\\n" "$*" >> "$FAKE_LOG"\n'
        '[ "$1" = resolve-subject ] && [ "$2" = alice ] || exit 2\n'
        'printf "owner-subject-a\\n"\n'
    )
    (scripts / "keycloak-users.sh").chmod(0o755)
    log = tmp_path / "log"

    def _invoke(**env):
        unset_issuer = env.pop("UNSET_OIDC_ISSUER", False)
        if env.pop("REAL_KEYCLOAK_HELPER", False):
            (scripts / "keycloak-host.sh").unlink()
            (scripts / "keycloak-host.sh").symlink_to(ROOT / "scripts" / "keycloak-host.sh")
        full = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "FAKE_LOG": str(log),
                "FAKE_DIR": str(tmp_path), "OPENSHELL_SAW_NAME": "cinf", "SAW_NS": "saw-cinf",
                "SAW_CHART": "charts/openshell-saw",
                "OWNER": "alice", "OWNER_SUBJECT": "", "OIDC_ISSUER": "none",
                "OIDC_TOKEN_DIR": str(tmp_path / "oidc"), "SCRIPTS_DIR": str(scripts), **env,
                "GPU_ENABLED_OVERRIDE": str("GPU_ENABLED" in env).lower(),
                "GPU_COUNT_OVERRIDE": str("GPU_COUNT" in env).lower(),
                "GPU_DEVICE_NAME_OVERRIDE": str("GPU_DEVICE_NAME" in env).lower()}
        if unset_issuer:
            full.pop("OIDC_ISSUER")
        result = subprocess.run(["bash", str(SCRIPT)], env=full, cwd=ROOT, capture_output=True, text=True)
        return result, (log.read_text() if log.exists() else ""), tmp_path / "bom-values.yaml"

    def _run(**env):
        result, commands, bom_values = _invoke(**env)
        assert result.returncode == 0, result.stdout + result.stderr
        return commands, bom_values
    _run.invoke = _invoke
    return _run


@pytest.mark.parametrize("issuer", [None, ""])
def test_missing_issuer_fails_before_cluster_write(run, issuer):
    options = {"OIDC_ISSUER": issuer} if issuer is not None else {"UNSET_OIDC_ISSUER": True}
    result, commands, _ = run.invoke(REAL_KEYCLOAK_HELPER=True,
                                     PROVIDER="build", MODEL="m", API_KEY="k",
                                     KEYCLOAK_NS="missing-keycloak", **options)
    assert result.returncode != 0
    assert "no Keycloak found in namespace missing-keycloak" in result.stderr
    assert "resources created" not in result.stdout
    assert not any(line.startswith(("oc create", "oc apply", "oc label", "helm upgrade"))
                   for line in commands.splitlines())


def test_issuer_discovery_api_failure_stops_before_cluster_write(run):
    result, commands, _ = run.invoke(REAL_KEYCLOAK_HELPER=True,
                                     OIDC_ISSUER="", KC_API_FAILURE="true",
                                     PROVIDER="build", MODEL="m", API_KEY="k")
    assert result.returncode != 0
    assert "cannot query Keycloak" in result.stderr
    assert "resources created" not in result.stdout
    assert not any(line.startswith(("oc create", "oc apply", "oc label", "helm upgrade"))
                   for line in commands.splitlines())


def test_opt_out_overrides_values_and_prints_matching_configuration(run, tmp_path):
    values = tmp_path / "oidc.yaml"
    values.write_text(yaml.safe_dump({"oidc": {"enabled": True,
                                               "issuerUrl": "https://wrong.example.test"},
                                      "global": {"clusterDomain": "example.test"},
                                      "sandboxUi": [{"workspace": "default", "sandbox": "notebook",
                                                     "proxyPort": 18791, "forwardPort": 18789}]}))
    result, commands, _ = run.invoke(PROVIDER="build", MODEL="m", API_KEY="k",
                                     SAW_VALUES_FILE=str(values), OIDC_ISSUER="none")
    assert result.returncode == 0, result.stderr
    saw = next(line for line in commands.splitlines()
               if line.startswith("helm upgrade --install cinf charts/openshell-saw"))
    assert "oidc.enabled=false" in saw and "oidc.issuerUrl=" in saw
    assert "sandboxUi=[]" in saw
    assert "OIDC_ISSUER=none" in result.stdout
    assert "Dashboard:" not in result.stdout
    assert "openshell gateway login" not in result.stdout
    assert "make saw-status" in result.stdout


def test_opt_out_rejects_dashboard_before_cluster_write(run):
    result, commands, _ = run.invoke(PROVIDER="build", MODEL="m", API_KEY="k",
                                     OIDC_ISSUER="none", DASHBOARD="true")
    assert result.returncode != 0
    assert "DASHBOARD=true requires an OIDC issuer" in result.stderr
    assert "resources created" not in result.stdout
    assert not any(line.startswith(("oc create", "oc apply", "oc label", "helm upgrade"))
                   for line in commands.splitlines())


def test_local_issuer_summary_uses_selected_configuration(run):
    result, commands, _ = run.invoke(PROVIDER="build", MODEL="m", API_KEY="k",
                                     LOCAL_KC_HOST="keycloak.apps.test",
                                     KEYCLOAK_NS="custom-keycloak", OIDC_CLIENT_ID="custom-client",
                                     OIDC_ISSUER="")
    assert result.returncode == 0, result.stderr
    assert "oidc.enabled=true" in commands
    assert "OIDC_ISSUER=https://keycloak.apps.test/realms/openshell" in result.stdout
    assert "OIDC_CLIENT_ID=custom-client" in result.stdout
    assert "KEYCLOAK_NS=custom-keycloak" in result.stdout
    assert "Dashboard:" not in result.stdout
    assert "openshell gateway login" not in result.stdout


def test_summary_lists_enabled_sandbox_ui_routes(run):
    ui = '[{"workspace":"default","sandbox":"notebook","proxyPort":18791,"forwardPort":18789}]'
    result, _, _ = run.invoke(PROVIDER="build", MODEL="m", API_KEY="k",
                              OIDC_ISSUER="", LOCAL_KC_HOST="keycloak.apps.test",
                              SANDBOX_UI_VALUES=ui, FAKE_APPS_DOMAIN="apps.example.test")
    assert result.returncode == 0, result.stderr
    assert "make sandbox-ui" in result.stdout
    assert "make saw-gui" in result.stdout


def test_custom_endpoint_and_profile(run):
    log, bom_values = run(PROVIDER="openai", MODEL="m", API_KEY="k",
                          ENDPOINT_URL="https://vllm.models.svc:8443/v1", PROFILES="custom-inference")
    secret = next(line for line in log.splitlines() if line.startswith("oc create secret generic inference"))
    assert "--from-literal=url=https://vllm.models.svc:8443/v1" in secret
    assert "--from-literal=provider=openai" in secret
    assert yaml.safe_load(bom_values.read_text()) == {"profiles": ["custom-inference"]}


def test_several_profiles(run):
    _, bom_values = run(PROVIDER="build", MODEL="m", API_KEY="k", PROFILES="data-science, custom-inference")
    assert yaml.safe_load(bom_values.read_text()) == {"profiles": ["data-science", "custom-inference"]}


def test_defaults_are_unchanged(run):
    log, bom_values = run(PROVIDER="build", MODEL="m", API_KEY="k")
    secret = next(line for line in log.splitlines() if line.startswith("oc create secret generic inference"))
    assert "url=" not in secret
    assert not bom_values.exists()
    bom = next(line for line in log.splitlines() if line.startswith("helm upgrade --install saw-bom"))
    assert " -f " not in bom
    assert "oc get route cinf-dashboard" not in log
    assert "vm.gpu." not in _saw_helm(log)


def test_gpu_arguments_override_chart_values(run):
    log, _ = run(PROVIDER="build", MODEL="m", API_KEY="k", GPU_ENABLED="true",
                 GPU_COUNT="2", GPU_DEVICE_NAME="example.com/gpu")
    saw = _saw_helm(log)
    assert "vm.gpu.enabled=true" in saw
    assert "vm.gpu.count=2" in saw
    assert "vm.gpu.deviceName=example.com/gpu" in saw


def test_gpu_values_file_is_not_overridden_by_defaults(run, tmp_path):
    values = tmp_path / "gpu.yaml"
    values.write_text(yaml.safe_dump({"vm": {"gpu": {"enabled": True, "count": 2,
                                                       "deviceName": "example.com/gpu"}}}))
    log, _ = run(PROVIDER="build", MODEL="m", API_KEY="k", SAW_VALUES_FILE=str(values))
    saw = _saw_helm(log)
    assert f"-f {values}" in saw
    assert "--set vm.gpu." not in saw


def test_values_overlay_and_discovered_topology_are_passed_to_saw_chart(run, tmp_path):
    values = tmp_path / "custom.yaml"
    values.write_text(yaml.safe_dump({"route": {"webui": False}}))
    log, _ = run(PROVIDER="build", MODEL="m", API_KEY="k", SAW_VALUES_FILE=str(values))
    assert f"-f {values}" in _saw_helm(log)
    assert yaml.safe_load((tmp_path / "saw-values.yaml").read_text()) == {
        "networkPolicy": {"clusterNetworkCIDRs": ["10.232.0.0/14"],
                          "serviceNetworkCIDRs": ["172.231.0.0/16"]},
        "cleanupApi": {"serviceIP": "172.231.0.1",
                       "endpoints": [{"ip": "10.10.10.10", "port": 6443}]}}
    assert log.index("oc get endpointslice") < log.index("oc create")


def test_conflicting_topology_fails_before_cluster_write(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, body in (("oc", FAKE_OC), ("helm", FAKE_HELM),
                       ("uv", "#!/bin/sh\necho '[]'\n")):
        (bin_dir / name).write_text(body)
        (bin_dir / name).chmod(0o755)
    values = tmp_path / "conflict.yaml"
    values.write_text(yaml.safe_dump({"networkPolicy": {
        "clusterNetworkCIDRs": ["10.128.0.0/14"]}}))
    log = tmp_path / "log"
    env = dict(os.environ, PATH=f"{bin_dir}:{os.environ['PATH']}",
               FAKE_LOG=str(log), FAKE_DIR=str(tmp_path), OPENSHELL_SAW_NAME="cinf",
               SAW_CHART="charts/openshell-saw", OWNER="alice", OIDC_ISSUER="none",
               PROVIDER="build", MODEL="m", API_KEY="k", SAW_VALUES_FILE=str(values))
    result = subprocess.run(["bash", str(SCRIPT)], env=env, cwd=ROOT,
                            capture_output=True, text=True)
    assert result.returncode != 0
    assert "remove or correct that override" in result.stderr
    assert not any(line.startswith(("oc create", "oc apply", "helm upgrade"))
                   for line in log.read_text().splitlines())


def test_external_issuer_does_not_require_local_keycloak(run):
    issuer = "https://external.example.test/realms/test"
    log, _ = run(PROVIDER="build", MODEL="m", API_KEY="k", OIDC_ISSUER=issuer,
                 OWNER_SUBJECT="external-subject")
    assert "oc get keycloak" not in log
    saw = next(line for line in log.splitlines()
               if line.startswith("helm upgrade --install cinf charts/openshell-saw"))
    assert f"oidc.issuerUrl={issuer}" in saw
    assert "oidc.enabled=true" in saw
    assert "dashboard.enabled=false" in saw
    assert "route.webui=false" in saw
    assert "agent=" not in saw and "sandboxImage=" not in saw and "vertexSaJson=" not in saw
    assert "inference.provider=" not in saw and "inference.model=" not in saw
    assert "inference.endpointUrl=" not in saw and "inference.webSearch=" not in saw
    assert "oc get route cinf-dashboard" not in log


def test_keyless_provider_creates_inference_secret(run):
    log, _ = run(PROVIDER="openai", MODEL="local-model", API_KEY="")
    assert "oc create secret generic inference" in log
    assert "--from-literal=provider=openai" in log
    assert "inference.secretName=" not in _saw_helm(log)


def test_profile_rerun_keeps_existing_inference_secret(run):
    log, _ = run(EXISTING_SECRETS="inference", PROFILES="custom-inference",
                 PROVIDER="", MODEL="", API_KEY="")
    assert "oc create secret generic inference" not in log
    assert "inference.secretName=" not in _saw_helm(log)


@pytest.mark.parametrize("field,value,options", [
    ("model", "nvidia/other", {"MODEL": "nvidia/other"}),
    ("url", "https://models.example/v1", {"ENDPOINT_URL": "https://models.example/v1"}),
    ("provider", "openai", {"PROVIDER": "openai"}),
])
def test_existing_inference_updates_only_supplied_fields(run, field, value, options):
    log, _ = run(EXISTING_SECRETS="inference", **{
        "PROVIDER": "", "MODEL": "", "API_KEY": "", **options})
    secret = next(line for line in log.splitlines()
                  if line.startswith("oc create secret generic inference"))
    assert f"--from-literal={field}={value}" in secret
    assert "api_key=" not in secret
    for other in {"model", "url", "provider"} - {field}:
        assert f"--from-literal={other}=" not in secret
    assert "oc patch secret inference -n saw-cinf --type=merge" in log
    patch_text = log.split("--patch-file=", 1)[1].split("\n", 1)[1]
    patch = json.JSONDecoder().raw_decode(patch_text)[0]
    assert patch == {"data": {field: base64.b64encode(value.encode()).decode()}}


def test_key_rotation_preserves_unsupplied_inference_fields(run):
    log, _ = run(EXISTING_SECRETS="inference", PROVIDER="", MODEL="", API_KEY="replacement-key")
    secret = next(line for line in log.splitlines()
                  if line.startswith("oc create secret generic inference"))
    assert "--from-file=api_key=" in secret
    assert "--from-literal=" not in secret
    assert "oc patch secret inference -n saw-cinf --type=merge" in log
    patch_text = log.split("--patch-file=", 1)[1].split("\n", 1)[1]
    patch = json.JSONDecoder().raw_decode(patch_text)[0]
    assert patch == {"data": {"api_key": base64.b64encode(b"replacement-key").decode()}}


@pytest.mark.parametrize("managed", [True, False])
def test_vault_managed_inference_update_warns_about_reconciliation(run, managed):
    result, _, _ = run.invoke(EXISTING_SECRETS="inference", MODEL="nvidia/other",
                              PROVIDER="", API_KEY="",
                              EXISTING_EXTERNAL_SECRETS="inference" if managed else "")
    assert result.returncode == 0, result.stdout + result.stderr
    assert ("External Secrets manages 'inference'" in result.stderr) == managed


def test_external_dashboard_opt_in(run):
    log, _ = run(PROVIDER="build", MODEL="m", API_KEY="k",
                 OIDC_ISSUER="https://external.example.test/realms/test", DASHBOARD="true",
                 OWNER_SUBJECT="external-subject")
    assert "dashboard.enabled=false" not in _saw_helm(log)
    assert "route.webui=false" not in _saw_helm(log)


def test_explicit_local_issuer_keeps_dashboard(run):
    log, _ = run(PROVIDER="build", MODEL="m", API_KEY="k",
                 LOCAL_KC_HOST="keycloak.apps.test",
                 OIDC_ISSUER="https://keycloak.apps.test/realms/openshell")
    assert "dashboard.enabled=false" not in _saw_helm(log)
    assert "oidc.keycloakName=openshell-keycloak" in _saw_helm(log)
    assert "keycloak-users resolve-subject alice" in log


def test_missing_provider_settings_fail_before_cluster_work(tmp_path):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    uv = bindir / "uv"
    uv.write_text('#!/bin/sh\nexit 0\n')
    uv.chmod(0o755)
    marker = tmp_path / "oc-called"
    oc = bindir / "oc"
    oc.write_text('#!/bin/sh\nprintf called > "$MARKER"\n')
    oc.chmod(0o755)
    env = dict(os.environ, PATH=f"{bindir}:{os.environ['PATH']}", MARKER=str(marker),
               OPENSHELL_SAW_NAME="cinf", SAW_CHART="charts/openshell-saw",
               OWNER="alice", PROVIDER="build", MODEL="", API_KEY="k")
    result = subprocess.run(["bash", str(SCRIPT)], env=env, cwd=ROOT,
                            capture_output=True, text=True)
    assert result.returncode != 0
    assert "PROVIDER and MODEL" in result.stderr


def test_missing_proxy_image_uses_chart_default(run, monkeypatch):
    monkeypatch.delenv("CREDENTIAL_PROXY_IMAGE")
    result, commands, _ = run.invoke(PROVIDER="build", MODEL="m", API_KEY="k")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "credentialProxy.image=" not in _saw_helm(commands)


def test_tag_only_proxy_image_fails_before_cluster_work(run):
    result, commands, _ = run.invoke(CREDENTIAL_PROXY_IMAGE="quay.io/x/proxy:latest",
                                     PROVIDER="build", MODEL="m", API_KEY="k")
    assert result.returncode != 0
    assert "must be repo@sha256:<digest>" in result.stderr
    assert commands == ""


@pytest.mark.parametrize("supplied_subject", ["", "different"])
def test_cached_owner_subject_is_used_or_checked(run, tmp_path, supplied_subject):
    directory = tmp_path / "oidc"
    directory.mkdir()
    payload = base64.urlsafe_b64encode(b'{"preferred_username":"alice","sub":"alice-id"}').rstrip(b"=")
    (directory / "token.json").write_text(json.dumps({"access_token": f"h.{payload.decode()}.s"}))
    result, commands, _ = run.invoke(PROVIDER="build", MODEL="m", OWNER_SUBJECT=supplied_subject,
                                     OIDC_ISSUER="https://id.example/realm")
    if supplied_subject:
        assert result.returncode != 0
        assert "OWNER_SUBJECT does not match" in result.stderr
        assert "helm upgrade" not in commands
    else:
        assert result.returncode == 0, result.stderr
        assert "accessControl.ownerSubject=alice-id" in _saw_helm(commands)


@pytest.mark.parametrize("claim", ["preferred_username", "sub"])
def test_missing_cached_owner_claim_reports_login_fix(run, tmp_path, claim):
    directory = tmp_path / "oidc"
    directory.mkdir()
    claims = {"preferred_username": "alice", "sub": "alice-id"}
    del claims[claim]
    payload = base64.urlsafe_b64encode(json.dumps(claims).encode()).rstrip(b"=").decode()
    (directory / "token.json").write_text(json.dumps({"access_token": f"h.{payload}.s"}))

    result, commands, _ = run.invoke(PROVIDER="build", MODEL="m")
    assert result.returncode == 1
    assert f"the OIDC token has no {claim}. Run 'make login'." in result.stderr
    assert commands.splitlines() == ["oc whoami", "oc get namespace saw-cinf -o name --ignore-not-found"]


def test_missing_login_token_fails_before_cluster_write(tmp_path):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    uv = bindir / "uv"
    uv.write_text('#!/bin/sh\nexit 0\n')
    uv.chmod(0o755)
    log = tmp_path / "oc.log"
    oc = bindir / "oc"
    oc.write_text('#!/bin/sh\necho "$*" >> "$OC_LOG"\n'
                  'if [ "$1" = whoami ]; then exit 0; fi\n')
    oc.chmod(0o755)
    env = dict(os.environ, PATH=f"{bindir}:{os.environ['PATH']}", OC_LOG=str(log),
               OPENSHELL_SAW_NAME="cinf", SAW_CHART="charts/openshell-saw",
               OWNER="", PROVIDER="build", MODEL="m", API_KEY="k",
               OIDC_TOKEN_DIR=str(tmp_path / "no-token"))
    result = subprocess.run(["bash", str(SCRIPT)], env=env, cwd=ROOT,
                            capture_output=True, text=True)
    assert result.returncode != 0
    assert "Run 'make login'" in result.stderr
    assert all(not line.startswith(("create", "apply", "label"))
               for line in log.read_text().splitlines())


def test_unsupported_web_search_setting_fails_before_cluster_work(tmp_path):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    marker = tmp_path / "oc-called"
    oc = bindir / "oc"
    oc.write_text('#!/bin/sh\nprintf called > "$MARKER"\n')
    oc.chmod(0o755)
    env = dict(os.environ, PATH=f"{bindir}:{os.environ['PATH']}", MARKER=str(marker),
               OPENSHELL_SAW_NAME="cinf", SAW_CHART="charts/openshell-saw",
               OWNER="alice", PROVIDER="build", MODEL="m", API_KEY="k",
               WEB_SEARCH="brave")
    result = subprocess.run(["bash", str(SCRIPT)], env=env, cwd=ROOT,
                            capture_output=True, text=True)
    assert result.returncode != 0
    assert "WEB_SEARCH is unsupported" in result.stderr
    assert not marker.exists()


def _saw_helm(log):
    return next(line for line in log.splitlines() if line.startswith("helm upgrade --install cinf "))


def test_without_a_web_search_key_the_vm_does_not_wait_for_that_secret(run):
    log, values = run(PROVIDER="build", MODEL="m", API_KEY="k", WEB_SEARCH_API_KEY="",
                      PROFILES="data-science,custom-inference")
    helm = _saw_helm(log)
    assert "additionalProviderSecrets=[]" in helm
    assert "inference.secretName=" not in helm
    bom = next(line for line in log.splitlines() if line.startswith("helm upgrade --install saw-bom "))
    assert "--set webSearch.enabled=false" in bom
    assert yaml.safe_load(values.read_text())["profiles"] == ["data-science", "custom-inference"]


def test_a_rerun_keeps_the_existing_web_search_secret(run):
    log, _ = run(PROVIDER="build", MODEL="m", API_KEY="k",
                 WEB_SEARCH_API_KEY="", EXISTING_SECRETS="web-search")
    helm = _saw_helm(log)
    assert "inference.secretName=" not in helm
    assert "additionalProviderSecrets=[]" not in helm
    bom = next(line for line in log.splitlines() if line.startswith("helm upgrade --install saw-bom "))
    assert "webSearch.enabled" not in bom


@pytest.mark.parametrize("explicit", [False, True])
def test_additional_provider_metadata_and_bindings(run, tmp_path, explicit):
    import json
    values = tmp_path / "additional.yaml"
    payload = {"additionalProviderSecrets": ["inference-openai"]}
    binding = {"name": "inference-openai", "key": "api_key", "providers": ["openai"]}
    if explicit:
        payload["credentialProxy"] = {"secrets": [binding]}
    values.write_text(yaml.safe_dump(payload))
    log, _ = run(PROVIDER="build", MODEL="m", API_KEY="k", WEB_SEARCH_API_KEY="",
                 EXISTING_SECRETS="inference-openai", SAW_VALUES_FILE=str(values))
    import re
    metadata = [json.JSONDecoder().raw_decode(log[m.start():])[0]
                for m in re.finditer(r"(?m)^\{", log)]
    extra = next(d for d in metadata if d["metadata"]["name"] == "inference-openai-meta")
    assert extra["data"] == {"provider": "b3BlbmFp", "model": "Z3B0LTRv"}
    helm = next(line for line in log.splitlines() if "helm upgrade --install cinf " in line)
    assert 'additionalProviderSecrets=["inference-openai"]' in helm
    bindings = json.loads(helm.split("credentialProxy.secrets=", 1)[1].split(" --", 1)[0])
    assert bindings.count(binding) == 1


@pytest.mark.parametrize("value", ["yes", "0", "disabled"])
def test_invalid_credential_proxy_enabled_fails_before_cluster_work(run, value):
    result, commands, _ = run.invoke(CREDENTIAL_PROXY_ENABLED=value)
    assert result.returncode != 0
    assert "CREDENTIAL_PROXY_ENABLED must be true or false" in result.stderr
    assert "oc " not in commands


def test_direct_mode_skips_image_metadata_and_bindings(run):
    result, commands, _ = run.invoke(CREDENTIAL_PROXY_ENABLED="false", CREDENTIAL_PROXY_IMAGE="",
                                      PROVIDER="build", MODEL="test-model")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "credentialProxy.enabled=false" in commands
    assert "credentialProxy.secrets=" not in commands
    assert "create secret generic inference-meta" not in commands
    assert "create secret generic web-search-meta" not in commands
    assert "Credential mode: direct" in result.stdout


def test_direct_mode_can_come_from_values_file_without_image(run, tmp_path):
    path = tmp_path / "direct.yaml"
    path.write_text("credentialProxy:\n  enabled: false\n")
    result, commands, _ = run.invoke(CREDENTIAL_PROXY_ENABLED="", CREDENTIAL_PROXY_IMAGE="",
                                      SAW_VALUES_FILE=str(path), PROVIDER="build", MODEL="test-model")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "credentialProxy.enabled=false" in commands


def test_environment_credential_mode_overrides_values_file(run, tmp_path):
    path = tmp_path / "direct.yaml"
    path.write_text("credentialProxy:\n  enabled: false\n")
    result, commands, _ = run.invoke(CREDENTIAL_PROXY_ENABLED="true", SAW_VALUES_FILE=str(path),
                                      PROVIDER="build", MODEL="test-model")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "credentialProxy.enabled=true" in commands
