#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# nexus-6e-parallel: the parallel form of Step 6e (the upgrade rehearsal), a release gate under Sam's
# ruling of 2026-12-14: the starts are split over hosts, one part (one lab-remote run, one grant) per host, and the
# parts' verdicts are combined by a merge step.
#
# What it does, from a worktree (laptop side, nothing heavy runs here):
#   1. `scripts/upgrade_rehearsal_merge.py plan` splits the starts the serial run would run for this
#      candidate over the hosts, balanced by time (7.76.0, the longest, shares its host with one start);
#   2. one background `lab-remote --host <h>! -c <class> --fetch <file> -- tests/e2e/upgrade-rehearsal.sh
#      --from-version <starts> --json-out <file> --run-id <id>` per host, in parallel; each part's output
#      goes to part-N.out and, when it ends, its lab-remote exit code to part-N.rc;
#   2b. before that dispatch, each part's host gets the shared seed store's baked entries for its starts
#      (`scripts/upgrade_rehearsal_seed_store.py fetch`, relayed through this laptop: hellmini cannot ssh to chas);
#      a fetch that cannot finish says why in part-N.fetch and in this output, and that start seeds in full; a store
#      entry that cannot serve this tree (another SEED_FORMAT, Python or prepare command) is not relayed and is
#      listed in one "SEEDS NEED A BAKE" block before dispatch, with the command that rebakes it;
#      the same fetch puts each start's baked install cache (the uv wheel cache of its install-prev, so that step does not wait
#      on a PyPI download of torch) in the host's install root; a start the store has none for, or holds one this host
#      refuses (a uv of another minor version, or a store copy whose unpacked tree failed its own digest here), is listed in one "INSTALL CACHES
#      MISSING" block with the command that bakes it, and installs from PyPI as it always did (no gate input);
#   3. when every part has ended, `upgrade_rehearsal_merge.py merge` over the fetched verdicts, the exit
#      codes and the last gate lines prints each start's step table and the usual "UPGRADE REHEARSAL GATE:
#      <word> ..." last line, and this script exits with its code (0 PASSED, 1 FAILED, 2 NOT RUN or NOT THE
#      RELEASE GATE). The tree the parts ran (HEAD and uncommitted changes) must still be this worktree's:
#      a code change after the run voids it (NOT RUN). A part counts as clean only with exit 2 and a last line of NOT THE RELEASE GATE; exit 1
#      or a FAILED line (a surviving postmaster, a failed wheel build) fails the gate whatever its verdict
#      file says. Exit 98, 137, 255 (an ssh drop or a failed fetch) or no verdict is NOT RUN.
#
# One part per host, because lab-remote keeps one copy of a worktree per host and takes one run at a time
# per copy (exit 98 on a second run on the same host). Two parts on one host would need two worktrees;
# this script does not do that. The host is pinned with the `!` form (`--host chas!`): a plain `--host chas`
# may be redirected to another host (labrun PR #277), which would put both parts on one host.
#
# Usage: tests/e2e/upgrade-rehearsal-parallel.sh [options] [-- driver flags for every part]
#   --hosts chas,qwent     one part per host (default chas,qwent); names only, no `!`, no repeats
#   --class lab-m          lab-remote class of every part, or per host: --class chas=lab-m,qwent=lab-4c8g
#                          (default lab-m; qwent runs lab-4c8g or smaller while develop CI has shards queued,
#                          AGENTS.md rule 12; that class has no reading for this gate yet)
#   --wait MIN             lab-remote --wait: wait for a host's copy to be free (exit 98 otherwise)
#   --out DIR              verdicts, outputs and the merged verdict (default
#                          output/upgrade-rehearsal-parallel/<tree>-<time>, inside the worktree, git-ignored);
#                          a directory that already exists is refused
#   --candidate X.Y.Z, --published-versions CSV    for `plan`: the candidate (default this tree's pyproject
#                          version) and an offline PyPI listing
#   --seed-dest H=U@A[,..] where to fetch each host's seeds with ssh (default chas=nxtest@chas,
#                          hellmini=hhildebrand@hellmini,qwent=nxtest@qwent-test: lab-remote's own ssh for each;
#                          a host not named is not fetched to)
#   --seed-store U@A       the host with the shared seed store (default nxtest@chas)
#   --no-seed-fetch        do not fetch (also NEXUS_UPGRADE_REHEARSAL_SEED_FETCH=0); every start seeds unless its
#                          host's own cache holds the entry. A seed fetch changes no criterion and is not a non-default setting
#   --dry-run              print the seed fetch, lab-remote and merge commands and run nothing
# A driver flag after `--` (--engine-jar, a ceiling, ...) is a non-default option: the merge ends NOT THE RELEASE GATE.
# Do not use lab-remote's --no-git: a part records the tree sha it ran from, and a copy without git has none.
# $OUT/commands.txt holds each part's command and the merge command: a dead part is rerun by its line there
# (output to part-N.out, its exit code to part-N.rc) and the merge line run again.
# Run it in the background with its output in a file; it prints each part's own gate line as it ends.
set -euo pipefail

