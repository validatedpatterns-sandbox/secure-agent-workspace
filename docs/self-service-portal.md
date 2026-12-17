# Self-service agent workspaces (RHDH)

Users create their own Secure Agent Workspace from Red Hat Developer Hub
(RHDH). They pick an enabled deployment backend and a SAW-BOM profile, enter the keys that profile needs, and
get namespace `saw-<user>` with the profile's OpenShell sandboxes and
routes to the sandbox web UIs. Nothing goes into Git: the keys go to Vault,
and the workspace is an entry in an in-cluster registry that Argo CD builds.

VM remains the default. Container and Kata use the standard OpenShell
workspace chart and the same Developer Hub create and delete forms. The
operator enables modes in `portal.deploymentModes`, configures approved
profiles in the shared `openshellWorkspace` settings, and prepares the Kata
worker pool where applicable. The form offers only profiles configured for
the selected mode. Use the workspace page to check readiness, open the
sandbox UI, or stop and start a Container or Kata workspace.
[Installation and placement](container-installation.md#pattern-and-rhdh-enablement) ·
[Developer Hub walkthrough](rhdh-user-guide.md)

## Components

| Component | Where | What it does |
|---|---|---|
| Red Hat Developer Hub | namespace `rhdh`, `Backstage` CR `developer-hub` (RHDH operator) | The portal. Shows workspace actions and one catalog entry per workspace. Users sign in with Keycloak. |
| Keycloak realm `openshell` | namespace `saw-keycloak` | One identity for RHDH, the OpenShell gateway and the sandbox UIs. No self-registration; an admin adds users with generated passwords. Client `rhdh` (confidential) for RHDH, `openshell-dashboard` (public, PKCE) for the web UIs. |
| Request API | RHDH proxy endpoints `/saw-requests`, `/saw-pipelineruns` | The only cluster changes the templates make: create a request Secret, start a pipeline. They use RHDH's service account `rhdh-portal`, which can only *create* those two kinds in `saw-portal`. A third endpoint, `/saw-status` (GET), reads progress from the generator. |
| Portal pipelines | namespace `saw-portal`, Tekton `saw-workspace-create` / `saw-workspace-delete` | Run `portal.py` as service account `saw-portal-provisioner`. The first task verifies who the request is for and writes the keys and the registry entry (or marks it for deletion and deletes the Application); each later task waits for one stage of what Argo CD does, so a workspace's whole life shows as one pipeline. |
| Tekton tab | RHDH Kubernetes and Tekton plugins, service account `rhdh-kubernetes-reader` | Each workspace's catalog page shows its create and delete pipeline runs (label `backstage.io/kubernetes-id: saw-<user>`) as a graph with each task's log. Reads only `saw-portal`. |
| Admission policies | `ValidatingAdmissionPolicy` `saw-portal-*` | Restrict the request Secrets and PipelineRuns the portal can create. The workspace writer's policy restricts the OpenShell resources the generator can publish or delete. The VM delete path checks portal ownership of `portal-ws-*`. |
| Workspace registry | ConfigMaps `saw-ws-<user>` in `saw-portal` (label `saw.redhat.com/workspace=true`) | One entry per workspace: user name, profile, values for the `saw-users` chart. |
| Generator | Deployment `saw-workspaces-generator` in `saw-portal` | Reads the registry (a malformed entry is skipped and logged). Serves the Argo CD ApplicationSet plugin API (token), the RHDH catalog with each workspace's status (`/catalog.yaml`, no token) and the progress the create template follows (`/status`, the user's Backstage token, through the RHDH proxy endpoint `/saw-status`); a NetworkPolicy admits only RHDH and Argo CD. |
| ApplicationSet `saw-portal-workspaces` | Argo CD namespace (`vp-gitops`) | Creates and updates `portal-ws-<user>` for VM workspaces. Its generated Application renders `charts/saw-users` for the user. The delete pipeline handles retirement. |
| Container and Kata workspace Applications | Argo CD namespace (`vp-gitops`) | The portal generator reconciles the registry into `saw-<user>`, `saw-<user>-gateway` and `saw-<user>-bom` using the operator-approved rendered templates. Argo CD syncs the three Applications. |
| `saw-users` -> `openshell-saw` | namespace `saw-<user>` | The same charts as a Git-declared user in `overrides/saw-users.yaml`: External Secrets for the user's keys, the BOM, the VM, the gateway and UI routes. |
| Vault | `secret/data/hub/saw-<user>/<secret>` (Container and Kata) | The portal tracks credential versions by registry UID. VM credentials use a generation subpath. Both modes use role `saw-portal-writer` through the `hub` Kubernetes auth mount. [Key handling](#keys) |
| In-VM installer | `apply_bom.py` in the VM | Creates the sandboxes, starts OpenClaw, and runs one OAuth proxy and one port forward per sandbox UI. |
| Cleanup | CronJob `saw-portal-cleanup` | Deletes request Secrets that no pipeline handled. |

## Container and Kata lifecycle

The portal verifies the Backstage caller and resolves the workspace owner's
Keycloak subject. It rejects a name already held by Git or a different
provisioning path. A create request selects a site-approved template for
the chosen mode and profile, writes credentials to Vault, and records
desired state and public model inputs in ConfigMap `saw-ws-<user>`. The
portal generator applies the three Argo Applications, and Argo reconciles
them to the workspace namespace.

Watch the create run, the three Applications and `saw-runtime-status` in
`saw-<user>`. The workspace's page offers **Stop or start my Container or
Kata workspace**. A stop drains the workload and supervisor Pods while
retaining sandbox and PVC identities. Check the status acknowledgement
before starting it again. A new profile or deployment mode requires a
separately qualified replacement.

The delete pipeline waits for the workspace Applications and namespace to
disappear. It then cleans up authorized Vault versions and removes the
registry entry. Also verify the external relay receipts and Keycloak clients
because a failed Argo cleanup hook can leave them behind.
[Retirement verification](container-installation.md#retire-a-workspace)

## How the VM path works

```
RHDH  "Create or update my agent workspace" (charts/openshell-rhdh)
  │  proxy /saw-requests      Secret saw-req-*: the form + the user's Backstage token
  │  proxy /saw-pipelineruns  PipelineRun saw-workspace-create, request=saw-req-*
  ▼
Tekton (namespace saw-portal)  portal.py create
  │  1. verify the Backstage token (ES256 signatures, RHDH's JWKS): the user it acts for
  │  2. check the form against the profile catalog
  │  3. Vault  secret/data/hub/saw-<user>/<generation>/<secret>  (Kubernetes auth, role saw-portal-writer)
  │  4. ConfigMap saw-ws-<user>, label saw.redhat.com/workspace=true: the registry entry
  ▼
ApplicationSet saw-portal-workspaces (plugin generator: portal.py serve; create and update only)
  │  Application portal-ws-<user> → charts/saw-users with that one user
  ▼
saw-users → namespace saw-<user> (label saw.redhat.com/portal=true)
            saw-<user>-secrets (External Secrets from the entry's vaultPrefix)
            saw-<user>-bom, saw-<user> (the VM), exactly as for overrides/saw-users.yaml
```

Overall flow:

```mermaid
flowchart LR
  user([User browser])
  subgraph kc[saw-keycloak]
    keycloak[Keycloak realm openshell]
  end
  subgraph rhdhns[rhdh]
    rhdh[RHDH<br/>templates + catalog]
  end
  subgraph portal[saw-portal]
    req[(Secret saw-req-*)]
    tekton[Tekton pipeline<br/>portal.py]
    reg[(ConfigMap saw-ws-user)]
    gen[Generator]
  end
  vault[(Vault<br/>hub/saw-user)]
  subgraph argo[vp-gitops]
    aset[ApplicationSet<br/>saw-portal-workspaces]
  end
  subgraph ws[saw-user]
    eso[ExternalSecrets]
    vm[VM user<br/>OpenShell gateway + sandboxes]
    route[UI route]
  end

  user -- sign in --> keycloak
  user -- template form --> rhdh
  rhdh -- proxy: create --> req
  rhdh -- proxy: start --> tekton
  tekton -- verify token --> rhdh
  tekton -- keys --> vault
  tekton -- entry --> reg
  gen -- reads --> reg
  aset -- plugin generator --> gen
  rhdh -- catalog.yaml --> gen
  aset -- Application portal-ws-user --> ws
  eso -- reads --> vault
  user -- sandbox UI --> route --> vm
```

Creating a workspace (Argo CD builds it; the pipeline watches it after its first task):

```mermaid
sequenceDiagram
  actor U as User
  participant R as RHDH
  participant K as Kubernetes API (saw-portal)
  participant P as Pipeline (portal.py)
  participant V as Vault
  participant A as Argo CD
  participant VM as VM in saw-user

  U->>R: Create > "Create or update my agent workspace" (profile + keys)
  R->>K: POST Secret saw-req-xxxx (form + user's Backstage token)
  R->>K: POST PipelineRun saw-workspace-create (request=saw-req-xxxx)
  K->>P: run as saw-portal-provisioner
  P->>R: fetch JWKS, verify token signatures and expiry
  Note over P: user = the token's subject, never the form
  P->>P: check form against the profile catalog,<br/>refuse names taken by Git users or other apps
  P->>V: write secret/data/hub/saw-user/<generation>/<secret>
  P->>K: ConfigMap saw-ws-user (registry entry), delete the request
  A->>K: ApplicationSet asks the generator for workspaces
  A->>A: Application portal-ws-user (charts/saw-users)
  A->>VM: namespace, ExternalSecrets, BOM, VM, routes
  P->>K: tasks argo-cd-apps, vm, vm-running: wait for each
  VM->>VM: installer creates sandboxes, starts OpenClaw, UI proxy
  P->>VM: task sandboxes: wait until the OpenShell web UI and every sandbox UI route answer
  R->>K: catalog refresh: Component saw-user with status and UI links
  loop run page, one step per pipeline task
    R->>K: GET /saw-status (generator): task state, then the pipeline's log
  end
```

The generator also serves the RHDH catalog (`/catalog.yaml`, without a
token: RHDH reads it as a plain catalog location; it lists user and profile
names only, and a NetworkPolicy lets only RHDH's and Argo CD's namespaces
reach the generator): one `Component` per workspace,
owned by its user, with its status (below), links to the OpenShell web UI
(which lists the OpenShell workspaces the user is a member of: the
generator fills a portal entry's `ownerSubject` with the user's Keycloak id,
and the installer adds that subject to each workspace),
each sandbox web UI, and the delete template.

### VM provisioning progress

Each pipeline is the whole life of the request, one task per stage (Argo CD
still does the building and the removing; the tasks after the first only
wait for it): create `register` → `argo-cd-apps` → `vm` → `vm-running` →
`sandboxes`; delete `unregister` → `argo-cd-removes` → `finish`. The first
task hands the user to the others as the Tekton result `user`. Runs are
labelled `backstage.io/kubernetes-id: saw-<user>`, so RHDH's Tekton tab on
the workspace's catalog page (Kubernetes and Tekton plugins,
`rhdh.tekton`, as `rhdh-kubernetes-reader`: read only, `saw-portal` only)
shows them. The first task refuses a run labelled for another user.

The templates' run pages show one step per task, then the log. The steps
call the generator's `/status` through the RHDH proxy endpoint `/saw-status`
(GET only), with the user's Backstage token in `X-Saw-Token`:

| Call | Answers |
|---|---|
| `GET /status/run/<pipelinerun>[?task=<task>]&wait=20` | the run's phase, each task's state and its log, for the user who made the request and for administrators (once the log shows who that was; anyone else gets 404); with `task`, waits for that task |
| `GET /status/workspace?for=<stage>&wait=20` | the caller's workspace: `registered` (registry entry), `apps` (the four Argo CD applications), `vm` (VirtualMachine defined), `running`, `ready` (the OpenShell web UI and every sandbox UI route answer) |
| `...&assert=1` / `assert=ready` | 422 when the run failed or did not end / the workspace failed or is not ready, so the step fails |

`wait` holds the answer until the stage is reached, a stage fails (Argo CD
sync `Failed`/`Error`, VM `DataVolumeError`, `CrashLoopBackOff`,
`ErrorPvcNotFound`) or the wait passes (20 s in the templates: they reach RHDH through its route, and the OpenShift router drops a request quiet for 30 s); the template repeats each wait step
(`each`) up to the task's time limit. The workspace is
the caller's own (the token names it); only administrators may add
`&user=<name>` to read another user's.
Status reads accept a token up to two hours after it expires (the token is
issued when the run starts; reads change nothing).

The generator reads, for this: the portal's PipelineRuns and pod logs in
`saw-portal`, Applications in the Argo CD namespace, and VirtualMachines
(get only, cluster-wide since namespaces `saw-<user>` come and go). The same
status is in each catalog entity's description and the annotation
`openshell.pattern/status`.

### Administrators

Users in `portal.admins` see two templates and only those: **Create or update
an agent workspace for a user** (the same form plus a user name, one user at a
time; the admin enters that user's keys) and **Delete a user's agent
workspace** (lists every workspace). An administrator who wants a workspace of
their own enters their own name. The request carries `forUser` (create) or the
chosen workspace (delete); the pipeline takes the caller from the token as
always and acts for another user only when the caller is an administrator.
The run's log says `create request saw-req-… from admin for carol`; the run is
on carol's Tekton tab, and the admin can follow it (the status endpoint
answers about another user's workspace for administrators only). The user
must exist in Keycloak to sign in (`make -f Makefile-quickstart
keycloak-add-users`).

For VM workspaces, an update can change the profile. For Container and
Kata, updates preserve the deployment mode and profile and can change
credentials or approved model settings. Admin actions for another Container
or Kata owner require a verified subject in `portal.adminSubjects`.

RHDH RBAC (`rhdh.rbac.enabled`, on) shows each user what applies to them:

| Who | Role (group) | Sees |
|---|---|---|
| every user | `saw-user` (Keycloak `saw-users`) | their own workspace; **Create or update my agent workspace** (templates without an audience label) |
| users without a workspace | `saw-new` (`saw-without-workspace`) | the **Get started** card (label `saw.redhat.com/new-users`) |
| users with a workspace | `saw-owner` (`saw-workspace-owners`) | **Delete my agent workspace** plus **Stop or start my Container or Kata workspace** in an enabled site (label `saw.redhat.com/owners`) |
| `portal.admins` | `saw-admin` (by user) | every entity but templates, and the admin templates (label `saw.redhat.com/admin`) |

The generator publishes the two workspace groups in its catalog (it reads the
realm's users from Keycloak with the `rhdh` client's service account; the
secret comes from Vault as `saw-generator-keycloak`), so they switch within
about a minute of a create or delete. The **Get started** card
(Component `saw-get-started`) links to the create action: RHDH's own
empty-state button leads to `/catalog-import`, a page users may not open. The
workspace's page links the delete form with the workspace already chosen.

Every user but the administrators gets `saw-user` through the Keycloak group
`saw-users`: the `saw-rhdh-keycloak-client` job makes it the realm's default
group, adds the existing users, removes the administrators, and lets the
`rhdh` client's service account read users and groups, which RHDH's Keycloak
catalog provider imports every two minutes (a new user sees the portal after
that). Administrators are kept out of every user group (the job, and the
generator for its two groups) because RHDH RBAC joins the conditions of all a
user's roles: in a user group, an administrator would see the user templates
as well. An administrator added to Keycloak later is in `saw-users` until the
job runs again (the next sync). The pipeline checks `portal.admins` itself, so
hiding is not what protects the admin actions.

### Who a request is for

RHDH's proxy endpoints can be called by any signed-in user, so the pipeline
does not trust anything the template writes about the user. It takes the user
only from the request's Backstage token (`secrets.backstageToken`). On RHDH's
current backend that is a plugin token: signed by the scaffolder (JWKS at
`/api/scaffolder/.backstage/auth/v1/jwks.json`), `sub` scaffolder, `aud`
catalog, with the user in `obo`, a limited user token signed by the auth
backend (`/api/auth/.well-known/jwks.json`). The pipeline verifies both
signatures and expiries (a full user token from an older backend is verified
against the auth keys alone). A user can therefore create, update or delete
only their own workspace, and a request names its action (a create request
cannot run the delete pipeline). Admission policies in `saw-portal` limit
what RHDH's service account (`rhdh-portal`) can create (or, should its Role
ever allow it, update) there: Opaque Secrets
named `saw-req-*`, and PipelineRuns of the two portal pipelines, as the
provisioner, with the single parameter `request=saw-req-*`. A request is
deleted when it has been handled, refused when older than an hour, and
removed by the CronJob `saw-portal-cleanup` if no pipeline ever handled it.

The pipeline and status service fetch RHDH signing keys from its configured
HTTPS route using the mounted CA bundle. Redirects are rejected. The status
service caches each of RHDH's two JWKS documents for five minutes.
On an unfamiliar signing key ID it refetches the corresponding configured
endpoint, with at most one additional fetch per endpoint every five seconds.
A matching, valid ES256 signature is still required. An unpublished key or a
bad signature receives HTTP 401.

A workspace is refused when its namespace exists without the portal label
(the user is in `overrides/saw-users.yaml`), when one of the Argo CD
applications it needs belongs to someone else, or when the user name ends in
`-bom` or `-secrets` (its apps would take another user's names; `saw-users`
refuses such names too).

The ApplicationSet only creates and updates Applications, and keeps them if
it is deleted: a registry problem never deletes a VM. A malformed registry
entry is skipped and logged, so it cannot stop everyone else's updates; the
generator's `/healthz` lists it (`skippedRegistryEntries`). Its workspace
keeps running unchanged until the entry is fixed. The delete pipeline
deletes the user's Application `portal-ws-<user>` itself; an admission policy
lets the provisioner delete only Applications labelled as the portal's. (The
per-ApplicationSet `applicationsSync` policy applies unless the ApplicationSet
controller runs with a global `--policy`; the default allows it.)

