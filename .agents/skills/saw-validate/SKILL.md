---
name: saw-validate
description: End-to-end validation of the Secure Agent Workspace pattern on a live OpenShift test cluster. Installs with ./pattern.sh make install (GitOps) and/or the manual make quickstart, deploys VM, container (pod) and Kata workspaces with a chosen SAW-BOM profile (default data-science, OpenClaw + NemoClaw), and tests the governance-interceptor and APF engines. Use when asked to validate, smoke-test or qualify the pattern, an install mode, a profile or a governance engine.
---

# SAW validation

Runs on a **dedicated test cluster**. It installs the pattern, creates test
workspaces, runs the repo's own live checks against them, and writes a report.
Works the same for Claude Code and Codex: every step is a shell command in the
repo root, and every question goes to the person running it.

**It runs to the end.** All questions come first, one at a time (section 0,
then the cluster confirmation and any missing inference or APF settings). After that, a failing check is recorded and the run moves on to the next
check and the next cell. Nothing short of losing the cluster stops it. The
last step always writes a report of what passed, failed, was skipped or
was not run.

**Saved answers.** If the person ran the terminal wizard
(`python3 .agents/skills/saw-validate/scripts/configure.py`) and passed
`answers=<file>`, read that file (`key=value` lines: kubeconfig, context,
method, modes, engines, profile, branch, push, logins, cleanup) and ask only
what it lacks. Its `context`: if it is not the kubeconfig's current context,
make the private copy set to it (0b). Suggest the wizard when the person
asks how to set up a run without the chat questions.

**Asking the person: interactively, one question at a time.** Ask the
questions below in order, **one per message**, and wait for the answer
before the next one. Use clickable choices when the agent has them:
Claude Code: one AskUserQuestion call per question (one question in it,
default first and marked "(default)"; question 1 as a free-text question).
Codex: `request_user_input` when it is in your tool list (a selectable
list: arrow keys or the option number), one question per call, **2 to 4
options** per question (for `modes`: all / vm / container / kata; a mix can
be typed as "other"). It is off outside Plan mode unless the person set
`[features] default_mode_request_user_input = true` in `~/.codex/config.toml`;
don't switch to Plan mode to get it. Without it, one short chat message per
question, and once mention that setting (or the terminal wizard) for
selectable choices next time. Each question:

- is one or two lines, with its choices numbered and the default marked,
  e.g. `Install method? 1) pattern (default) 2) manual 3) both`;
- accepts a number, the choice's name, or `default`;
- accepts `defaults` (or `go`): use the default for this and **every
  remaining** question, and stop asking.

Never list several questions in one message, never repeat a question that was
answered, and don't restate earlier answers before each question. Skip a
question when its answer was passed as an argument, or when it doesn't apply.
An unclear answer: ask that same question again, once, in one line. Never
guess an answer to a question this file says to ask.

## 0. Questions (in this order, before any cluster change)

Arguments, or an `answers=<file>` from the wizard, can answer any of them up front, e.g.
`kubeconfig=~/.kube/test.kubeconfig method=pattern modes=all engines=both profile=data-science branch=new push=yes logins=skip cleanup=delete`,
or `defaults kubeconfig=~/.kube/test.kubeconfig` for everything else at its default.

| # | Key | Question and choices | Default | Ask when |
|---|---|---|---|---|
| 1 | `kubeconfig` | Path of the test cluster's kubeconfig, or `current` (your `oc login` session, `~/.kube/config`). Free text. Never ask for its contents. Then check it (0b) before question 2. | `current` | always |
| 2 | `method` | 1) `pattern` (`./pattern.sh make install`) 2) `manual` (`make saw-create`) 3) `both` | `pattern` | always |
| 3 | `modes` | 1) `all` 2) `vm` 3) `container` 4) `kata` (several allowed: `vm,container`) | `all` | always |
| 3b | `kata` | (or, for `selector-mismatch`: Kata is installed but `saw-kata` can't schedule on this single-node cluster; fix its selector?) The Kata runtime is off on this cluster. Turn on the pattern's `saw-kata` app on the test branch? It reboots the workers once (and again when the run restores the original branch, unless `cleanup=keep`). 1) enable 2) skip Kata | `skip` | modes has `kata`, method has `pattern`, and section 2 says so (needs question 1 answered first) |
| 4 | `engines` | 1) `both` 2) `interceptor` 3) `apf` | `both` | always |
| 5 | `profile` | 1) `data-science` (OpenClaw `notebook` + NemoClaw `cuda-sandbox`) 2) another profile: then show `list-profiles.py` and ask which | `data-science` | always |
| 6 | `branch` | 1) `new` throwaway `saw-validate/<timestamp>` 2) `current` (say which and how far ahead: `git status -sb \| head -1`) 3) an existing branch name | `new` | method has `pattern` |
| 7 | `push` | Push that branch and the test-user commits to `origin`? 1) yes 2) no (pattern-path cells become NOT_RUN) | `yes` | method has `pattern` |
| 8 | `logins` | VM checks need you to sign in once per test VM in a browser. 1) I'll be around 2) skip those checks | `skip` | modes has `vm` |
| 9 | `cleanup` | At the end: 1) delete the test workspaces 2) keep them | `delete` | always |