die() {
    echo "UPGRADE REHEARSAL GATE: NOT RUN: $*"
    exit 2
}

# shellcheck source=lib/python.sh disable=SC1091
source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/lib/python.sh"
e2e_python_resolve 11 || die "no usable Python for the harness (see the message above)"

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
HOSTS="chas,qwent"
CLASS_SPEC="lab-m"
SEED_FETCH=1
[ "${NEXUS_UPGRADE_REHEARSAL_SEED_FETCH:-1}" = 0 ] && SEED_FETCH=0
SEED_DEST_SPEC="chas=nxtest@chas,hellmini=hhildebrand@hellmini,qwent=nxtest@qwent-test"
SEED_STORE_HOST="nxtest@chas"
WAIT=""
OUT=""
DRY=0
PLAN_ARGS=()
EXTRA=()
value() { # value <argument count> <option>: the option needs a value
    [ "$1" -ge 2 ] || die "$2 needs a value (see --help)"
}
while [ $# -gt 0 ]; do
    case "$1" in
        --hosts) value $# "$1"; HOSTS="$2"; shift 2 ;;
        --class) value $# "$1"; CLASS_SPEC="$2"; shift 2 ;;
        --wait) value $# "$1"; WAIT="$2"; shift 2 ;;
        --seed-dest) value $# "$1"; SEED_DEST_SPEC="$2"; shift 2 ;;
        --seed-store) value $# "$1"; SEED_STORE_HOST="$2"; shift 2 ;;
        --no-seed-fetch) SEED_FETCH=0; shift ;;
        --out) value $# "$1"; OUT="$2"; shift 2 ;;
        --candidate) value $# "$1"; PLAN_ARGS+=(--candidate "$2"); shift 2 ;;
        --published-versions) value $# "$1"; PLAN_ARGS+=(--published-versions "$2"); shift 2 ;;
        --dry-run) DRY=1; shift ;;
        -h|--help)
            sed -n '2,/^set -euo/p' "${BASH_SOURCE[0]}" | sed '$d' | sed 's/^# \{0,1\}//'
            exit 0
            ;;
        --) shift; EXTRA=("$@"); break ;;
        *) die "unknown option $1 (see --help)" ;;
    esac
done

# --hosts: at least one name, none empty, none carrying the pin, none twice
case "$HOSTS" in ""|,*|*,|*,,*) die "--hosts '$HOSTS' has an empty host name" ;; esac
IFS=',' read -r -a HOST_LIST <<<"$HOSTS"
SEEN=","
for h in "${HOST_LIST[@]}"; do
    case "$h" in
        *'!'*) die "--hosts '$h': the script adds the ! pin itself" ;;
        *[!A-Za-z0-9._-]*) die "--hosts '$h' is not a host name" ;;
    esac
    case "$SEEN" in *",$h,"*) die "--hosts names $h twice: one part per host" ;; esac
    SEEN="$SEEN$h,"
done

# --class: one class for every part, or host=class entries (a host not named runs lab-m)
class_for() {
    local item plain=""
    local -a items
    IFS=',' read -r -a items <<<"$CLASS_SPEC"
    for item in "${items[@]}"; do
        case "$item" in
            "$1"=*) echo "${item#*=}"; return ;;
            *=*) ;;
            *) plain="$item" ;;
        esac
    done
    echo "${plain:-lab-m}"
}
case "$CLASS_SPEC" in ""|,*|*,|*,,*|*=|*=,*) die "--class '$CLASS_SPEC' has an empty class" ;; esac

seed_dest_for() { # a host's ssh destination from --seed-dest (empty: none known)
    local item
    local -a items
    IFS=',' read -r -a items <<<"$SEED_DEST_SPEC"
    for item in "${items[@]}"; do
        case "$item" in "$1"=*) echo "${item#*=}"; return ;; esac
    done
}
SEED_STORE="$REPO_ROOT/scripts/upgrade_rehearsal_seed_store.py"
fetch_cmd() { # part index -> FETCH (an array; empty when the host's ssh destination is not known)
    local dest
    dest="$(seed_dest_for "${HOST_LIST[$1]}")"
    FETCH=()
    [ -n "$dest" ] || return 0
    FETCH=("$E2E_PYTHON" "$SEED_STORE" fetch --from-version "${PLAN[$1]}" --from "$SEED_STORE_HOST" --to "$dest")
}

