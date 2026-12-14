#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# nexus-6e-parallel: the parallel form of Step 6e (the upgrade rehearsal), a release gate under Sam's
# ruling of 2026-12-14: per-start runs on different hosts whose verdicts a merge step combines.
#
# What it does, from a worktree (laptop side, nothing heavy runs here):
#   1. `scripts/upgrade_rehearsal_merge.py plan` splits the starts the serial run would run for this
#      candidate over the hosts, balanced by time (7.76.0, the longest, shares its host with one start);
#   2. one background `lab-remote --host <h>! -c lab-m --fetch <file> -- tests/e2e/upgrade-rehearsal.sh
#      --from-version <starts> --json-out <file>` per host, in parallel;
#   3. when every part has ended, `upgrade_rehearsal_merge.py merge` over the fetched verdicts prints each
#      start's step table and the usual "UPGRADE REHEARSAL GATE: <word> ..." last line, and this script
#      exits with its code (0 PASSED, 1 FAILED, 2 NOT RUN or NOT THE RELEASE GATE).
#
# One part per host, because lab-remote keeps one copy of a worktree per host and takes one run at a
# time per copy (exit 98 on a second run on the same host). Two parts on one host would need two
# worktrees; this script does not do that. The host is pinned with `--host chas!`, `--host qwent!`: the
# `!` form holds the pin where a plain `--host chas` may be redirected to another host (labrun PR #277),
# which would put both parts on one host. Both are lab-m (8c/16G), the class
# the serial gate runs in; qwent has lab-m.
#
# Usage: tests/e2e/upgrade-rehearsal-parallel.sh [options] [-- driver flags for every part]
#   --hosts chas,qwent     one part per host (default chas,qwent)
#   --class lab-m          lab-remote class of each part
#   --wait MIN             lab-remote --wait: wait for a host's copy to be free (exit 98 otherwise)
#   --out DIR              verdicts, logs and the merged verdict (default output/upgrade-rehearsal-parallel/<tree>-<time>, inside the worktree, git-ignored)
#   --candidate X.Y.Z, --published-versions CSV    for `plan`: the candidate (default this tree's pyproject version) and an offline PyPI listing
#   --dry-run              print the lab-remote and merge commands and run nothing
# A driver flag after `--` (--engine-jar, a ceiling, ...) is a non-default option: the merge ends NOT THE RELEASE GATE.
# Do not use lab-remote's --no-git: a part records the tree sha it ran from, and a copy without git has none.
# Run it in the background with its output in a file; it prints each part's own gate line as it ends.
set -euo pipefail

# shellcheck source=lib/python.sh disable=SC1091
source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/lib/python.sh"
e2e_python_resolve 11 || {
    echo "UPGRADE REHEARSAL GATE: NOT RUN: no usable Python for the harness (see the message above)"
    exit 2
}

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
HOSTS="chas,qwent"
CLASS="lab-m"
WAIT=""
OUT=""
DRY=0
PLAN_ARGS=()
EXTRA=()
while [ $# -gt 0 ]; do
    case "$1" in
        --hosts) HOSTS="$2"; shift 2 ;;
        --class) CLASS="$2"; shift 2 ;;
        --wait) WAIT="$2"; shift 2 ;;
        --out) OUT="$2"; shift 2 ;;
        --candidate) PLAN_ARGS+=(--candidate "$2"); shift 2 ;;
        --published-versions) PLAN_ARGS+=(--published-versions "$2"); shift 2 ;;
        --dry-run) DRY=1; shift ;;
        -h|--help)
            sed -n '2,/^set -euo/p' "${BASH_SOURCE[0]}" | sed '$d' | sed 's/^# \{0,1\}//'
            exit 0
            ;;
        --) shift; EXTRA=("$@"); break ;;
        *) echo "UPGRADE REHEARSAL GATE: NOT RUN: unknown option $1 (see --help)"; exit 2 ;;
    esac
done