Asked later, only if needed, the same way: the cluster confirmation (section
1, always), missing inference settings (3), APF setup or skip (4), and
`autoapprove` (6A, only if `overrides/saw-container.yaml` has
`automaticEnrollment` turned off).

Notes on the answers:

- `branch`: Argo CD deploys the pattern from this branch on the remote, and
  the test users are committed to it.
- `profile`: the workspaces tested are the agent sandboxes from
  `list-profiles.py --targets <profile>` (`<workspace> <sandbox> <type>` per
  line). A profile with none (`opencode`, `demo-developer`) has nothing for
  the end-to-end turn to test: say so and ask question 5 again.
- Test user names (lowercase, at most 19 characters): pattern path `valvm`,
  `valpod`, `valkata`; manual path `mvm`, `mpod`, `mkata`. Use others only if
  these already exist on the cluster.

After the last question, give a one-line summary of the choices
(`pattern · all modes · both engines · data-science · new branch · push · skip VM logins · delete`)
and go on; don't wait for another yes, apart from the cluster confirmation.

Make a task list: one item per (method × engine × mode) cell, plus kubeconfig, preflight,
report and cleanup.

### Run folder and recording

Start the run folder once, right after 0b:

```bash
RUN=validation-results/$(date -u +%Y%m%dT%H%M%SZ); mkdir -p "$RUN"
printf 'export KUBECONFIG=%q RUN=%q S=.agents/skills/saw-validate/scripts\n' "$K" "$RUN" > "$RUN/state.env"
echo "$RUN"
source <RUN>/state.env      # every later command starts with this (see below)
$S/report.py --meta "$RUN" cluster=<server> branch=<branch> commit=<sha> \
  profile=<profile> method=<method> modes=<modes> engines=<engines> inference=<kind>
```

Run **every** install, wait and check command through `run-check.sh`. It
keeps the log, records each `PASS`/`FAIL`/`NOTE` line and the exit status in
`$RUN/results.jsonl`, applies a timeout, and always exits 0:

```bash
$S/run-check.sh "$RUN" <method> <engine> <mode> <user> <ws/sandbox or -> <check> [--timeout SECONDS] -- <command...>
$S/run-check.sh "$RUN" <method> <engine> <mode> <user> - <check> --status SKIPPED "<reason>"   # or NOT_RUN
$S/report.py --warn "$RUN" "<warning text>"
```

`<check>` names: `static`, `install`, `wait`, `restart`, `e2e`, `governance`,
`restore`, `cleanup`. Use `-` for engine/mode/user where they don't apply.
Record every skip and every cell you could not run, with the reason: the
report only knows what was recorded.

Agent shells keep no variables between commands. Start **every** command of
the run with `source <RUN>/state.env;` (the literal run folder). Append each
new value as you set it, e.g. `echo "export B=$B ORIG_BRANCH=$ORIG_BRANCH" >> "$RUN/state.env"`
(also `P`, the original revision and engine). The file holds only names,
paths and branches, never a secret.

## 0b. Cluster access: kubeconfig (question 1)

The answer to question 1: a path, or `current` (then `~/.kube/config`).
Never ask for or print the file's contents, and never `cat` it: it holds
credentials.

Check what they gave (`K` = the path):

```bash
K=<path>                                   # absolute, ~ expanded
test -s "$K" && oc --kubeconfig "$K" whoami && oc --kubeconfig "$K" whoami --show-server
oc --kubeconfig "$K" config get-contexts -o name
```

