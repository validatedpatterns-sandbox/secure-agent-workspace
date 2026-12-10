"""Gateway configuration must retain the token obtained for that gateway."""
import json
import os
from pathlib import Path
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[2]


def _configure_env(home, bindir, **extra):
    """Environment for saw-configure.sh with workspace 'test'. SAW_NS is dropped:
    `make test-installer` exports it (saw-, with no name set), and it would
    override the namespace the script derives from the name."""
    env = dict(os.environ, HOME=str(home), PATH=f'{bindir}:{os.environ["PATH"]}',
               OPENSHELL_SAW_NAME='test', OIDC_ISSUER='none', **extra)
    env.pop('SAW_NS', None)
    return env


@pytest.mark.parametrize('cached_issuer', ['https://old-cluster/realms/openshell', 'https://new-cluster/realms/openshell'])
def test_configure_keeps_gateway_login_token(tmp_path, cached_issuer):
    home = tmp_path / 'home'
    cached = home / '.config/openshell/oidc'
    cached.mkdir(parents=True)
    (cached / 'token.json').write_text(json.dumps({'issuer_url': cached_issuer, 'access_token': 'stale-token'}))
    scripts = tmp_path / 'scripts'
    scripts.mkdir()
    (scripts / 'saw-configure.sh').symlink_to(ROOT / 'scripts' / 'saw-configure.sh')
    (scripts / 'check-saw-name.sh').symlink_to(ROOT / 'scripts' / 'check-saw-name.sh')
    ca = scripts / 'extract-gateway-ca.sh'
    ca.write_text('#!/bin/sh\nmkdir -p "$(dirname "$OUT_FILE")"\nprintf ca > "$OUT_FILE"\n')
    ca.chmod(0o755)
    fakebin = tmp_path / 'bin'
    fakebin.mkdir()
    oc = fakebin / 'oc'
    oc.write_text('#!/bin/sh\nprintf new-gateway\n')
    oc.chmod(0o755)
    cli = fakebin / 'openshell'
    cli.write_text('''#!/bin/sh
if [ "$1 $2" = "gateway add" ]; then
  mkdir -p "$HOME/.config/openshell/gateways/test"
  printf '{"access_token":"fresh-token"}' > "$HOME/.config/openshell/gateways/test/oidc_token.json"
fi
''')
    cli.chmod(0o755)
    env = dict(os.environ, HOME=str(home), PATH=f'{fakebin}:{os.environ["PATH"]}')
    result = subprocess.run(['make', '-f', str(ROOT / 'Makefile-quickstart'),
                             'saw-configure', 'OPENSHELL_SAW_NAME=test',
                             'OIDC_ISSUER=https://new-cluster/realms/openshell',
                             f'OIDC_TOKEN_DIR={cached}', f'SCRIPTS_DIR={scripts}/'],
                            cwd=ROOT, env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr
    saved = json.loads((home / '.config/openshell/gateways/test/oidc_token.json').read_text())
    assert saved['access_token'] == 'fresh-token'


def test_configure_without_oidc_does_not_pass_literal_none(tmp_path):
    home = tmp_path / 'home'
    scripts = tmp_path / 'scripts'
    scripts.mkdir()
    (scripts / 'saw-configure.sh').symlink_to(ROOT / 'scripts' / 'saw-configure.sh')
    ca = scripts / 'extract-gateway-ca.sh'
    ca.write_text('#!/bin/sh\nmkdir -p "$(dirname "$OUT_FILE")"\nprintf ca > "$OUT_FILE"\n')
    ca.chmod(0o755)
    bindir = tmp_path / 'bin'
    bindir.mkdir()
    oc = bindir / 'oc'
    oc.write_text('#!/bin/sh\nprintf gateway.example.test\n')
    oc.chmod(0o755)
    log = tmp_path / 'openshell-args'
    cli = bindir / 'openshell'
    cli.write_text('#!/bin/sh\nprintf "%s\\n" "$*" >> "$CLI_LOG"\n')
    cli.chmod(0o755)
    env = _configure_env(home, bindir, CLI_LOG=str(log))
    result = subprocess.run(['bash', str(scripts / 'saw-configure.sh')],
                            cwd=ROOT, env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    calls = log.read_text()
    assert 'gateway add https://gateway.example.test --name test' in calls
    assert '--oidc-issuer' not in calls and '--oidc-client-id' not in calls


def _container_oc(bindir, route_host, registration='0123456789abcdef', published=True,
                  control_namespace=''):
    oc = bindir / 'oc'
    ca_namespace = control_namespace or f'saw-ctl-{registration}'
    oc.write_text(f'''#!/bin/sh
case "$*" in
  "get virtualmachine"*) exit 1 ;;
  "get route"*) [ -n "{route_host}" ] && printf "{route_host}" || exit 1 ;;
  "get namespace saw-test "*"/registration"*) printf '%s' "{registration}" ;;
  "get namespace saw-test "*"/control-namespace"*) printf '%s' "{control_namespace}" ;;
  "get configmap -A"*) printf saw-ctl-ffffffffffffffff ;;
  "get configmap test-gateway-ca -n {ca_namespace} "*)
    [ "{published}" = True ] && printf container-ca || {{ echo NotFound >&2; exit 1; }} ;;
  "get configmap test-gateway-ca -n "*) printf planted-ca ;;
  *) exit 2 ;;
esac
''')
    oc.chmod(0o755)


def _configure_container(tmp_path, **oc):
    home, bindir = tmp_path / 'home', tmp_path / 'bin'
    bindir.mkdir()
    _container_oc(bindir, 'test-gateway-saw-test.apps.cluster.example.com', **oc)
    (bindir / 'openshell').write_text('#!/bin/sh\nexit 0\n')
    (bindir / 'openshell').chmod(0o755)
    env = _configure_env(home, bindir)
    result = subprocess.run(['bash', str(ROOT / 'scripts' / 'saw-configure.sh')],
                            cwd=ROOT, env=env, capture_output=True, text=True)
    return result, home / '.config/openshell/gateways/test/mtls/ca.crt'


@pytest.mark.parametrize('control_namespace', ['', 'saw-ctl-9f86d081884c7d659a2f'],
                         ids=['registration-fallback', 'owner-based'])
def test_configure_takes_the_ca_only_from_the_workspace_control_namespace(tmp_path, control_namespace):
    result, ca = _configure_container(tmp_path, control_namespace=control_namespace)
    assert result.returncode == 0, result.stderr
    assert ca.read_text() == 'container-ca'


@pytest.mark.parametrize("oc, message", [
    ({"registration": ""}, "has no saw.redhat.com/registration label"),
    ({"registration": "../kube-system"}, "has no saw.redhat.com/registration label"),
    ({"published": False}, "no test-gateway-ca ConfigMap in saw-ctl-0123456789abcdef"),
])
def test_configure_explains_a_missing_registration_or_ca(tmp_path, oc, message):
    result, ca = _configure_container(tmp_path, **oc)
    assert result.returncode != 0
    assert message in result.stderr
    assert not ca.exists()


def test_configure_a_container_workspace_reads_its_published_ca(tmp_path):
    home, bindir = tmp_path / 'home', tmp_path / 'bin'
    bindir.mkdir()
    _container_oc(bindir, 'test-gateway-saw-test.apps.cluster.example.com')
    log = tmp_path / 'openshell-args'
    cli = bindir / 'openshell'
    cli.write_text('#!/bin/sh\nprintf "%s\\n" "$*" >> "$CLI_LOG"\n')
    cli.chmod(0o755)
    env = _configure_env(home, bindir, CLI_LOG=str(log))
    result = subprocess.run(['bash', str(ROOT / 'scripts' / 'saw-configure.sh')],
                            cwd=ROOT, env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert (home / '.config/openshell/gateways/test/mtls/ca.crt').read_text() == 'container-ca'
    assert 'gateway add https://test-gateway-saw-test.apps.cluster.example.com --name test' in log.read_text()


def test_configure_a_container_workspace_without_a_route_says_how_to_enable_it(tmp_path):
    bindir = tmp_path / 'bin'
    bindir.mkdir()
    _container_oc(bindir, '')
    (bindir / 'openshell').write_text('#!/bin/sh\nexit 0\n')
    (bindir / 'openshell').chmod(0o755)
    env = _configure_env(tmp_path / 'home', bindir)
    result = subprocess.run(['bash', str(ROOT / 'scripts' / 'saw-configure.sh')],
                            cwd=ROOT, env=env, capture_output=True, text=True)
    assert result.returncode != 0
    assert 'stack.gateway.values.route.enabled' in result.stderr