### Profiles and form fields

`scripts/saw-profile-catalog.py` reads `charts/saw-bom/profiles` and writes:

- `charts/saw-users/files/profile-catalog.json` and
  `charts/openshell-rhdh/files/profile-catalog.json`: each profile's
  workspaces and sandboxes (with their UI flag), and each Secret its providers
  read with the fields it needs: the credential (`credentialSecretKey`, or each
  entry of a `credentials:` mapping), `baseUrlSecretKey` / `modelSecretKey`
  when set, and every active `secretKeyRef` input of a sandbox's `inference:`
  (including `inference.models` for enabled, attached providers;
  labelled by its `title`, pre-filled with its `default`, required
  exactly when the installer would refuse an absent value);
- `charts/openshell-rhdh/files/create-workspace.yaml`: the RHDH template. It
  lists the profiles, and for the chosen one asks only for its fields. API
  keys use RHDH's Secret field, so they are not stored with the task.

#### Adding a profile

Add its directory under `charts/saw-bom/profiles/<name>/` (`workspace.yaml`,
`providers.yaml`, `sandbox.yaml` per workspace). Nothing else needs editing:
the form, the pipelines' catalog and `saw-users` are regenerated from it.

- **Locally**: run `make git-hooks` once per clone. A commit that touches
  `charts/saw-bom/profiles/` (or the generator) then regenerates the files and
  adds them to the commit. `make catalog` regenerates them by hand;
  `make catalog-check` fails when they are stale.