- File missing, or `whoami` fails (expired token, wrong cluster): say so in
  one line and ask question 1 again. Don't continue on a guess.
- Several contexts: ask which one is the test cluster. Don't switch the
  person's file. Make a private copy instead, under `$HOME`, set to that context:
  `install -m 600 "$K" ~/.kube/saw-validate.kubeconfig && oc --kubeconfig ~/.kube/saw-validate.kubeconfig config use-context <ctx>`,
  and use the copy as `K`.
- `K` outside `$HOME`: `./pattern.sh` runs in a container that only mounts
  `$HOME`, so the install would not see it. Copy it the same way to
  `~/.kube/saw-validate.kubeconfig` (mode 600) and use the copy.

Until the run folder exists, start each command with `export KUBECONFIG="$K";`
(agent shells don't keep variables between calls); after that,
`source <RUN>/state.env` sets it. `oc`, `make`, `./pattern.sh` and the
skill's scripts all read it. Record the server, not the
file path, in the report. At cleanup, delete
`~/.kube/saw-validate.kubeconfig` if this run created it and `cleanup=delete`.

## 1. Preflight (read-only)

```bash
export KUBECONFIG="$K"; .agents/skills/saw-validate/scripts/preflight.sh --users valpod,valkata   # container/Kata users of this run
```

- `TOOLS_MISSING` non-empty: stop and tell the person what to install.
  `virtctl`/`openshell` missing: VM checks will be partial; say so.
- `CLUSTER=not-logged-in`: the kubeconfig doesn't work; go back to 0b.
- `KUBECONFIG_IN_HOME=no`: copy it under `$HOME` (0b) before any `./pattern.sh` command.
- Otherwise **show `CLUSTER`, `OC_CONTEXT`, `OC_USER` and ask the person to
  confirm this is a test cluster** before anything changes. No yes, no run.
- `GIT_PUSHED` not `yes` with `branch=current`: Argo CD deploys what is on
  the remote branch, not local commits, so those commits will be pushed.
  Tell the person and ask whether that's fine, or stop. **This is
  the last confirmation; sections 2-4 ask only if something is missing, and
  from section 5 on the run is unattended.**

## 2. Kata (the pattern installs it; the runtime is opt-in)

Only when `kata` is in `modes`. The pattern always installs the OpenShift
sandboxed containers operator, but the Kata **runtime** needs a KataConfig,
which the pattern's `saw-kata` application creates only when it is enabled
(off by default). Creating it reboots the workers once, one machine config
pool at a time.

Before the install, `check-kata.sh` (also in preflight) gives `KATA_STAGE`,
and `$S/kata-enable.py status` gives `KATA_APP` (is Kata already on in Git)
and `KATA_SWITCH`: `global` when the branch has the pattern's
`global.kata.enabled` switch (`make kata-enable`, `make kata-status`), else
`override` (older branches: an `enabled` override on the saw-kata application).
Preflight's `PATTERN_KATA_PARAM=true` means someone turned Kata on with
`make kata-enable`, which lives only in the Pattern's extraParameters:

| `KATA_STAGE` | What to do |
|---|---|
| `ready` | keep Kata; nothing to enable |
| `installing` | keep Kata; the post-install wait below covers it |
| `no-operator` or `no-runtime`, with `KATA_APP=on` | keep Kata; the install creates it |
| `no-operator` or `no-runtime`, with `KATA_APP=off` | ask question 3b (`kata`) |
| `selector-mismatch` | Kata runs on the node, but the `saw-kata` RuntimeClass selects a label no node has (single-node clusters). Ask 3b; `kata=enable` then means `kata-enable.py on --single-node`, which only changes the RuntimeClass selector (no reboot) |
| `incomplete` | WARNING with each `KATA_REASON`, skip Kata (below) |

`KATA_SINGLE_NODE=yes` (one node, or no plain workers): the operator installs
Kata on the master pool, and `saw-kata`'s default selector (`kata-oc`) matches
no node, so enable with `--single-node`. Installing the runtime there
**reboots the only node**: the API, Argo CD and Vault are down for a while
(seen: ~20 min, Vault sealed afterwards until its unseal job ran). Say so in
question 3b, and expect API timeouts during the post-install wait.

`PATTERN_KATA_PARAM=true` with `KATA_APP=off`: every `./pattern.sh make
install` drops that parameter and turns Kata **off** (workers reboot). Treat
the cluster as Kata-on: run `$S/kata-enable.py on` on `$B` (no question needed,
nothing changes on the cluster), and at restore (section 9) run
`YES=1 make kata-enable` right after the restore install, and warn in the
report that the original branch should set `global.kata.enabled` in Git.

`kata=enable` (method `pattern` only; the manual path's Kata users run on the
pattern platform too). Before changing anything:
- the Machine Config Operator must not be degraded:
  `oc get clusteroperator machine-config -o jsonpath='{.status.conditions[?(@.type=="Degraded")].status}'`
  is `False`;
- the nodes must have KVM:
  `KATA_API_SERVER=<server> KATA_NODE_SELECTOR='node-role.kubernetes.io/worker,!node-role.kubernetes.io/control-plane,!node-role.kubernetes.io/master' make kata-worker-check`
  (single node: `KATA_SINGLE_NODE=<node> KATA_NODE_SELECTOR=kubernetes.io/hostname=<node>`).
Either fails: WARNING, skip Kata, nothing changed. Then `$S/kata-enable.py on`
(`on --single-node` when `KATA_SINGLE_NODE=yes`) and commit the changed files
(`values-global.yaml` and/or `values-prod.yaml`, and
`overrides/saw-kata-single-node.yaml`) on `$B` with the **non-Kata** test
users. Don't use `make kata-enable` for the run: the next install drops it.

**Add the Kata user only after Kata is ready**: one added earlier fails
enrollment with `KataConfigNotReady`. So the Kata user goes in a second
commit, after the wait below.
Optional first: `make kata-worker-check` (see docs/kata-workspaces.md) to
confirm the workers have KVM.

**After each pattern install, while Kata is in the run**, wait for the runtime
(the reboots take a while):

```bash
$S/run-check.sh "$RUN" pattern $E kata - - kata-ready --timeout 5400 -- \
  bash -c 'until make -s kata-status && $S/check-kata.sh; do sleep 120; done'
```

(`make kata-status` exists with `KATA_SWITCH=global`; on older branches the
loop is just `until $S/check-kata.sh`.) Then add the Kata user (Keycloak
account, subject, `test-users.py add` including it), commit and push. If it times out, `--warn` with the last
`KATA_REASON` lines (`oc get kataconfig -o yaml`, `oc get mcp` help) and record
the Kata cells SKIPPED "Kata runtime not ready".

**Skipping Kata** (`kata=skip`, `incomplete`, or not ready in time): print a
**WARNING** with the reasons and record it once `$RUN` exists:
`$S/report.py --warn "$RUN" "Kata skipped: <reasons>"` and a
`run-check.sh ... kata <user> - e2e --status SKIPPED "<reason>"` per method
and engine.

## 3. Inference credentials (ask if not set)

Preflight's secrets section reads the file the pattern loads (`VALUES_SECRET`,
else `~/values-secret-secure-agent-workspace.yaml`, else `~/values-secret.yaml`).
What the profile needs (from `list-profiles.py`'s `providers:` line):

- profile has `nvidia` (data-science, ci-nvidia, personal-assistant): the
  `inference` entry needs `provider: build` and an `api_key` **path** to a
  non-empty file (`INFERENCE_KIND=build`, `INFERENCE_API_KEY=ok`). A
  `custom-inference` entry does not serve these profiles: the installer
  refuses a key for another provider.
- profile has `custom-inference`: needs `url` and `model`; `api_key` path may
  be empty only for a keyless `http://` in-cluster endpoint. VM users of a
  custom host also need the host under `custom-inference` in
  `overrides/governance-profiles.yaml` (with APF, re-sign: `make apf-bundle`)
  and egress `extraAllow` (README, "Custom inference").
- profile has `brave`: a `web-search` entry with a key file; without it,
  install with `WEB_SEARCH_ENABLED=false` (pattern) or leave
  `WEB_SEARCH_API_KEY` unset (manual) and note it.

If `INFERENCE` is not `ok` for the chosen profile, **ask the person** for:
the inference endpoint (NVIDIA build.nvidia.com, or the URL of an
OpenAI-compatible endpoint), the model name, and the **path of a file**
holding the API key. Never ask them to paste a key in chat; never print, echo
or log a key. Then update the `inference` entry in that secrets file
(`provider`/`model`/`url` as values, `api_key` as `path:`) and rerun the
secrets check.

**Key files with whitespace** (`KEY_FILES_WITH_WHITESPACE` non-empty,
usually a final newline from `echo key > file`): the loader stores the file
byte for byte, and container/Kata supervisors then reject the credential
("prohibited characters"), which the agent reports as a provider HTTP 500.
VM workspaces strip it, so only container/Kata fail. Ask the person (part of
section 3) to strip the listed files, or with their yes do it:
`printf '%s' "$(cat F)" > F.tmp && mv F.tmp F && chmod 600 F`. Never print
the contents.

Container/Kata users read credentials from `hub/saw-<user>`. If
`INFERENCE_MISSING_PREFIXES` is non-empty, add those prefixes to the
`inference` entry's `vaultPrefixes` (keep `hub` for VM users; add `hub` if the
list lacks it and VM users are in the run), and the same for `web-search`.