IFS=',' read -r -a HOST_LIST <<<"$HOSTS"
MERGE="$REPO_ROOT/scripts/upgrade_rehearsal_merge.py"
PLAN_OUT="$("$E2E_PYTHON" "$MERGE" plan --parts "${#HOST_LIST[@]}" "${PLAN_ARGS[@]+"${PLAN_ARGS[@]}"}")" || {
    echo "UPGRADE REHEARSAL GATE: NOT RUN: the start plan could not be made (see the message above)"
    exit 2
}
PLAN=()
while IFS= read -r line; do
    [ -n "$line" ] && PLAN+=("$line")
done <<<"$PLAN_OUT"
if [ "${#PLAN[@]}" -eq 0 ]; then
    echo "UPGRADE REHEARSAL GATE: NOT RUN: the start plan is empty"
    exit 2
fi

STAMP="$(git -C "$REPO_ROOT" rev-parse --short=12 HEAD 2>/dev/null || echo nogit)-$(date +%Y%m%d-%H%M%S)"
OUT="${OUT:-output/upgrade-rehearsal-parallel/$STAMP}"
case "$OUT" in /*|*..*) echo "UPGRADE REHEARSAL GATE: NOT RUN: --out must be a path inside the worktree"; exit 2 ;; esac

cd "$REPO_ROOT" || exit 1
mkdir -p "$OUT"
rm -f "$OUT"/part-*.json "$OUT"/part-*.out "$OUT"/merged.json

PARTS_N="${#PLAN[@]}"
FILES=()
for i in "${!PLAN[@]}"; do
    FILES+=("$OUT/part-$((i + 1)).json")
done
part_cmd() { # part index -> CMD (an array)
    local i=$1
    CMD=(lab-remote --host "${HOST_LIST[$i]}!" -c "$CLASS")
    [ -n "$WAIT" ] && CMD+=(--wait "$WAIT")
    CMD+=(--fetch "${FILES[$i]}" -- tests/e2e/upgrade-rehearsal.sh --from-version "${PLAN[$i]}" --json-out "${FILES[$i]}")
    CMD+=("${EXTRA[@]+"${EXTRA[@]}"}")
}
MERGE_CMD=("$E2E_PYTHON" "$MERGE" merge --json-out "$OUT/merged.json" "${FILES[@]}")
if [ "$DRY" = 1 ]; then
    for i in "${!PLAN[@]}"; do
        part_cmd "$i"
        echo "DRY RUN: ${CMD[*]}"
    done
    echo "DRY RUN: ${MERGE_CMD[*]}"
    exit 0
fi

PIDS=()
cleanup() {
    local pid
    for pid in "${PIDS[@]+"${PIDS[@]}"}"; do
        kill -TERM "$pid" 2>/dev/null || true
    done
}
trap 'cleanup; exit 130' INT TERM HUP

echo "upgrade rehearsal (parallel): tree $STAMP, $PARTS_N parts, output in $OUT"
for i in "${!PLAN[@]}"; do
    n=$((i + 1))
    echo "part $n on ${HOST_LIST[$i]}: ${PLAN[$i]}"
    part_cmd "$i"
    "${CMD[@]}" >"$OUT/part-$n.out" 2>&1 &
    PIDS+=("$!")
done

for i in "${!PIDS[@]}"; do
    n=$((i + 1))
    rc=0
    wait "${PIDS[$i]}" || rc=$?
    echo "part $n (${HOST_LIST[$i]}) ended, lab-remote exit $rc: $(grep -E '^UPGRADE REHEARSAL GATE:' "$OUT/part-$n.out" | tail -n1 || true)"
    if [ ! -f "${FILES[$i]}" ]; then
        echo "part $n left no verdict file; the end of its output:"
        tail -n 15 "$OUT/part-$n.out" | sed 's/^/    /'
    fi
done
PIDS=()

rc=0
"${MERGE_CMD[@]}" || rc=$?
exit "$rc"
