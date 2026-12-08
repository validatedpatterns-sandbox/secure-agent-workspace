# Two-profile demo: setup

Plan: [docs/demo-two-profiles.md](../docs/demo-two-profiles.md).
Talk track: [BEATS.md](BEATS.md).

| User | Backend | Profile | Agent |
|---|---|---|---|
| `alice` | VM | `demo-assistant` | OpenClaw personal assistant over Mailpit, Mattermost and Radicale |
| `bob` | Container | `demo-developer` | opencode, limited to `<owner>/github-demo` |

Prerequisites: the pattern installed (`./pattern.sh make install`), container
workspaces enabled (`overrides/saw-container-defaults.yaml`, and
`overrides/saw-container-demo.yaml` on a demo cluster), a custom-inference
endpoint (`docs/custom-inference.md`) with its model settings in
`secret/hub/inference`, Keycloak users `alice` and `bob`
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
| Container images | `profileImageOverrides` and `automaticEnrollment.image` in `overrides/saw-container-defaults.yaml`, when not the published ones |
| Demo-only enrollment, gateway Routes | `overrides/saw-container-demo.yaml` and `containerSites`, listed from `values-cluster-<name>.yaml` |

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

## Act 2: bob, opencode (container)

1. **Repository.** Create your demo repository from `demo/github-demo` (needs
   `gh`, logged in as its owner, and `gh auth setup-git`):

   ```bash
   demo/demo-sources.sh github <owner>/github-demo
   git add overrides/governance-profiles.yaml && git commit -m "demo: GitHub repository" && git push   # your fork only
   ```

   It creates the repository when missing and, when it's empty, pushes
   `demo/github-demo` with `REPLACE-ME/github-demo` replaced by your repository
   in `AGENTS.md`, the opencode skills and the presenter scripts. It then
   opens the two feature issues from `docs/PLAN.md`, requires pull requests
   and the `ci` checks on `main`, and writes the repository into the
   `github-demo` profile in `overrides/governance-profiles.yaml`, which ships
   with the placeholder (`github-profile <owner>/<repo>` writes only that). Run it again
   at any time: an existing repository's content is left alone and open
   issues aren't duplicated.

2. **Token.** Create a fine-grained token for that repository only (Issues,
   Pull requests, Contents: read/write; Actions, Metadata: read) and store
   it for bob:

   ```bash
   # in values-secret.yaml (then ./pattern.sh make load-secrets):
   # - name: github
   #   vaultPrefixes: [hub/saw-bob]
   #   fields:
   #     - {name: api_key, value: <token>}
   #     - {name: provider, value: github-demo}
   ```

3. **Profile.** Bob uses `demo-developer`: opencode with GitHub access to the
   demo repository only (`github-demo`) and no package registry. A sandbox
   cannot download packages, so the `saw-opencode` image carries what the
   agent needs to run the repository's tests, installed at build time: the
   packages in `demo/github-demo/requirements*.txt` from the hash-locked
   `images/saw-opencode/requirements-demo.txt` (regenerate it when the
   repository's requirements change; its header has the command), and `rg`
   for opencode's search tools from ripgrep's checksummed release tarball.

   The general-purpose `opencode` profile (the OpenShell community base
   image, nothing to build) has no GitHub access: the demo's GitHub policy is
   attached only to `demo-developer`, so existing `opencode` workspaces need
   no new credential.

   **Image.** Build `images/saw-opencode` (the `build-opencode-image`
   workflow, or `podman build images/saw-opencode`) and pin it by digest.
   The `github-demo` profile is a `deploymentProfiles` entry of the
   governance-policy chart, so no runtime image is built for it. Any change
   to `overrides/governance-profiles.yaml` changes the reviewed boundary of
   container workspaces: approve it again before they reconcile
   ([Container installation](../docs/container-installation.md)).

   ```yaml
   # overrides/saw-container-defaults.yaml
   containerDefaults:
     profileImageOverrides:
       demo-developer:
         coder: ghcr.io/<owner>/saw-opencode@sha256:<digest>
   ```

   An image built in-cluster (an OpenShift binary build in
   `saw-component-builds`) works too; let bob's namespace pull it:
   `oc policy add-role-to-group system:image-puller system:serviceaccounts:saw-bob -n saw-component-builds`.

4. **User.** Add bob to `overrides/saw-users.yaml`:

   ```yaml
   - name: bob
     ownerSubject: <make keycloak-user-info KC_USER=bob>
     profiles: [demo-developer]
     vaultPrefix: secret/data/hub
     customInferenceURL: https://<inference host>/v1
     values:
       deployment: {mode: container}
   ```

   The `custom-inference` provider needs `customInferenceURL` (its Secret
   carries the URL); the profile's setup script points opencode at it and
   the model, and sets up git for the demo repository, each start.
   On a demo cluster, skip the operator boundary review by listing
   `overrides/saw-container-demo.yaml` after the defaults in the `saw-users`
   and `openshell-rhdh` `extraValueFiles` of a per-cluster values file
   (`values-cluster-<name>.yaml`).

5. **Sandbox.** With the opt-in gateway Route for bob
   (`containerSites.bob.stack.gateway.values.route.enabled: true`, see
   `docs/container-installation.md`), configure the CLI and sign in once:

   ```bash
   OPENSHELL_SAW_NAME=bob scripts/saw-configure.sh   # route, CA, Keycloak sign-in
   openshell sandbox exec --tty -n coder -- bash
   ```

   Then, in the sandbox (opencode and git are already configured; the
   workspace keeps the clone across restarts):

   ```bash
   cd ~ && git clone https://github.com/<owner>/github-demo.git && cd github-demo
   bash scripts/boundary-check.sh   # rehearsal: every probe "ok"
   opencode
   ```

After each run, reset from your own machine:
`demo/github-demo/scripts/reset-demo.sh --apply` (closes the agent's pull
requests, deletes its `feat/*` branches, reopens the feature issues).

## Contents

| Path | What |
|---|---|
| `demo-sources.sh` | Installs, seeds and resets the sources; renders their policies; creates the demo GitHub repository |
| `charts/` | Mailpit, Mattermost, Radicale (digest-pinned) |
| `profiles/` | Their governance profiles (`CLUSTER_DOMAIN` placeholder) |
| `seed/` | `seed-demo.py` and `demo-data.json` (from the Red Hat One lab), `demo-sources.py` |
| `github-demo/` | Initial content of `<owner>/github-demo` |
