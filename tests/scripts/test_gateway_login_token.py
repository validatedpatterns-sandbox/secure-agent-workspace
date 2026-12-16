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


def _workspace_oc(bindir, route_host, *, ca_payload='d29ya3NwYWNlLWNh'):
    oc = bindir / 'oc'
    oc.write_text(f"""#!/bin/sh
case "$*" in
  "get virtualmachine test -n saw-test") exit 1 ;;
  "get route saw-test-gateway -n saw-test -o jsonpath={{.spec.host}}")
    printf '%s' "{route_host}" ;;
  "get secret saw-test-gateway-public-ca -n saw-test -o jsonpath={{.data.ca\\.crt}}")
    printf '%s' "{ca_payload}" ;;
  *) exit 2 ;;
esac
""")
    oc.chmod(0o755)


def _configure_workspace(tmp_path, *, route_host='saw-test-gateway.apps.cluster.example.com', **oc):
    home, bindir = tmp_path / 'home', tmp_path / 'bin'
    bindir.mkdir()
    _workspace_oc(bindir, route_host, **oc)
    log = tmp_path / 'openshell-args'
    cli = bindir / 'openshell'
    cli.write_text("""#!/bin/sh
printf '%s\n' "$*" >> "$CLI_LOG"
if [ "$1 $2" = "gateway remove" ]; then
  rm -rf -- "$HOME/.config/openshell/gateways/test"
elif [ "$1 $2" = "gateway add" ]; then
  test -s "$HOME/.config/openshell/gateways/test/mtls/ca.crt"
fi
""")
    cli.chmod(0o755)
    env = _configure_env(home, bindir, CLI_LOG=str(log))
    result = subprocess.run(['bash', str(ROOT / 'scripts' / 'saw-configure.sh')],
                            cwd=ROOT, env=env, capture_output=True, text=True)
    return result, home / '.config/openshell/gateways/test/mtls/ca.crt', log


def test_configure_an_openshell_workspace_uses_its_exact_route_and_public_ca(tmp_path):
    result, ca, log = _configure_workspace(tmp_path)
    assert result.returncode == 0, result.stderr
    assert ca.read_text() == 'workspace-ca'
    assert log.read_text().splitlines() == [
        'gateway remove test',
        'gateway add https://saw-test-gateway.apps.cluster.example.com --name test',
        'gateway select test',
    ]


@pytest.mark.parametrize("payload", ["", "not valid base64!", "d29ya3NwYWNlLWNh!"])
def test_configure_rejects_empty_or_invalid_ca_without_removing_login(tmp_path, payload):
    result, ca, log = _configure_workspace(tmp_path, ca_payload=payload)
    assert result.returncode != 0
    assert 'no usable ca.crt in Secret saw-test-gateway-public-ca in saw-test' in result.stderr
    assert not ca.exists()
    assert not log.exists()


def test_configure_without_a_route_names_the_site_setting(tmp_path):
    result, _, log = _configure_workspace(tmp_path, route_host='')
    assert result.returncode != 0
    assert 'no gateway Route saw-test-gateway in saw-test' in result.stderr
    assert 'openshellWorkspace.gatewayRoute' in result.stderr
    assert not log.exists()