- **In CI**: the Profile catalog workflow
  (`.github/workflows/profile-catalog.yml`) regenerates them on every pull
  request that changes a profile. On a branch of this repository it commits
  the result to the branch. On a fork it cannot write to the branch, so it
  fails with the command to run and attaches the regenerated files as a
  `profile-catalog.patch` artifact (`git apply profile-catalog.patch`). The
  installer tests also fail on stale files
  (`tests/charts/test_saw_users_chart.py`).

Commits pushed with the default workflow token do not start other workflows.
If checks are required on a pull request's last commit, set the
`CATALOG_PUSH_TOKEN` secret (a GitHub App or fine-grained token with
`contents: write` on this repository only) so the regenerated commit is
checked too.

The pipeline adds each Secret's `provider` (so the installer can refuse a key
for another service) and fills a field's default (a profile's model).

### Keys

A Container or Kata workspace uses `secret/data/hub/saw-<user>`.
The portal stores each Vault credential version's owning registry UID.
The workspace's ExternalSecrets read the named profile inputs through
`vault-backend`. VM entries use
`secret/data/hub/saw-<user>/<generation>`; early VM entries can still use
the original unsuffixed path. VM workspaces also use the shared SSH value
at `secret/data/hub/ssh`.

To write there, the pipeline logs in to Vault as its service account
(`saw-portal-provisioner`) through the `hub` Kubernetes auth mount, with the
role `saw-portal-writer`. The role's policy allows only
`secret/data/hub/saw-*` and `secret/metadata/hub/saw-*`: any portal user's
path, not one user's. Vault cannot tell the users apart (one provisioner
writes for all of them); what keeps a request to its own user's path is
`portal.py`, which takes the user only from the verified Backstage token
(there is no setting to trust the form instead). The imperative job
`saw-portal-vault` creates the policy and the role through Vault's HTTP API
with the pattern's root token (`ansible/playbooks/saw-portal-vault.yaml`).
Without the imperative framework, run
`make portal-vault-setup` once as a cluster admin.

