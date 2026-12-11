#!/usr/bin/env bash
# Run one check, keep its log, record its result, and never stop the run.
#
#   run-check.sh <run_dir> <method> <engine> <mode> <user> <target> <check> [--timeout S] -- <command...>
#   run-check.sh <run_dir> <method> <engine> <mode> <user> <target> <check> --status SKIPPED|NOT_RUN|FAIL|PASS "<reason>"
#
# <target> is the sandbox (<workspace>/<sandbox>) or "-". <check> names the
# step: install, wait, e2e, governance, static, restore, cleanup, ... Use a
# distinct <check> for each different command (e.g. keycloak-users, not install).
#
# PASS/FAIL lines are step results only for checks that print them (e2e,
# governance, wait, kata-ready); for any other check (install, static, ...) a
# FAIL line is kept as a note and the exit status decides.
#
# The command's output goes to <run_dir>/logs/<method>-<engine>-<mode>-<user>-<check>[-<target>]-<time>.log.
# Every PASS/FAIL/NOTE line it prints (e2e-workspace.sh, verify-governance.sh
# style), and the overall result, become JSON lines in <run_dir>/results.jsonl
# for report.py. A failing or timed-out command is recorded as FAIL; this
# script itself always exits 0 so the run goes on to the next cell.
set -uo pipefail

[ $# -ge 8 ] || { echo "usage: see the header of $0" >&2; exit 2; }
run_dir="$1" method="$2" engine="$3" mode="$4" user="$5" target="$6" check="$7"; shift 7
mkdir -p "$run_dir/logs"
here="$(cd "$(dirname "$0")" && pwd)"

# One id per invocation: a rerun of the same check replaces the earlier attempt
# in the report, and each attempt keeps its own log.
attempt="$(date -u +%Y%m%dT%H%M%SZ)-$$"
record() {  # status detail [sub] [log]
  SAW_ATTEMPT="$attempt" python3 "$here/report.py" --append "$run_dir" \
    "$method" "$engine" "$mode" "$user" "$target" "$check" "$1" "$2" "${3:-}" "${4:-}"
}

if [ "$1" = --status ]; then
  record "$2" "${3:-}"
  echo "recorded $check $2 for $user ${target}"
  exit 0
fi

timeout_s=3600
if [ "$1" = --timeout ]; then timeout_s="$2"; shift 2; fi
[ "$1" = -- ] && shift

safe_target="$(tr '/' '_' <<<"$target")"
log="$run_dir/logs/${method}-${engine}-${mode}-${user}-${check}$([ "$target" = - ] || echo "-$safe_target")-${attempt}.log"
started="$(date -u +%FT%TZ)"
{ echo "# $started  $*"; echo; } >"$log"

limit=()
if command -v timeout >/dev/null; then limit=(timeout "$timeout_s")
elif command -v gtimeout >/dev/null; then limit=(gtimeout "$timeout_s"); fi

"${limit[@]}" "$@" 2>&1 | tee -a "$log"
rc=${PIPESTATUS[0]}

# Per-step lines, colors stripped; "=== W4 ... ===" headers name the step.
case "$check" in e2e|governance|wait|kata-ready|diagnose) steps=yes ;; *) steps=no ;; esac
parsed="$(python3 - "$log" <<'PY'
import re, sys
step = ""
for raw in open(sys.argv[1], errors="replace"):
    line = re.sub(r"\x1b\[[0-9;]*m", "", raw).rstrip()
    m = re.match(r"\s*=== (\S+)", line)
    if m:
        step = m.group(1)
        continue
    m = re.match(r"\s*(PASS|FAIL|NOTE)\s+(.*)", line)
    if m:
        detail = m.group(2)
        g = re.match(r"(G\d|W\d|D\d)\s+(.*)", detail)
        sub, detail = (g.group(1), g.group(2)) if g else (step, detail)
        print(f"{m.group(1)}\t{sub}\t{detail}")
PY
)"
while IFS=$'\t' read -r st sub detail; do
  [ -n "$st" ] || continue
  [ "$steps" = no ] && [ "$st" = FAIL ] && st=NOTE
  record "$st" "$detail" "${sub:-log}" "$log"
done <<<"$parsed"

if [ "$rc" = 0 ]; then
  record PASS "exit 0" "" "$log"
elif [ "$rc" = 124 ]; then
  record FAIL "timed out after ${timeout_s}s" "" "$log"
else
  record FAIL "exit $rc: $(sed 's/\x1b\[[0-9;]*m//g' "$log" | grep -v '^\s*$' | tail -1 | cut -c1-200)" "" "$log"
fi
echo "recorded $check for $user ${target}: rc=$rc (log: $log)"
exit 0