If you write a run-specific secrets file instead of editing the person's
(e.g. `$RUN/values-secret.yaml`), load it with `VALUES_SECRET=<file>`, add
`export VALUES_SECRET=<file>` to `state.env`, and record it:
`$S/report.py --meta "$RUN" secrets_file=<file>`. Later reloads (a fixed key)
must use the same file: the plain `~/values-secret.yaml` doesn't write the
per-user `hub/saw-<user>` copies.

## 4. APF gate

Only when `apf` is in `engines`. APF needs (docs/apf.md): `APF_GHCR=ok` and
`APF_SIGNING=ok` in the secrets file, `APF_SEED=ok`, and `APF_BUNDLE=ok`.

- Missing ghcr/signing entries or seed: ask the person whether to set them up
  now (they supply the GitHub user and a token **file** such as `~/.ghcr-token`;
  `make apf-keys` creates the seed) or to skip APF. If skipped: **WARNING**,
  record a `--warn` and `--status SKIPPED "APF prerequisites missing"` for
  every APF cell.
- `APF_BUNDLE` missing/stale: `make apf-bundle`, then `make apf-bundle-check`.
  The bundle is part of the deployment branch: commit it with the test-user
  commit (step 6), under the `push` approval.

## 4b. Test branch

Remember where things were, for the restore: the checked-out branch
(`ORIG_BRANCH=$(git branch --show-current)`) and, from preflight,
`PATTERN_TARGET_REVISION`/`PATTERN_TARGET_REPO` (the branch the installed
pattern follows; `none` when the pattern is not installed).