When `portal.deleteVaultSecrets` is enabled, Container and Kata retirement
destroys only the named versions owned by that workspace's registry UID
after the workspace resources are gone. VM retirement cleans up only its
entry's generation.

## TLS

Every connection the portal makes is verified. RHDH, the generator and the
Keycloak setup Job build a CA bundle when their pod starts
(`files/ca-bundle.py`, an init container): the image's system CAs, the
cluster's trusted CA bundle (`config.openshift.io/inject-trusted-cabundle`:
proxy CAs), the Kubernetes API and service CAs, the router's CA
(`openshift-config-managed/default-ingress-cert`, for Keycloak's route when
the default ingress certificate is self-signed) and `tls.extraCaBundle`.
RHDH's Node runtime adds it with `NODE_EXTRA_CA_CERTS`; its proxy endpoints
(`secure: true`) and Kubernetes plugin (`caFile`, the service account's CA)
verify. The pipeline checks Vault's certificate against the service CA.
`tls.insecureSkipVerify: true` turns all of it off, for a throwaway test
cluster only.

## Sandbox web UIs

The path from the browser to OpenClaw:

```mermaid
flowchart LR
  b([Browser]) --> r[Route<br/>edge TLS]
  r --> p["oauth2-proxy in the VM<br/>0.0.0.0:420x"]
  p -. sign in .-> k[Keycloak]
  p -- "allowed users file<br/>(owner + allowedUsers)" --> l["relay, at most 16 connections<br/>127.0.0.1:1420x"]
  l --> f["openshell forward<br/>127.0.0.1:2420x"]
  f -- loopback --> g["OpenClaw gateway<br/>in the sandbox :18789"]
```


A sandbox in a SAW-BOM `sandbox.yaml` can publish its agent's web UI (the
OpenClaw control UI, also in NemoClaw sandboxes):

