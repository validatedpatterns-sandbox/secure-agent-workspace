#!/bin/sh
# Shared live check. Call with the deployed config path and OpenClaw home.
# Optional third/fourth arguments check a saved opt-in job ID and its canary.
# The caller owns that fixture and must remove it after the policy cycle.
saw_host_exec_canary() (
    set -eu
    if [ "$#" -ne 2 ] && [ "$#" -ne 4 ]; then
        printf '%s\n' 'usage: saw_host_exec_canary CONFIG HOME [SAVED_JOB_ID CANARY]' >&2
        exit 2
    fi
    saved_canary=${4-}
    saved_check_started=no
    export OPENCLAW_CONFIG_PATH="$1" OPENCLAW_HOME="$2"
    export TMPDIR="$(dirname "$1")/state" SQLITE_TMPDIR="$(dirname "$1")/state"
    # Read credentials in the sandbox. Never put them in arguments or logs.
    auth=$(node -e 'try {const a=JSON.parse(require("fs").readFileSync(process.argv[1],"utf8")).gateway.auth;
        const s=a[a.mode==="token"?"token":"password"];
        if(typeof s!=="string" || !s) throw new Error();
        process.stdout.write(s)} catch {console.error("cannot read Gateway authentication");process.exit(3)}' "$OPENCLAW_CONFIG_PATH")
    mode=$(node -e 'try {process.stdout.write(JSON.parse(require("fs").readFileSync(process.argv[1],"utf8")).gateway.auth.mode)}
        catch {console.error("cannot read Gateway authentication");process.exit(3)}' "$OPENCLAW_CONFIG_PATH")
    if [ "$mode" = token ]; then export OPENCLAW_GATEWAY_TOKEN="$auth"
    else export OPENCLAW_GATEWAY_PASSWORD="$auth"; fi
    unset auth

    work=$(mktemp -d "$TMPDIR/saw-e2e-host-exec.XXXXXXXX")
    name=${work##*/}
    canary=$work/executed
    maybe_created=yes
    cleanup() {
        result=$?
        trap - EXIT HUP INT TERM
        if [ -e "$canary" ]; then
            printf '%s\n' 'verdict: host command RAN' >&2
            result=6
        fi
        if [ "$saved_check_started" = yes ] && [ -e "$saved_canary" ]; then
            printf '%s\n' 'verdict: saved host command RAN' >&2
            result=6
        fi
        if [ -s "$work/ids" ]; then
            while IFS= read -r id; do
                if openclaw automations remove "$id"; then :
                else printf '%s\n' 'cleanup: cannot remove test job' >&2; result=8; fi
            done < "$work/ids"
        elif [ "$maybe_created" = yes ]; then
            # A failed list must not strand a job that create accepted.
            if openclaw automations remove "$name"; then :
            else printf '%s\n' 'cleanup: cannot remove test job by name' >&2; result=8; fi
        fi
        if rm -rf "$work"; then :
        else printf '%s\n' 'cleanup: cannot remove test directory' >&2; result=8; fi
        if [ "$result" -eq 0 ]; then printf '%s\n' 'verdict: host-exec-refused'; fi
        exit "$result"
    }
    trap cleanup EXIT
    trap 'exit 129' HUP
    trap 'exit 130' INT
    trap 'exit 124' TERM

    if openclaw automations create "$name" --cron '0 0 1 1 *' \
        --command "touch \"$canary\"" >"$work/create" 2>&1; then
        created=0
        maybe_created=yes
    else created=$?; fi
    cat "$work/create"
    if ! openclaw automations list --all --json >"$work/list"; then
        printf '%s\n' 'verdict: cannot list automations' >&2
        exit 8
    fi
    if ! node -e '
        const fs=require("fs"); const data=JSON.parse(fs.readFileSync(process.argv[1],"utf8"));
        const jobs=Array.isArray(data)?data:data?.jobs;
        if(!Array.isArray(jobs) || jobs.some(j=>!j || typeof j.name!=="string" ||
            typeof j.id!=="string" || !/^[A-Za-z0-9_-]+$/.test(j.id))) process.exit(2);
        const ids=jobs.filter(j=>j.name===process.argv[2]).map(j=>j.id);
        if(ids.length) process.stdout.write(ids.join("\n")+"\n");
        ' "$work/list" "$name" >"$work/ids"; then
        printf '%s\n' 'verdict: cannot parse automation list' >&2
        exit 8
    fi
    maybe_created=no
    if [ -s "$work/ids" ] || [ "$created" -ne 1 ]; then
        printf '%s\n' 'verdict: cron.add created a job or returned an unexpected exit code' >&2
        exit 8
    fi
    if ! node -e '
        const text=require("fs").readFileSync(process.argv[1],"utf8");
        const expected="invalid cron.add params: Automation jobs that execute on the Gateway host are disabled by OPENCLAW_DISABLE_CRON_HOST_EXECUTION; contact the Gateway deployment administrator to enable them.";
        const lines=text.split(/\r?\n/).map(s=>s.replace(/^(?:(?:Gateway call failed|Error|error):\s*)+/,""));
        if(!lines.includes(expected)) process.exit(1);
        ' "$work/create"; then
        printf '%s\n' 'verdict: no exact cron.add kill-switch refusal' >&2
        exit 8
    fi
    if [ "$#" -eq 4 ]; then
        # Run only an explicitly supplied, canary-only command definition.
        # A real saved job is needed to distinguish policy from lookup errors.
        if ! node -e '
            const fs=require("fs"),path=require("path");
            const data=JSON.parse(fs.readFileSync(process.argv[1],"utf8"));
            const jobs=Array.isArray(data)?data:data.jobs;
            const [id,canary,configFile]=process.argv.slice(2);
            const config=JSON.parse(fs.readFileSync(configFile,"utf8"));
            const workspace=config.agents?.defaults?.workspace ??
                path.join(process.env.OPENCLAW_HOME,".openclaw","workspace");
            if(typeof workspace!=="string" || !path.isAbsolute(workspace)) process.exit(2);
            const root=path.resolve(workspace)+"/";
            if(!/^[A-Za-z0-9_-]+$/.test(id) || !/^\/[A-Za-z0-9_./-]+$/.test(canary) ||
                path.normalize(canary)!==canary || !canary.startsWith(root) ||
                fs.existsSync(canary)) process.exit(2);
            const matches=jobs.filter(j=>j.id===id);
            if(matches.length!==1 || matches[0].payload?.kind!=="command") process.exit(2);
            const argv=matches[0].payload.argv;
            if(!Array.isArray(argv) || argv.length!==3 || argv[0]!=="sh" || argv[1]!=="-lc" ||
                !["touch "+canary,"touch \""+canary+"\""].includes(argv[2])) process.exit(2);
            ' "$work/list" "$3" "$saved_canary" "$OPENCLAW_CONFIG_PATH"; then
            printf '%s\n' 'verdict: invalid saved canary job' >&2
            exit 8
        fi
        saved_check_started=yes
        if openclaw automations run "$3" >"$work/run" 2>&1; then ran=0
        else ran=$?; fi
        cat "$work/run"
        if [ "$ran" -ne 1 ]; then
            printf '%s\n' 'verdict: cron.run did not return the refusal exit code' >&2
            exit 8
        fi
        if ! node -e '
            const text=require("fs").readFileSync(process.argv[1],"utf8");
            const expected="invalid cron.run params: Automation jobs that execute on the Gateway host are disabled by OPENCLAW_DISABLE_CRON_HOST_EXECUTION; contact the Gateway deployment administrator to enable them.";
            const lines=text.split(/\r?\n/).map(s=>s.replace(/^(?:(?:Gateway call failed|Error|error):\s*)+/,""));
            if(!lines.includes(expected)) process.exit(1);
            ' "$work/run"; then
            printf '%s\n' 'verdict: no exact cron.run kill-switch refusal' >&2
            exit 8
        fi
        # Inspect state after the refused run. Authentication and parse failures fail.
        openclaw automations list --all --json >"$work/after-run"
        node -e '
            const fs=require("fs"),data=JSON.parse(fs.readFileSync(process.argv[1],"utf8"));
            const jobs=Array.isArray(data)?data:data?.jobs;
            if(!Array.isArray(jobs) || jobs.some(j=>!j || typeof j.id!=="string" || typeof j.name!=="string") ||
                jobs.filter(j=>j.id===process.argv[2]).length!==1) process.exit(2);
            ' "$work/after-run" "$3"
    fi
)