- `branch=new`:
  ```bash
  B=saw-validate/$(date -u +%Y%m%dT%H%M%SZ)
  git switch -c "$B"
  git push -u origin "$B"            # push=yes
  ```
  Uncommitted changes (`GIT_DIRTY=yes`) stay in the working tree but are not
  on the remote, so the cluster won't see them: `--warn` about it.
- `branch=current`: `B=$ORIG_BRANCH`; push it if it is ahead (`push=yes`).
- `branch=<name>`: `git switch <name>`, `B=<name>`; it must exist on `origin`.

Push only to `origin`, never to `upstream`, and never force-push. Never push
`main` unless the person chose `branch=current` while on `main`. Record
`branch=$B` with `report.py --meta`. Every `./pattern.sh make install` in this
run uses `TARGET_BRANCH="$B" TARGET_ORIGIN=origin`, and every test-user
commit goes on `$B`.

## 5. Static checks (fast, no cluster changes)

```bash
make lint-static
make apf-bundle-check          # only when APF is in the run
```

Run `make test` too only if the person asked for full static validation.
Record them (`check=static`). A failure is recorded and the run goes on, with
a `--warn` that the branch failed static checks.

## 6A. Method `pattern`: `./pattern.sh make install`

Modes are per user in `overrides/saw-users.yaml`, so one install per engine
covers every mode at once. Order: first engine in `engines` (interceptor
first when both), then the other.

**Once, before the first install:**

1. Container/Kata workspaces start without an operator review when
   `overrides/saw-container.yaml` has `automaticEnrollment.enabled: true` and
   `autoApprove: true` (the repo default). If either is `false`: with
   `autoapprove=yes`, set both to `true` on `$B` for this run (reverted at
   cleanup); with `no`, the workspaces wait for a manual review
   (docs/container-installation.md), so record those cells NOT_RUN
   "awaiting operator review" unless they become ready within the wait.