```yaml
- name: openclaw
  type: openclaw
  ui:
    route: true
```

The `data-science` profile does this for the default workspace's `openclaw`.
It works for every workspace, from the portal or from `overrides/saw-users.yaml`:

- `saw-users` numbers the user's UI sandboxes (sorted by
  `<workspace>/<sandbox>`, at most 8) and passes them to `openshell-saw` as
  `sandboxUi`, each with a proxy port (4201+) and a forward port (14201+).
- `openshell-saw` adds the route `<user>-<workspace>-<sandbox>-ui`, a VM and
  Service port for the proxy, and registers the route's callback on the
  Keycloak client `openshell-dashboard`.
- In the VM, the installer lets the sandbox's control UI accept the route's
  origin (`gateway.controlUi.allowedOrigins`), keeps the OpenClaw gateway
  listening on 0.0.0.0 in the sandbox (`--bind lan`), and runs three user units
  per UI:
  - `saw-ui-forward-<ws>-<sb>`: `openshell forward service` from VM
    127.0.0.1:2420x to the sandbox's port 18789;
  - `saw-ui-limit-<ws>-<sb>`: a small TCP relay on 127.0.0.1:1420x that lets
    at most 16 connections through to the forward and queues the rest
    (OpenShell refuses more than 20 forward connections per sandbox,
    NVIDIA/OpenShell#3494; found live, the control UI's burst of requests
    went past that and came back as 502/504 after 30 s);
  - `saw-ui-proxy-<ws>-<sb>`: oauth2-proxy on 0.0.0.0:420x, what the route
    reaches. It signs in with Keycloak (PKCE) and admits only the users in
    `sandbox-ui-users`: the workspace owner (Keycloak `preferred_username`)
    and `sandboxUiProxy.allowedUsers`.
