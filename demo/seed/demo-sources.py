#!/usr/bin/env python3
"""Seed one demo user's on-cluster email, chat and calendar, and print the
provider credentials the demo-assistant profile reads (stdlib only).

Run by demo/demo-sources.sh with the three services port-forwarded to
127.0.0.1. Prints one JSON object on stdout:

  {"mailpit": {...}, "mattermost": {...}, "calendar": {...}}

each with api_key, provider and url, ready to write to Vault. Never logs a
credential; progress goes to stderr.
"""
import argparse
import base64
import json
import os
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent


def mattermost(url, method, path, body=None, token=None):
    headers = {'Content-Type': 'application/json'}
    if token:
        headers['Authorization'] = 'Bearer ' + token
    request = urllib.request.Request(url + '/api/v4' + path, json.dumps(body).encode() if body is not None else None,
                                     headers, method=method)
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.loads(response.read() or b'{}'), response.headers


def admin_token(url, username, password):
    """Log in as the demo administrator, creating it first on a fresh server
    (Mattermost makes the first account a system administrator)."""
    login = {'login_id': username, 'password': password}
    try:
        user, headers = mattermost(url, 'POST', '/users/login', login)
    except urllib.error.HTTPError as error:
        if error.code not in (401, 404):
            raise
        mattermost(url, 'POST', '/users', {'username': username, 'password': password,
                                           'email': username + '@example.test'})
        user, headers = mattermost(url, 'POST', '/users/login', login)
    if 'system_admin' not in user.get('roles', '').split():
        raise SystemExit(f'Mattermost account {username} is not a system administrator; '
                         'reset the demo services or set the existing administrator in the auth Secret')
    return headers['Token']


def basic(user, password):
    return 'Basic ' + base64.b64encode(f'{user}:{password}'.encode()).decode()


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--user', required=True, help='SAW user (also the demo id, team and calendar owner)')
    parser.add_argument('--cluster-domain', required=True, help='cluster domain without the apps. prefix')
    parser.add_argument('--mailpit-url', default='http://127.0.0.1:18025')
    parser.add_argument('--mattermost-url', default='http://127.0.0.1:18065')
    parser.add_argument('--radicale-url', default='http://127.0.0.1:15232')
    parser.add_argument('--state-dir', type=Path, required=True)
    parser.add_argument('--action', choices=['seed', 'verify', 'reset'], default='seed')
    args = parser.parse_args()

    password = os.environ['DEMO_USER_PASSWORD']
    env = dict(os.environ, SAW_DEMO_PASSWORD=password,
               MAILPIT_USERNAME=args.user, MAILPIT_PASSWORD=password,
               RADICALE_USERNAME=args.user, RADICALE_PASSWORD=password)
    admin = admin_token(args.mattermost_url, os.environ['MATTERMOST_ADMIN_USER'],
                        os.environ['MATTERMOST_ADMIN_PASSWORD'])
    env['MATTERMOST_ADMIN_TOKEN'] = admin
    args.state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    state = args.state_dir / f'{args.user}.json'
    subprocess.run([sys.executable, str(HERE / 'seed-demo.py'), args.action,
                    '--demo-id', args.user, '--username', args.user,
                    '--mailpit-url', args.mailpit_url, '--mattermost-url', args.mattermost_url,
                    '--radicale-url', args.radicale_url, '--state', str(state)],
                   env=env, check=True, stdout=sys.stderr)
    if args.action != 'seed':
        return 0

    # A personal access token outlives the seed session; reuse the newest
    # one this script created rather than minting a token per run.
    user_id = json.loads(state.read_text())['user_id']
    tokens_file = args.state_dir / f'{args.user}.mattermost-token'
    token = tokens_file.read_text().strip() if tokens_file.exists() else ''
    if token:
        try:
            mattermost(args.mattermost_url, 'GET', '/users/me', token=token)
        except urllib.error.HTTPError:
            token = ''
    if not token:
        created, _ = mattermost(args.mattermost_url, 'POST', f'/users/{user_id}/tokens',
                                {'description': 'SAW demo-assistant (read-only reader)'}, token=admin)
        token = created['token']
        fd = os.open(tokens_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, 'w') as output:
            output.write(token)

    apps = 'apps.' + args.cluster_domain
    json.dump({
        'mailpit': {'api_key': basic(args.user, password), 'provider': 'mailpit',
                    'url': f'https://mailpit-ui-openshell-agents.{apps}'},
        'mattermost': {'api_key': token, 'provider': 'mattermost',
                       'url': f'https://mattermost-ui-openshell-agents.{apps}'},
        'calendar': {'api_key': basic(args.user, password), 'provider': 'calendar',
                     'url': f'https://radicale-ui-openshell-agents.{apps}'},
    }, sys.stdout)
    return 0


if __name__ == '__main__':
    sys.exit(main())