2. Add the users and their Keycloak accounts:
   ```bash
   P=data-science   # the chosen profile
   python3 .agents/skills/saw-validate/scripts/test-users.py add \
     --users vm:valvm,container:valpod,kata:valkata --profile "$P" \
     --subject valpod=PENDING --subject valkata=PENDING   # placeholders, replaced below
   make keycloak-add-users
   make keycloak-user-info KC_USER=valpod    # ownerSubject
   make keycloak-user-info KC_USER=valkata
   python3 .agents/skills/saw-validate/scripts/test-users.py add \
     --users vm:valvm,container:valpod,kata:valkata --profile "$P" \
     --subject valpod=<sub> --subject valkata=<sub>
   ```
   Include only the modes in this run. For a custom-inference profile add
   `--custom-url <url> --model <model>`. On a fresh cluster Keycloak exists
   only after the first install: then add the VM user only, install, and
   add container/Kata users after (`make keycloak-add-users` needs Keycloak).
3. Show the diff (`git diff overrides/ values-prod.yaml charts/governance-interceptor/files/apf`)
   and, with `push=yes`, commit on `$B` and `git push origin "$B"`
   (`push=no`: record the pattern-path cells NOT_RUN "push not approved").
   Commit message example: `test: saw-validate users (valvm, valpod, valkata)`.

**Per engine `E`:**

```bash
TARGET_BRANCH="$B" TARGET_ORIGIN=origin ./pattern.sh make install GOVERNANCE_ENGINE=$E   # add WEB_SEARCH_ENABLED=false if no Brave key
./pattern.sh make load-secrets                        # only if the secrets file changed after the install
./pattern.sh make argo-healthcheck
```

`GOVERNANCE_ENGINE` must be a make argument as shown: `pattern.sh` does not
pass it from the shell environment. After switching engines, VM gateways keep
the old engine until they restart: restart **only the test VM**
(`make saw-restart OPENSHELL_SAW_NAME=valvm`). Run
`make saw-restart-pending` (no CONFIRM) only to *list* other pending VMs, and
report them; never restart VMs this run did not create.

Then wait for each workspace (step 7) and run the checks (step 8).

## 6B. Method `manual`: make quickstart

- **VM** works on any cluster with OpenShift Virtualization and RHBK.
- **container/Kata** via `make saw-create` use the pattern's shared services
  (Argo CD, Vault, saw-users chart). If `PATTERN_INSTALLED=no`, **WARNING** and
  skip them: `--status SKIPPED "manual container/Kata need the pattern platform"`.
- Governance: on a cluster where the pattern is installed, Argo CD owns the
  `governance-interceptor` release. Do not run `make governance-deploy` or
  `make governance-apf` over it; switch the engine with
  `./pattern.sh make install GOVERNANCE_ENGINE=$E` (as in 6A). On a
  quickstart-only cluster: `make governance-deploy` for interceptor, or
  `GHCR_USER=<user> GHCR_TOKEN="$(cat ~/.ghcr-token)" make governance-apf` for APF.

**Platform (once):**
```bash
export KEYCLOAK_NS=saw-keycloak
make quickstart-prereqs-check
make saw-init
make keycloak-check || make keycloak-deploy     # deploy only if missing
```

**VM user `mvm`, per engine `E`:**
```bash
make keycloak-add-user KC_USER=mvm
make keycloak-password KC_USER=mvm SHOW=1       # for the person, see "Logins"
make login                                      # browser: the person signs in as mvm
read -r API_KEY < <key file>; export API_KEY
make saw-create OPENSHELL_SAW_NAME=mvm OWNER=mvm DEPLOYMENT_MODE=vm GOVERNANCE_ENGINE=$E \
  PROFILES=$P PROVIDER=<build|custom-inference> MODEL=<model> [ENDPOINT_URL=<url>]
unset API_KEY
```
`OWNER=mvm` (the signed-in user) skips the interactive owner prompt; do not
feed the prompt an empty stdin, the script exits on it. On the second engine, rerun `saw-create` with the new
`GOVERNANCE_ENGINE` and then `make saw-restart OPENSHELL_SAW_NAME=mvm`.

