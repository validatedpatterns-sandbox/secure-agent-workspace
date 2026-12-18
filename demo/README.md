# Two-profile demo: setup

Plan: [docs/demo-two-profiles.md](../docs/demo-two-profiles.md).
Talk track: [BEATS.md](BEATS.md).

| User | Backend | Profile | Agent |
|---|---|---|---|
| `alice` | VM | `demo-assistant` | OpenClaw personal assistant over Mailpit, Mattermost and Radicale |
| `bob` | Container (earlier revision) | `demo-developer` | opencode, limited to `<owner>/github-demo` |

Prerequisites: the pattern installed (`./pattern.sh make install`), a custom-inference
endpoint (`docs/custom-inference.md`) with its model settings in
`secret/hub/inference`, Keycloak user `alice`
(`make keycloak-add-users`), `oc` (cluster admin) and `helm`.

### Your cluster's settings

The repository ships no endpoint, cluster domain or users. Each deployment
adds its own, in its fork (or a per-cluster values file), and keeps them out
of pull requests:

| Setting | Where |
|---|---|
| Inference endpoint host | `deploymentProfiles.custom-inference.endpoints` in `overrides/governance-profiles.yaml` (the chart's default is `api.inference.example.com`) |
| Demo GitHub repository | `demo/demo-sources.sh github <owner>/<repo>` writes it into `deploymentProfiles.github-demo` in `overrides/governance-profiles.yaml` (ships as `REPLACE-ME/github-demo`) |
| Mail, chat and calendar policies | `demo/demo-sources.sh profiles` writes them for your cluster domain into `deploymentProfiles` in `overrides/governance-profiles.yaml` |
| Users | `users:` in `overrides/saw-users.yaml` (ships empty); VM egress to the inference host and the source routes under `defaults.openshellSaw.egress.extraAllow` or each user's `extraAllow` |

## Act 1: alice, personal assistant (VM)

```bash
demo/demo-sources.sh install        # Mailpit, Mattermost, Radicale + routes in openshell-agents
demo/demo-sources.sh profiles       # writes mailpit, mattermost, calendar into overrides/governance-profiles.yaml
git add overrides/governance-profiles.yaml && git commit -m "demo: source profiles" && git push   # your fork only
demo/demo-sources.sh seed alice     # demo data, and alice's provider Secrets in Vault
demo/demo-sources.sh values alice   # prints alice's overrides/saw-users.yaml entry
```

The generated policies name your cluster's routes, so they stay in your fork.
Add the printed entry (plus your inference host under `extraAllow`) to
`users:` in `overrides/saw-users.yaml`, push, and wait for `saw-alice`.
Users created in Developer Hub with the `demo-assistant` profile need the
same hosts; list them once under `defaults.openshellSaw.egress.extraAllow`.
`seed` also copies `secret/hub/inference` to `secret/hub/saw-alice/inference`
when alice has none. Re-run `seed` to restore the fixtures; `verify` checks
them; `reset` removes only alice's demo data.

Logins for the source UIs (to show the data side by side) are in the Secret
`openshell-agents/saw-demo-sources-auth` (`user-alice`); the routes are
`https://{mailpit,mattermost,radicale}-ui-openshell-agents.apps.<cluster domain>`.
Mattermost's user is `alice` with the same password.

## Act 2: bob, opencode (Container)

The published shared Container profiles cover `data-science` and
`custom-inference`. The GitHub-restricted `demo-developer` rehearsal uses the
earlier Container deployment. Run it using that revision's complete
setup, image and policy pins.
[Earlier demo setup](https://github.com/validatedpatterns-sandbox/secure-agent-workspace/blob/a596bb5a2f9cc161c1f9fce6b655deaa41573eb2/demo/README.md#act-2-bob-opencode-container)

For a new Container workspace using a currently approved profile, follow
the regular [Git or Developer Hub onboarding](../docs/container-installation.md#pattern-and-rhdh-enablement).

## Contents

| Path | What |
|---|---|
| `demo-sources.sh` | Installs, seeds and resets the sources; renders their policies; creates the demo GitHub repository |
| `charts/` | Mailpit, Mattermost, Radicale (digest-pinned) |
| `profiles/` | Their governance profiles (`CLUSTER_DOMAIN` placeholder) |
| `seed/` | `seed-demo.py` and `demo-data.json` (from the Red Hat One lab), `demo-sources.py` |
| `github-demo/` | Initial content of `<owner>/github-demo` |