- The route is labelled `saw.redhat.com/oidc-redirect=true`. Its callback,
  `https://<host>/oauth2/callback`, has to be on Keycloak's
  `openshell-dashboard` client before anyone can sign in. The redirect
  registrar in Keycloak's namespace adds it within about 15 seconds of the
  route appearing; with the registrar off, an administrator runs
  `make -f Makefile-quickstart keycloak-register KC_USER=<user>` once the
  workspace exists. See the README's
  [Web UI sign-in](../README.md#web-ui-sign-in-redirect-uris).

The UI ports are VM interface ports, so adding or removing a UI takes a VM
restart (`make saw-restart`).
`make sandbox-ui OPENSHELL_SAW_NAME=<user>` prints
each UI's URL.

### One sign-in: OpenClaw trusted-proxy auth

The Keycloak sign-in is the only one. A UI sandbox's gateway runs in
OpenClaw's [trusted-proxy mode](https://docs.openclaw.ai/gateway/trusted-proxy-auth)
(`sandboxUiProxy.trustedProxy.enabled`, default on):

- oauth2-proxy sends the signed-in user's Keycloak `preferred_username` as
  `X-Forwarded-Email` (its `OIDC_EMAIL_CLAIM`, the name it checked against
  the allowed users), overwriting any value the browser sent; its
  `X-Forwarded-User` is the Keycloak subject, a UUID, so OpenClaw's
  `userHeader` is `x-forwarded-email`;
- the gateway accepts it only from `gateway.trustedProxies` (loopback, where
  `openshell forward service` delivers the request) and only for
  `allowUsers`, the users the proxy admits; anything else reaching port
  18789 (another pod, a direct connection) has no identity and is refused;
- the signed-in user's browser is approved as a Control UI device without
  pairing (`deviceAutoApprove`);
- the CLI, the TUI and `openclaw agent` in the sandbox use the gateway secret
  as `gateway.auth.password` and need nothing new. (OpenClaw's
  `config set` removes that password in trusted-proxy mode,
  openclaw/openclaw#162216; the installer writes it back into the config
  file after its last `config set` and passes it to the gateway as
  `OPENCLAW_GATEWAY_PASSWORD`.)

The gateway secret is made once in the sandbox and kept (the installer never
sees it), and every installer run restarts the gateway so a changed mode or
user list applies. Sandboxes without a UI route keep token auth.

What it trusts: a process inside the sandbox, or a user logged in to the VM,
can reach the gateway over loopback and set the header itself. Both can
already read the gateway secret, so this gives them nothing new. With the
setting off, the UI asks for the token and `make sandbox-ui` prints it in the
URL.

With one sign-in, the Keycloak password is all that protects a UI. The
realm has no default passwords, a strong-password policy and brute-force
lockout, and no self-registration (README, "Keycloak production and demo users"); on a
realm imported earlier, run `make keycloak-harden`
once. Only users an admin adds can sign in to RHDH and request a workspace:
`make keycloak-add-users` creates the accounts for
the names in `overrides/saw-users.yaml` (`USERS_FILE=` for another list).

To check after a sync: open the UI route, sign in with Keycloak, and the
control UI connects without asking for a token. In the sandbox,
`openclaw gateway status` and `openclaw tui` still connect.

## Setup

The pattern installs it with `values-prod.yaml`:

- namespaces `rhdh` and `saw-portal`, the RHDH and OpenShift Pipelines
  operators;
- the `openshell-rhdh` application (namespace `rhdh`);
- the imperative job `saw-portal-vault`.

Before the first sync:

1. Load the RHDH OIDC secrets into Vault (`rhdh-oidc` in
   `values-secret.yaml.template`, generated):
   `./pattern.sh make load-secrets`.
2. Check that the pattern's Argo CD runs the ApplicationSet controller:
   `oc get argocd -n vp-gitops -o jsonpath='{.items[0].spec.applicationSet}'`
   must not be empty.

A Sync-hook Job creates or updates the Keycloak client `rhdh` (confidential,
redirect `https://<rhdh>/api/auth/oidc/handler/frame`) with the secret from
Vault, also in a realm that existed before.

Keycloak 26.6.8+ requires `kc-admin-api` scope and the realm Admin REST URL
in administrative access-token audiences. The shared bootstrap helper assigns
that built-in scope as a default to the `rhdh` catalog/portal client, VM owner
resolver and redirect registrar. Their existing realm-management roles stay
unchanged; browser relay clients keep only their OpenShell audience. Earlier
Keycloak versions without the built-in scope are left unchanged. API failures
stop bootstrap instead of bypassing audience verification.

The RHDH Sync-hook Job performs this migration; changes to the shared helper
also roll the resolver and registrar through their normal bootstrap init
containers. No credentials, token-request changes or custom Keycloak image
are required. When upgrading a previously installed Keycloak, include these
bootstrap reconciliations in the platform rollout; a server-only upgrade does
not rerun existing init containers. The Job shares the ordinary sync wave with
its Secret, RBAC and ConfigMaps; it can repair identity access while dependent
controllers are unhealthy. Waiting for PostSync would create a health dependency
cycle. See the
[Keycloak 26.6.8 migration requirement](https://github.com/keycloak/keycloak/blob/26.6.8/docs/documentation/upgrading/topics/changes/changes-26_6_8.adoc#admin-rest-api-now-enforces-an-audience-check).

RHDH is at `https://backstage-developer-hub-rhdh.apps.<cluster domain>`. Sign in
with a realm user; user names must be lowercase DNS labels of at most 19
characters (they name the VM).

## Settings (`charts/openshell-rhdh/values.yaml`)

| Value | Default | |
|---|---|---|
| `portal.pruneOnRemove` | `true` | deleting a VM workspace deletes its VM and namespace. Container and Kata retirement prunes their workspace resources. |
| `portal.deploymentModes` | `[vm, container, kata]` | include `container` or `kata` to offer configured OpenShell profiles in the form |
| `openshellWorkspace` | shared site values | Container and Kata profiles, trust, egress, storage and runtime placement |
| `portal.deleteVaultSecrets` | `true` | deleting a workspace deletes its keys |
| `portal.generator.networkPolicy` | `true` | only RHDH and Argo CD may reach the generator |
| `rhdh.rbac.enabled` | `true` | Backstage RBAC: users see the user actions and their own workspace; admins everything (needs RHDH's Keycloak catalog provider, `rhdh.rbac.keycloakCatalogPlugin`) |
| `portal.admins` | `admin` | users who may create or delete a workspace for another user (the "… for a user" templates); empty: no admin templates |
| `rhdh.homePage.enabled` | `true` | home page with only "Actions" (the create and delete templates) and "Workspaces" (the catalog); `rhdh.homePage.titles` renames the sections |
| `rhdh.hiddenMenuItems` | `default.apis`, `default.learning-path` | sidebar entries hidden (the portal does not use them) |
| `rhdh.branding.title` | `Secure Agent Workspace Self Service` | product name in the header and browser tab; logo `files/logo-{light,dark}.svg` |
| `rhdh.disabledPlugins` | TechDocs, quickstart | RHDH plugins turned off (the Docs entry, the "Let's get you started" drawer) |
| `rhdh.tekton.enabled` | `true` | the Tekton tab on each workspace (RHDH Kubernetes and Tekton plugins) |
| `vault.addr`, `vault.authMount`, `vault.role` | `https://vault.vault.svc:8200`, `hub`, `saw-portal-writer` | |
| `applicationSet.namespace` | `global.vpArgoNamespace` | where the ApplicationSet lives |
| `sawUsers` | `{}` | extra `saw-users` values for portal workspaces |

## Names

| Thing | Name |
|---|---|
| Namespace | `saw-<user>` (label `saw.redhat.com/portal=true`) |
| VM | `<user>` |
| VM Applications | `portal-ws-<user>` -> `saw-<user>-secrets`, `saw-<user>-bom`, `saw-<user>` |
| Registry entry | ConfigMap `saw-ws-<user>` in `saw-portal` |
| Container and Kata Applications | `saw-<user>`, `saw-<user>-gateway`, `saw-<user>-bom` |
| Container and Kata keys | `secret/data/hub/saw-<user>/<secret>` |
| VM keys | `secret/data/hub/saw-<user>/<generation>/<secret>` |
| OpenShell web UI | `https://<user>-webui-saw-<user>.apps.<domain>` |
| Sandbox UI | `https://<user>-<workspace>-<sandbox>-ui.apps.<domain>` |
| RHDH | `https://backstage-developer-hub-rhdh.apps.<domain>` |

User names are lowercase DNS labels of at most 19 characters (they name the VM).

## Status

Checked on a live cluster (OpenShift with RHDH operator 1.10, OpenClaw 2026.9.5):

- the Keycloak changes: policy, lockout, registration off, generated
  passwords, adding and resetting users;
- the sandbox UI: the Keycloak sign-in through the route, the owner admitted
  and another user refused by oauth2-proxy;
- the RHDH `Backstage` resource against the operator's `v1alpha4` and
  `v1alpha5` schemas;
- the installer across VM restarts.

The [user guide](rhdh-user-guide.md) walks through these checks. The parts
still to confirm on a cluster are listed under
[Limits and open items](#limits-and-open-items).

## Limits and open items

- With `rhdh.rbac.enabled=false`, every signed-in user sees every workspace
  entity and its Tekton tab (names, links and pipeline logs, never keys) and
  the admin templates (the pipeline refuses them).
- Any realm user can request a workspace: with RBAC on, every member of
  `saw-users` (the realm's default group) gets the user role. Users are
  added by an admin (`keycloak-add-users`).
- Every user can read every portal pipeline run and its log through the
  Kubernetes plugin's proxy (`kubernetes.proxy`, which the Tekton tab needs
  for logs): RBAC cannot narrow the reader to one user's runs. The logs name
  users, profiles and Vault paths, never keys. Remove `kubernetes.proxy`
  from `saw-user` to trade the Tekton tab's logs for that.
- With pruneOnRemove off, a delete waits for the Argo CD applications only;
  namespace `saw-<user>` and its VM stay.
- A request's keys pass through a Kubernetes Secret in `saw-portal` for the
  seconds the pipeline takes; only the provisioner and RHDH's create-only
  service account can reach it.
- Checked with tests only so far, to confirm on a cluster: the RHDH
  the token shapes above
  on the installed RHDH, the Vault auth mount and root-token Secret names of
  the pattern's Vault, that OpenShift Pipelines' defaults pass the PipelineRun
  admission policy, and that the pattern's Argo CD allows the ApplicationSet
  `applicationsSync` override.