**Container/Kata user `mpod`/`mkata`** (`M` = container or kata):
```bash
make keycloak-add-user KC_USER=mpod
make keycloak-user-info KC_USER=mpod            # subject
python3 .agents/skills/saw-validate/scripts/test-users.py standalone \
  --user mpod --mode $M --profile $P --subject <sub> --out validation-results/mpod-users.yaml
# credentials under hub/saw-mpod: add the prefix to the secrets file (step 3), then
./pattern.sh make load-secrets
export DEPLOYMENT_MODE=$M OPENSHELL_SAW_NAME=mpod \
  SAW_USERS_VALUES_FILE="$PWD/validation-results/mpod-users.yaml" SAW_INSTALL_NAMESPACE=saw-workspaces
make saw-preflight && make saw-create
```
The standalone file auto-approves its own site (test clusters only; tell the
person before using it).

## 7. Wait for the workspaces

Poll; do not tail logs forever. Run each wait as a `run-check.sh ... wait
--timeout <s> -- bash -c '<poll loop>'` so a timeout is recorded as FAIL and
the run continues (later checks for that workspace still run and show what
is broken).

- VM (up to 30 min): `make saw-status OPENSHELL_SAW_NAME=<u>` until install
  and apply are `Done`.
- container/Kata (up to 20 min):
  `oc -n vp-gitops get applications.argoproj.io | grep -E 'saw-<u>|saw-c-'` all
  Synced/Healthy, and `oc get sandboxes.agents.x-k8s.io -n saw-<u>` Ready.

**Logins (VM checks need the openshell CLI as the workspace owner):**
`make saw-configure OPENSHELL_SAW_NAME=<u>` then `make login`. `make login`
opens a browser: give the person the user name and the
`make keycloak-password KC_USER=<u> SHOW=1` command, ask them to sign in,
and wait. With `logins=skip`, or if nobody answers within 15 minutes, run the
checks that need no CLI and record the rest `--status NOT_RUN "no CLI login"`.

## 8. Checks per workspace and engine

For each target from `list-profiles.py --targets $P` (`<ws> <sb> <type>`):
```bash
scripts/e2e-workspace.sh --mode <vm|container|kata> --user <u> --workspace <ws> --sandbox <sb>
```
(W1 Argo, W2 running, W3 Kata runtime class, W4 real model turn with a nonce,
W5 tool gate recorded the call, W6 OCSF event.) A NemoClaw sandbox runs the
same OpenClaw turn. For a custom Kata class add `--kata-class <class>` (and
`--supervisor-class <class>` when the supervisor runs in a different one).

Then the governance check, all users of this run at once:
```bash
.agents/skills/saw-validate/scripts/verify-governance.sh $E valvm:vm valpod:container valkata:kata
```
(G1-G3 engine objects; G4 gateway binding count, one per RPC phase, read
from the charts: interceptor VM 5 and container 8 today, APF on a VM any other
count; G5
approved `nvidia` provider accepted and unapproved `custom` denied.) A G4
mismatch right after a switch means the gateway has not restarted: restart
the test workspace and rerun once before calling it FAIL.

APF with container/Kata users: their gateways hard-code `binding_policy =
"allowlist"`, which APF's bindings can't satisfy; G4 reports this as a KNOWN
GAP failure. Record it as such in the report rather than retrying.

