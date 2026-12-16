#!/bin/sh
# Shared live check. Call with the deployed config path and OpenClaw home.
# This checks cron.add only; cron.run needs a saved opt-in job.
saw_host_exec_canary() (
    set -eu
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
    if [ -s "$work/ids" ] || [ "$created" -eq 0 ]; then
        printf '%s\n' 'verdict: cron.add accepted a host command' >&2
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
)