MERGE="$REPO_ROOT/scripts/upgrade_rehearsal_merge.py"
PLAN_OUT="$("$E2E_PYTHON" "$MERGE" plan --parts "${#HOST_LIST[@]}" "${PLAN_ARGS[@]+"${PLAN_ARGS[@]}"}")" || {
    die "the start plan could not be made (see the message above)"
}
PLAN=()
while IFS= read -r line; do
    [ -n "$line" ] && PLAN+=("$line")
done <<<"$PLAN_OUT"
[ "${#PLAN[@]}" -gt 0 ] || die "the start plan is empty"
ALL_STARTS="$(IFS=','; echo "${PLAN[*]}")"

STAMP="$(git -C "$REPO_ROOT" rev-parse --short=12 HEAD 2>/dev/null || echo nogit)-$(date +%Y%m%d-%H%M%S)"
RUN_ID="$STAMP-$$"
OUT="${OUT:-output/upgrade-rehearsal-parallel/$STAMP}"
case "$OUT" in /*|*..*) die "--out must be a path inside the worktree" ;; esac

cd "$REPO_ROOT" || exit 1
[ ! -e "$OUT" ] || die "--out $OUT already exists: a stale part file must not reach the merge; name a new directory"

PARTS_N="${#PLAN[@]}"
FILES=()
for i in "${!PLAN[@]}"; do
    FILES+=("$OUT/part-$((i + 1)).json")
done
part_cmd() { # part index -> CMD (an array)
    local i=$1
    CMD=(lab-remote --host "${HOST_LIST[$i]}!" -c "$(class_for "${HOST_LIST[$i]}")")
    [ -n "$WAIT" ] && CMD+=(--wait "$WAIT")
    CMD+=(--fetch "${FILES[$i]}" -- tests/e2e/upgrade-rehearsal.sh --from-version "${PLAN[$i]}" --json-out "${FILES[$i]}" --run-id "$RUN_ID")
    CMD+=("${EXTRA[@]+"${EXTRA[@]}"}")
}
MERGE_CMD=("$E2E_PYTHON" "$MERGE" merge --run-id "$RUN_ID" --expect-starts "$ALL_STARTS" --worktree "$REPO_ROOT" --json-out "$OUT/merged.json" "${FILES[@]}")

if [ "$DRY" = 1 ]; then
    for i in "${!PLAN[@]}"; do
        if [ "$SEED_FETCH" = 1 ]; then
            fetch_cmd "$i"
            [ "${#FETCH[@]}" -eq 0 ] || echo "DRY RUN: ${FETCH[*]}"
        fi
        part_cmd "$i"
        echo "DRY RUN: ${CMD[*]}"
    done
    echo "DRY RUN: ${MERGE_CMD[*]}"
    exit 0
fi

mkdir -p "$(dirname "$OUT")"
mkdir "$OUT"
{
    for i in "${!PLAN[@]}"; do
        if [ "$SEED_FETCH" = 1 ]; then
            fetch_cmd "$i"
            [ "${#FETCH[@]}" -eq 0 ] || echo "seed fetch $((i + 1)): ${FETCH[*]} > ${FILES[$i]%.json}.fetch 2>&1"
        fi
        part_cmd "$i"
        echo "part $((i + 1)): ${CMD[*]} > ${FILES[$i]%.json}.out 2>&1; echo \$? > ${FILES[$i]%.json}.rc"
    done
    echo "merge: ${MERGE_CMD[*]}"
} >"$OUT/commands.txt"

PIDS=()
# shellcheck disable=SC2329  # called through the trap below
stop_parts() {
    local pid
    for pid in "${PIDS[@]+"${PIDS[@]}"}"; do
        kill -TERM "$pid" 2>/dev/null || true
    done
}
# shellcheck disable=SC2329  # the trap handler
interrupted() {
    stop_parts
    echo "UPGRADE REHEARSAL GATE: NOT RUN: interrupted"
    exit 2
}
trap interrupted INT TERM HUP

echo "upgrade rehearsal (parallel): run $RUN_ID, $PARTS_N parts, output in $OUT"
if [ "$SEED_FETCH" = 1 ]; then
    # Each host's seeds, relayed from the shared store before any part starts. A fetch never fails the gate: the
    # restore checks what arrived, and a start with no entry seeds in full (the prepare row of its table says which).
    FETCH_PIDS=()
    for i in "${!PLAN[@]}"; do
        n=$((i + 1))
        fetch_cmd "$i"
        if [ "${#FETCH[@]}" -eq 0 ]; then
            echo "part $n (${HOST_LIST[$i]}): no ssh destination for the seed fetch (--seed-dest ${HOST_LIST[$i]}=user@host); it seeds in full unless its cache holds the entry"
            continue
        fi
        # a direct child, so $! is the fetch itself and the INT trap can TERM it (the fetch then stops its own ssh children)
        "${FETCH[@]}" >"$OUT/part-$n.fetch" 2>&1 &
        PIDS+=("$!")
        FETCH_PIDS[i]=$!
    done
    for i in "${!PLAN[@]}"; do
        [ -n "${FETCH_PIDS[$i]:-}" ] || continue
        frc=0
        wait "${FETCH_PIDS[$i]}" || frc=$?
        [ "$frc" = 0 ] || echo "SEED FETCH: failed (the fetch command exited $frc)" >>"$OUT/part-$((i + 1)).fetch"
    done
    PIDS=()
    NEEDS=()
    for i in "${!PLAN[@]}"; do
        n=$((i + 1))
        [ -f "$OUT/part-$n.fetch" ] || continue
        grep -v '^NEEDS BAKE:' "$OUT/part-$n.fetch" | sed "s/^/part $n (${HOST_LIST[$i]}) /" || true
        while IFS= read -r line; do
            NEEDS+=("part $n (${HOST_LIST[$i]}): $line")
        done < <(grep '^NEEDS BAKE:' "$OUT/part-$n.fetch" || true)
    done
    if [ "${#NEEDS[@]}" -gt 0 ]; then
        echo "SEEDS NEED A BAKE: the shared store has no entry for this tree for these starts, so each seeds in full (13 to 45 minutes, and a part that seeds all its starts can pass lab-run's 7200 s grant):"
        printf '    %s\n' "${NEEDS[@]}"
        BAKE_STARTS="$(printf '%s\n' "${NEEDS[@]}" | sed -n 's/.*NEEDS BAKE: \([^ ]*\) .*/\1/p' | sort -u | paste -sd, -)"
        echo "    rebake it, on a host of each platform named above (tests/e2e/upgrade-rehearsal.sh, 'Shared seed store'): scripts/upgrade_rehearsal_seed_store.py bake --from-version $BAKE_STARTS"
    fi
    MISSING=()
    for i in "${!PLAN[@]}"; do
        n=$((i + 1))
        [ -f "$OUT/part-$n.fetch" ] || continue
        while IFS= read -r line; do
            MISSING+=("part $n (${HOST_LIST[$i]}): $line")
        done < <(grep -E '^INSTALL FETCH: (none|needs-bake|blamed|failed) ' "$OUT/part-$n.fetch" || true)
    done
    if [ "${#MISSING[@]}" -gt 0 ]; then
        echo "INSTALL CACHES MISSING: these starts install their previous client from PyPI (no gate input; a slow download can pass install-prev's 900 s ceiling):"
        printf '    %s\n' "${MISSING[@]}"
        INSTALL_STARTS="$(printf '%s\n' "${MISSING[@]}" | sed -nE 's/.*INSTALL FETCH: [a-z-]+ ([0-9]+\.[0-9]+\.[0-9]+).*/\1/p' | sort -u | paste -sd, -)"
        echo "    bake them with no seed, on a host of the platform of each part named above (linux-x86_64: chas, which holds the store; darwin-arm64: hellmini): scripts/upgrade_rehearsal_seed_store.py bake --install-only --from-version $INSTALL_STARTS --platform <linux-x86_64|darwin-arm64>"
        echo "    a bake on hellmini ends 'SAVED, NOT PUBLISHED' and is relayed from this laptop: scripts/upgrade_rehearsal_seed_store.py publish --kind install --from-version <start> --from hhildebrand@hellmini --to nxtest@chas"
    fi
fi
for i in "${!PLAN[@]}"; do
    n=$((i + 1))
    echo "part $n on ${HOST_LIST[$i]} ($(class_for "${HOST_LIST[$i]}")): ${PLAN[$i]}"
    part_cmd "$i"
    "${CMD[@]}" >"$OUT/part-$n.out" 2>&1 &
    PIDS+=("$!")
done

for i in "${!PIDS[@]}"; do
    n=$((i + 1))
    rc=0
    wait "${PIDS[$i]}" || rc=$?
    echo "$rc" >"$OUT/part-$n.rc"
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