**When a container/Kata W4 fails, or a sandbox isn't Ready**, run the
read-only diagnosis and record it (`check=diagnose`):
```bash
$S/run-check.sh "$RUN" <method> $E <mode> <u> - diagnose -- $S/diagnose-container.sh <u>
```
It names the two causes seen so far: D1/D2 a key stored with whitespace;
D3 with D5 the session-CA race (reconciler can't start or resume sandboxes),
D4 whether the reconciler runs the pinned runtime image. Fixes, in order:
1. Key: strip the file, reload the run's secrets file (`VALUES_SECRET`), wait
   for the ExternalSecret to sync (or annotate it `force-sync=<now>`), check
   D2. Then restart the supervisors **only if D3 doesn't fail**.
2. Session-CA race or an image change: needs a runtime image with the fix
   (>= `db481d73`) pinned in `overrides/saw-container.yaml`, then a
   re-enrollment: remove the user (`test-users.py remove`, or edit), push,
   wait until Argo deleted its apps and namespaces, then
   `test-users.py add ... --generation <user>=<N+1>`, push. Under `push=yes`.

Optional deeper checks when asked: `make test-credential-isolation
OPENSHELL_SAW_NAME=<vm user>`, `make governance-demo OPENSHELL_SAW_NAME=<vm user>`
with `PAUSE=false`.

Save every command's output under `validation-results/<UTC timestamp>/`
(`<method>-<engine>-<user>-<check>.log`). That folder is gitignored.

## 9. Restore and clean up

1. Branch and engine: put the cluster back where it was, in one install:
   the branch it followed (`PATTERN_TARGET_REVISION`) and the engine it had
   (`PATTERN_ENGINE_APF_APP`: `present` means APF):
   `TARGET_BRANCH=<original revision> TARGET_ORIGIN=origin ./pattern.sh make install GOVERNANCE_ENGINE=<original>`,
   then restart the test VMs only. Do the test-user removal (2) first if
   `cleanup=delete`, so Argo CD prunes them while it still follows `$B`.
   If the pattern was not installed before this run (`none`), the cluster
   keeps following `$B`: leave the branch in place and say so in the report.
   Finally `git switch "$ORIG_BRANCH"` locally.
   If this run enabled Kata (`kata=enable`) and the original branch has
   it off, that restore install removes the KataConfig and the workers
   reboot again. If Kata was on only through `make kata-enable`
   (`PATTERN_KATA_PARAM=true`), run `YES=1 make kata-enable` right after the
   restore install, or Kata goes off. With `cleanup=keep`, skip the restore install
   and leave the cluster on `$B` instead, and say so in the report.
2. With `cleanup=delete`:
   - pattern users: `python3 .agents/skills/saw-validate/scripts/test-users.py remove`,
     revert any `automaticEnrollment` change this run made to `overrides/saw-container.yaml`,
     commit on `$B` and push (under `push=yes`). With `branch=new`, after the
     restore install moved the cluster off `$B`, delete it:
     `git push origin --delete "$B"` and `git branch -D "$B"` (keep it if the
     cluster still follows it). `pruneOnRemove: true` removes VMs
     and namespaces with the entries.
   - manual users: `make saw-delete OPENSHELL_SAW_NAME=<u>` (with the same
     `DEPLOYMENT_MODE`/`SAW_USERS_VALUES_FILE` exports used to create it).
   - Keycloak accounts: leave them unless asked.
3. If 0b made `~/.kube/saw-validate.kubeconfig` and `cleanup=delete`, delete it.
   Record restore and cleanup with `run-check.sh` (`check=restore`/`cleanup`).
4. Never `make uninstall`, delete Keycloak, or touch users this run did not create.

## 10. Report (always)

Always the last step, also after failures or if the run had to end early:

```bash
$S/report.py "$RUN"        # writes $RUN/report.md and prints it
```

The report has the overall verdict (PASS, FAIL, or INCOMPLETE when cells were
not run), the run facts, every warning, a results table (one row per method ×
engine × mode × user × sandbox × check, with the W1-W6/G1-G5 step results),
each failure with its failing steps and the end of its log, and the notes.
Show the person the verdict, the totals and the failures, and give them the
path of `report.md`. Add what was left on the cluster (kept workspaces,
`~/.kube/saw-validate.kubeconfig`). If a run was interrupted, the same command
rebuilds the report from `results.jsonl`.

## Rules

- Use only the kubeconfig the person gave (0b), exported on every command.
- Push only `$B` to `origin`; never `upstream`, never a force-push, never `main`
  unless it is the branch the person chose.
- Get approvals up front (section 0): pushes, auto-approve, logins,
  cleanup. Act on those answers; don't ask again mid-run. Something that
  needs a new approval nobody gave: record it NOT_RUN with the reason and move on.
- Never print, echo, log or commit a secret value; keys go in files referred
  to by `path:`. `values-secret.yaml` is gitignored; keep it that way.
- Never delete supervisor or sandbox pods to "refresh" something while
  `diagnose-container.sh` D3 fails: a deleted supervisor suspends its sandbox,
  and only a healthy reconciler resumes it.
- Give each different command its own `run-check.sh` check name; a rerun of
  the same check replaces the earlier attempt in the report.
- Enable Kata only with `kata=enable`, only through `kata-enable.py` on `$B`;
  never create a KataConfig by hand. Never restart VMs this run did not create, or run
  `make saw-restart-pending CONFIRM=yes`.
- Never stop the run for a failed check. A command that fails twice the same
  way: record FAIL, move on to the next check and cell. Only a lost cluster
  (kubeconfig stops working) ends the run early: record the remaining cells
  NOT_RUN and still write the report.
