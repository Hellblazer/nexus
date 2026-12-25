#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# nexus-6e-parallel: the parallel form of Step 6e (the upgrade rehearsal), a release gate under Sam's
# ruling of 2026-12-14: the starts run as separate parts, each its own lab-remote run and grant, and the parts'
# verdicts are combined by a merge step.
#
# What it does, from the release worktree (laptop side, nothing heavy runs here):
#   1. `scripts/upgrade_rehearsal_merge.py plan --per-start --hosts N --slots ...` makes one part per start the serial
#      run would run for this candidate and gives each a host. Slots are placement only: --slots says how many parts
#      the plan puts on a host before it uses the next one in --hosts, and every part is dispatched at once (the host's
#      lab-run admits each when room frees). Hosts are tried in --hosts order, the longest start first (weights are
#      measured seconds, plain 8.2.0 the longest), each start to the first host with a free slot: three starts on the three
#      defaults (chas 1, qwent 1, hellmini 1) are chas 8.2.0, qwent 8.2.0+engine-first and hellmini the newest-below start,
#      so the Linux and macOS hosts each get one (7.76.0 and the last 7.x are not default starts since 2026-12-17,
#      nexus-uy54u). When the starts outnumber
#      the slots the rest are placed in a second round by the same rule and the script says so in one line;
#   2. each part runs from its own stable detached worktree, <main checkout>/../nexus-wt/.6e-parts/part-N (the root is
#      NEXUS_6E_PARTS_ROOT when set), made on first use and reset to this worktree's HEAD and cleaned on every run:
#      lab-remote keeps one copy of a worktree per host, keyed by its path, and takes one run at a time per copy (exit
#      98 on a second), so parts that share a host need a worktree each, and a stable path keeps each host copy and its
#      .venv warm from one release to the next. The release worktree must have no uncommitted change to a tracked file
#      (the parts run from HEAD), and a lock in the parts root stops a second driver from sharing the part worktrees
#      (NOT RUN, naming the holder). A lock of a dead pid is taken over by one driver at a time, under a guard
#      (`<parts root>/.lock.takeover`, a symlink to the taker's pid, made atomically like the lock): the taker re-reads the
#      lock, and only when it still names the same dead pid removes it and takes it; a live lock is never moved. A driver
#      that finds the guard held is NOT RUN (run again); a guard whose pid is dead (its driver was killed mid-takeover) is
#      NOT RUN too, telling the operator to remove it once no driver runs: it is never removed by a driver, because that
#      would let two takeovers overlap. A release worktree that is itself one of the part
#      worktrees (its real path is under the parts root's part-N) is NOT RUN before anything is reset: the run would clean
#      the tree it runs from. The driver prints RELEASE_SHA and each part's HEAD and ends NOT RUN before any lab-remote
#      run if one differs;
#   3. one background `cd <part worktree> && lab-remote --host <h> -c <class> --fetch <verdict> --fetch <evidence> --
#      tests/e2e/upgrade-rehearsal.sh --from-version <start> --json-out <verdict> --run-id <id> --evidence-dir <evidence>`
#      per part, all at once, the longest start first; each part's output goes to part-N.out and, when it ends, its
#      lab-remote exit code to part-N.rc (part numbers stay the serial order of the starts). The host is named without the
#      `!` pin: lab-remote moves a plain `--host` run only to a host of the same OS family (chas and qwent, never to or
#      from hellmini), and only when the named host does not already hold this worktree's copy, so dropping the pin helps
#      only a part whose copy is cold. A moved part keeps the class of the host it was planned on;
#   3b. before that dispatch, the shared seed store's baked entries are fetched (`scripts/upgrade_rehearsal_seed_store.py
#      fetch`, relayed through this laptop: hellmini cannot ssh to chas; a fetch skips an entry the host already holds, unless the
#      store's was rebaked under the same name: a newer seed, or a different install cache, replaces it)
#      to each start's planned host and, for a start planned on a Linux host, to every other Linux host in --hosts (a part
#      can move between those). hellmini, the macOS host, gets only the starts planned there. A fetch that cannot finish
#      says why in fetch-<host>.log and in this output, and that start seeds in full; a store entry that cannot serve this
#      tree (another SEED_FORMAT, Python or prepare command), or no entry at all for the host's platform, for a start
#      planned on that host, is listed in one "SEEDS NEED A BAKE" block before dispatch, with the command that rebakes it
#      (a part moved to a host that was not fetched seeds in full: 13 to 45 minutes);
#      the same fetch puts each start's baked install cache (the uv wheel cache of its install-prev, so that step does not
#      wait on a PyPI download of torch) in the host's install root; a start planned on that host that the store has none
#      for, or holds one this host refuses (a uv of another minor version, or a store copy whose unpacked tree failed its
#      own digest here), is listed in one "INSTALL CACHES MISSING" block with the command that bakes it, and installs from
#      PyPI as it always did (no gate input); a refusal line whose version is not X.Y.Z cannot be matched to a start and is
#      listed in that block as the fetch reported it;
#   4. when a part ends, its verdict file and its evidence (each start's step logs with the chunk log of `nx upgrade`,
#      the engine logs, pg.log, verdict.json and prepare.json; a file over 20 MiB keeps its last 20 MiB) are copied from the
#      part worktree to $OUT/part-N.json and $OUT/part-N/evidence, on a pass as well as on a failure; a copy that fails
#      is said, and the merge then reports the missing file;
#   5. when every part has ended, `upgrade_rehearsal_merge.py merge` over the copied verdicts, the exit
#      codes and the last gate lines prints each start's step table and the usual "UPGRADE REHEARSAL GATE:
#      <word> ..." last line, and this script exits with its code (0 PASSED, 1 FAILED, 2 NOT RUN or NOT THE
#      RELEASE GATE). The tree the parts ran (HEAD and uncommitted changes) must still be this worktree's:
#      a code change after the run voids it (NOT RUN). A part counts as clean only with exit 2 and a last line of NOT THE RELEASE GATE; exit 1
#      or a FAILED line (a surviving postmaster, a failed wheel build) fails the gate whatever its verdict
#      file says. Exit 98, 137, 255 (an ssh drop or a failed fetch) or no verdict is NOT RUN.
#
# What it leaves behind: the part worktrees persist under the parts root (remove one with `git worktree remove --force
# <dir>`), one lock covers every release worktree that uses that root, and each host keeps a copy and a .venv for every
# part worktree it ran (lab-remote sweeps a copy unused for 7 days).
#
# Usage: tests/e2e/upgrade-rehearsal-parallel.sh [options] [-- driver flags for every part]
#   --hosts chas,qwent,hellmini   the hosts the parts are spread over, in order of preference (default
#                          chas,qwent,hellmini); names only, no `!`, no repeats, each one in the HOST_OS table of this
#                          script (host -> linux or darwin: lab-remote moves a part only within an OS family); a host
#                          not in it is NOT RUN
#   --slots chas=1,qwent=1,hellmini=1   how many parts the plan puts on each host before the next (these are the defaults;
#                          an entry overrides the default of that host); each a positive
#                          number and each host named must be in --hosts. Placement only: every part is dispatched at once
#                          (qwent stays at one: AGENTS.md rule 12 limits a hand grant there while develop CI has shards queued)
#   --class lab-m          lab-remote class of every part, or per host: --class chas=lab-m,qwent=lab-4c8g
#                          (default lab-m; qwent runs lab-4c8g or smaller while develop CI has shards queued,
#                          AGENTS.md rule 12; that class has no reading for this gate yet. hellmini, a macOS host, takes a
#                          plain or default lab-s as lab-mac-s and any other linux class as lab-mac-m, in one line when that
#                          is a smaller grant; a hellmini=<class> entry is passed as given).
#                          lab-remote never moves a lab-m or larger part onto qwent (labrun #290); a part planned on qwent
#                          with lab-m or larger is sent to chas (the only other Linux host), or refused with exit 75 and a
#                          `--host qwent!` hint when chas's status cannot be read; `--class qwent=lab-4c8g` keeps it on qwent
#   --wait MIN             lab-remote --wait: wait for a host's copy to be free (exit 98 otherwise)
#   --out DIR              verdicts, outputs, evidence and the merged verdict (default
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
#   --dry-run              print the seed fetch, lab-remote and merge commands and run nothing (no worktree, no lock)
# A driver flag after `--` (--engine-jar, a ceiling, ...) is a non-default option: the merge ends NOT THE RELEASE GATE.
# --evidence-dir is the rehearsal wrapper's own option and not a non-default one. Do not use lab-remote's --no-git: a part
# records the tree sha it ran from, and a copy without git has none.
# An interrupt (INT, TERM, HUP) TERMs the parts and the seed fetches and waits up to 40 s for them to end (the tests set
# NEXUS_6E_INTERRUPT_WAIT to wait less; it is not an operator setting); a part still running after that is killed (SIGKILL,
# said: its host run still ends, as on a TERM, within about 10 s after), and then the lock is released. A seed fetch is
# never killed: SIGKILL would skip the handler that ends its ssh children. Wait about 10 s before rerunning a part.
# $OUT/commands.txt holds each part's command, its collect line and the merge command: a dead part is rerun by its line
# there (output to part-N.out, its exit code to part-N.rc), then its collect line, then the merge line again.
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
HOSTS="chas,qwent,hellmini"
CLASS_SPEC="lab-m"
SLOTS_SPEC="chas=1,qwent=1,hellmini=1"
# The OS family of each host the pool knows: lab-remote moves a part only within a family, so the seed fetch and the
# install-cache lines decide who can receive a part from this table. A host not in it is refused in --hosts.
HOST_OS="chas=linux,qwent=linux,hellmini=darwin"
os_family() { # host -> its OS family (empty: the host is not in HOST_OS)
    local item
    local -a items
    IFS=',' read -r -a items <<<"$HOST_OS"
    for item in "${items[@]}"; do
        case "$item" in "$1"=*) echo "${item#*=}"; return ;; esac
    done
}
SLOTS_USER=""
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
        --slots) value $# "$1"; SLOTS_USER="$2"; shift 2 ;;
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

# Gate-only draft engine (emergency patch release): `-- --engine-from-draft TAG` (or NX_ENGINE_FROM_DRAFT=TAG here, which is then
# passed on as that flag: a lab host does not see this shell's environment). Each part runs in its own clean worktree, so the fetched
# assets (scripts/fetch_draft_engine.py, .engine-draft/TAG here) are copied into every one of them; no token goes to a host.
DRAFT_TAG="${NX_ENGINE_FROM_DRAFT:-}"
for ((k = 0; k < ${#EXTRA[@]}; k++)); do
    case "${EXTRA[$k]}" in
        --engine-from-draft) DRAFT_TAG="${EXTRA[$((k + 1))]:-}" ;;
        --engine-from-draft=*) DRAFT_TAG="${EXTRA[$k]#--engine-from-draft=}" ;;
    esac
done
if [ -n "$DRAFT_TAG" ]; then
    case "${EXTRA[*]:-}" in *--engine-from-draft*) ;; *) EXTRA+=(--engine-from-draft "$DRAFT_TAG") ;; esac
    [ "$(cat "$REPO_ROOT/.engine-draft/$DRAFT_TAG/DRAFT-RELEASE" 2>/dev/null)" = "$DRAFT_TAG" ] ||
        die "--engine-from-draft $DRAFT_TAG: $REPO_ROOT/.engine-draft/$DRAFT_TAG is not a fetched copy of that draft: run scripts/fetch_draft_engine.py $DRAFT_TAG"
fi

# --hosts: at least one name, none empty, none carrying a pin, none twice
case "$HOSTS" in ""|,*|*,|*,,*) die "--hosts '$HOSTS' has an empty host name" ;; esac
IFS=',' read -r -a HOST_LIST <<<"$HOSTS"
SEEN=","
for h in "${HOST_LIST[@]}"; do
    case "$h" in
        *'!'*) die "--hosts '$h': give a host name only; the parts are not pinned (lab-remote may move one when its host is full)" ;;
        *[!A-Za-z0-9._-]*) die "--hosts '$h' is not a host name" ;;
    esac
    case "$SEEN" in *",$h,"*) die "--hosts names $h twice" ;; esac
    [ -n "$(os_family "$h")" ] || die "--hosts '$h' is not in the host table HOST_OS ($HOST_OS) at the top of this script: add it there with its OS family (linux or darwin)"
    SEEN="$SEEN$h,"
done

# --slots: the user's entries are host=N, N a positive number, the host one of --hosts; they override the defaults
if [ -n "$SLOTS_USER" ]; then
    case "$SLOTS_USER" in ,*|*,|*,,*) die "--slots '$SLOTS_USER' has an empty entry" ;; esac
    IFS=',' read -r -a SLOT_ITEMS <<<"$SLOTS_USER"
    for item in "${SLOT_ITEMS[@]}"; do
        case "$item" in
            *=*[!0-9]*|*=|=*|*=0|*=0[0-9]*) die "--slots '$item' needs host=N with N a positive number" ;;
            *=*) ;;
            *) die "--slots '$item' needs host=N with N a positive number" ;;
        esac
        case ",$HOSTS," in *",${item%%=*},"*) ;; *) die "--slots names ${item%%=*}, which is not in --hosts" ;; esac
    done
fi
slot_for() { # a host's slots: the --slots entry, else the default (every host in HOST_OS has one)
    local item spec
    local -a items
    for spec in "$SLOTS_USER" "$SLOTS_SPEC"; do
        [ -n "$spec" ] || continue
        IFS=',' read -r -a items <<<"$spec"
        for item in "${items[@]}"; do
            case "$item" in "$1"=*) echo "${item#*=}"; return ;; esac
        done
    done
    echo 1
}
SLOTS_CSV=""  # the plan's form: one number per host, in --hosts order
SLOTS_SHOWN="" # the form shown: host=N
for h in "${HOST_LIST[@]}"; do
    n="$(slot_for "$h")"
    SLOTS_CSV="$SLOTS_CSV${SLOTS_CSV:+,}$n"
    SLOTS_SHOWN="$SLOTS_SHOWN${SLOTS_SHOWN:+,}$h=$n"
done

# --class: one class for every part, or host=class entries (a host not named runs lab-m). lab-remote refuses a linux class on
# a macOS host, so there a plain or default linux class is run as its mac one (lab-s: lab-mac-s; any other: lab-mac-m, the
# largest). A class given for the host by name is passed as given.
asked_class() { # host -> the class --class gives it, before the macOS mapping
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
class_for() { # host -> the class its part runs at
    local cls
    cls="$(asked_class "$1")"
    if [ "$(os_family "$1")" = darwin ]; then
        case ",$CLASS_SPEC," in
            *",$1="*) ;;
            *) case "$cls" in
                lab-mac-*) ;;
                lab-s) cls=lab-mac-s ;;
                *) cls=lab-mac-m ;;
            esac ;;
        esac
    fi
    echo "$cls"
}
reduced_note() { # host -> one line when it runs a smaller grant than --class asked (nothing otherwise)
    local asked got
    asked="$(asked_class "$1")"
    got="$(class_for "$1")"
    case "$asked" in "$got" | lab-s | lab-4c8g) return 0 ;; esac # lab-mac-s and lab-mac-m hold those two
    echo "$1 is a macOS host: its part runs $asked as $got, a smaller grant (6c/10G)"
}
reduced_notes() { # one line for each host with a part and a smaller grant than asked
    local h
    for h in "${HOST_LIST[@]}"; do
        case " ${PART_HOST[*]} " in *" $h "*) reduced_note "$h" ;; esac
    done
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

MERGE="$REPO_ROOT/scripts/upgrade_rehearsal_merge.py"
PLAN_OUT="$("$E2E_PYTHON" "$MERGE" plan --per-start --hosts "${#HOST_LIST[@]}" --slots "$SLOTS_CSV" "${PLAN_ARGS[@]+"${PLAN_ARGS[@]}"}")" || {
    die "the start plan could not be made (see the message above)"
}
PLAN=()      # PLAN[i]: the start of part i+1
PART_HOST=() # PART_HOST[i]: its host
WEIGHT=()    # WEIGHT[i]: the seconds the plan counted for it
PLAN_NOTE="" # a "# ..." line of the plan: the starts outnumber the slots
while IFS= read -r line; do
    [ -n "$line" ] || continue
    case "$line" in "# "*) PLAN_NOTE="${line#\# }"; continue ;; esac
    read -r idx start weight <<<"$line"
    case "$idx" in ""|*[!0-9]*) die "the start plan has a bad line '$line'" ;; esac
    case "${weight:-x}" in *[!0-9]*) die "the start plan has a bad line '$line'" ;; esac
    [ "$idx" -lt "${#HOST_LIST[@]}" ] && [ -n "$start" ] || die "the start plan has a bad line '$line'"
    PART_HOST+=("${HOST_LIST[$idx]}")
    PLAN+=("$start")
    WEIGHT+=("$weight")
done <<<"$PLAN_OUT"
[ "${#PLAN[@]}" -gt 0 ] || die "the start plan is empty"
ALL_STARTS="$(IFS=','; echo "${PLAN[*]}")"
# The order the parts are dispatched in: the longest first, so the part that sets the cut's wall time is not the last to
# ask a full host for room. Part numbers stay the serial order of the starts.
DISPATCH=()
while read -r _ i; do
    DISPATCH+=("$i")
done < <(for i in "${!PLAN[@]}"; do echo "$((1000000 - WEIGHT[i])) $i"; done | sort -n -k1,1 -k2,2n)

REL_HEAD="$(git -C "$REPO_ROOT" rev-parse HEAD 2>/dev/null)" || die "$REPO_ROOT is not a git worktree: the parts run from checkouts of its HEAD"
GIT_COMMON="$(git -C "$REPO_ROOT" rev-parse --path-format=absolute --git-common-dir 2>/dev/null)" || die "cannot find the git directory of $REPO_ROOT"
MAIN_CHECKOUT="$(dirname "$GIT_COMMON")"
PARTS_ROOT="${NEXUS_6E_PARTS_ROOT:-$(dirname "$MAIN_CHECKOUT")/nexus-wt/.6e-parts}"
case "$PARTS_ROOT" in /*) ;; *) die "NEXUS_6E_PARTS_ROOT '$PARTS_ROOT' is not an absolute path" ;; esac
part_dir() { echo "$PARTS_ROOT/part-$(($1 + 1))"; }
# The release worktree must not be one of the part worktrees: each run resets and cleans every part (`git clean -fdx`) and
# would take this tree, and the release HEAD with it, apart. Compared by real path, so a link into the root is caught too.
REPO_REAL="$(cd "$REPO_ROOT" && pwd -P)" || die "cannot enter $REPO_ROOT"
ROOT_REAL="$(cd "$PARTS_ROOT" 2>/dev/null && pwd -P || echo "$PARTS_ROOT")"
case "$REPO_REAL" in
    "$ROOT_REAL"/part-*) die "the release worktree $REPO_REAL is under the parts root $ROOT_REAL (inside its part worktree ${REPO_REAL#"$ROOT_REAL"/}): each run resets every part worktree, so run the driver from another worktree of this repository, or point NEXUS_6E_PARTS_ROOT elsewhere" ;;
esac

STAMP="$(git -C "$REPO_ROOT" rev-parse --short=12 HEAD)-$(date +%Y%m%d-%H%M%S)"
RUN_ID="$STAMP-$$"
OUT="${OUT:-output/upgrade-rehearsal-parallel/$STAMP}"
case "$OUT" in /*|*..*) die "--out must be a path inside the worktree" ;; esac

cd "$REPO_ROOT" || exit 1
[ ! -e "$OUT" ] || die "--out $OUT already exists: a stale part file must not reach the merge; name a new directory"

PARTS_N="${#PLAN[@]}"
FILES=()    # FILES[i]: the verdict file the merge reads (copied from the part worktree when the part ends)
REL_JSON=() # the verdict file in the part worktree, and its evidence directory: one directory per run id
REL_EVD=()
for i in "${!PLAN[@]}"; do
    FILES+=("$OUT/part-$((i + 1)).json")
    REL_JSON+=(".6e-run/$RUN_ID/part.json")
    REL_EVD+=(".6e-run/$RUN_ID/evidence")
done
part_cmd() { # part index -> CMD (an array), to be run from the part's worktree
    local i=$1
    CMD=(lab-remote --host "${PART_HOST[$i]}" -c "$(class_for "${PART_HOST[$i]}")")
    [ -n "$WAIT" ] && CMD+=(--wait "$WAIT")
    CMD+=(--fetch "${REL_JSON[$i]}" --fetch "${REL_EVD[$i]}" -- tests/e2e/upgrade-rehearsal.sh --from-version "${PLAN[$i]}"
        --json-out "${REL_JSON[$i]}" --run-id "$RUN_ID" --evidence-dir "${REL_EVD[$i]}")
    CMD+=("${EXTRA[@]+"${EXTRA[@]}"}")
}
is_darwin() { [ "$(os_family "$1")" = darwin ]; }
# The starts a host's cache is filled with: each start planned there and, on a Linux host, each start planned on any other
# Linux host in --hosts. lab-remote moves a plain --host run only to a host of the same OS family (chas and qwent, never to
# or from hellmini), and only when the named host does not already hold this worktree's copy.
host_bases() { # host -> the bases of those starts, a comma list (empty: none)
    local h=$1 i out=""
    for i in "${!PLAN[@]}"; do
        if [ "${PART_HOST[$i]}" = "$h" ] || { ! is_darwin "$h" && ! is_darwin "${PART_HOST[$i]}"; }; then
            out="$out${PLAN[$i]%%+*}"$'\n'
        fi
    done
    printf '%s' "$out" | awk 'NF && !seen[$0]++' | paste -sd, -
}
planned_pair() { # host base -> 0 when a start with this base is planned on this host
    local i
    for i in "${!PLAN[@]}"; do
        [ "${PART_HOST[$i]}" = "$1" ] && [ "${PLAN[$i]%%+*}" = "$2" ] && return 0
    done
    return 1
}
fetch_cmd() { # host -> FETCH (an array; empty when the host's ssh destination is not known or no start goes there)
    local dest bases
    dest="$(seed_dest_for "$1")"
    bases="$(host_bases "$1")"
    FETCH=()
    [ -n "$dest" ] && [ -n "$bases" ] || return 0
    FETCH=("$E2E_PYTHON" "$SEED_STORE" fetch --from-version "$bases" --from "$SEED_STORE_HOST" --to "$dest")
}
collect_cmd() { # part index -> the shell line that copies the part's verdict and evidence out of its worktree
    local i=$1 n=$(($1 + 1)) dir
    dir="$(part_dir "$i")"
    echo "cp $dir/${REL_JSON[$i]} ${FILES[$i]}; mkdir -p $OUT/part-$n/evidence && cp -R $dir/${REL_EVD[$i]}/. $OUT/part-$n/evidence"
}
MERGE_CMD=("$E2E_PYTHON" "$MERGE" merge --run-id "$RUN_ID" --expect-starts "$ALL_STARTS" --worktree "$REPO_ROOT" --json-out "$OUT/merged.json" "${FILES[@]}")

if [ "$DRY" = 1 ]; then
    echo "DRY RUN: RELEASE_SHA $REL_HEAD, part worktrees under $PARTS_ROOT"
    echo "DRY RUN: slots $SLOTS_SHOWN"
    [ -z "$PLAN_NOTE" ] || echo "DRY RUN: $PLAN_NOTE"
    reduced_notes
    if [ "$SEED_FETCH" = 1 ]; then
        for h in "${HOST_LIST[@]}"; do
            fetch_cmd "$h"
            [ "${#FETCH[@]}" -eq 0 ] || echo "DRY RUN: ${FETCH[*]}"
        done
    fi
    for i in "${!PLAN[@]}"; do
        part_cmd "$i"
        echo "DRY RUN: part $((i + 1)) in $(part_dir "$i")"
        echo "DRY RUN: ${CMD[*]}"
    done
    echo "DRY RUN: dispatch order, longest first: part $(IFS=' '; for i in "${DISPATCH[@]}"; do printf '%s ' "$((i + 1))"; done | sed 's/ $//; s/ / then part /g')"
    echo "DRY RUN: ${MERGE_CMD[*]}"
    exit 0
fi

# The parts run from HEAD: a tracked change not committed would be in this worktree and in no part.
DIRTY="$(git -C "$REPO_ROOT" status --porcelain --untracked-files=no)" || die "git status failed in $REPO_ROOT"
if [ -n "$DIRTY" ]; then
    die "the release worktree has uncommitted changes to tracked files (each part runs from a clean checkout of HEAD $REL_HEAD): commit or discard them: $(echo "$DIRTY" | sed -n '1,3p' | paste -sd';' -)"
fi

INTERRUPT_WAIT="${NEXUS_6E_INTERRUPT_WAIT:-40}" # seconds an interrupted run waits for the parts to end before it kills them
case "$INTERRUPT_WAIT" in ""|*[!0-9]*) die "NEXUS_6E_INTERRUPT_WAIT '$INTERRUPT_WAIT' is not a number of seconds" ;; esac
PIDS=() # every background child that is running (seed fetches, then parts); the INT/TERM trap ends them
PART_PID=()
# shellcheck disable=SC2329  # called through the traps below
stop_parts() {
    local pid
    for pid in "${PIDS[@]+"${PIDS[@]}"}"; do
        kill -TERM "$pid" 2>/dev/null || true
    done
}
# A child that has been waited for is out of PIDS, so a later TERM cannot reach a process that took its pid.
reap() { # reap <pid>
    local pid; local -a keep=()
    for pid in "${PIDS[@]+"${PIDS[@]}"}"; do
        [ "$pid" = "$1" ] || keep+=("$pid")
    done
    PIDS=("${keep[@]+"${keep[@]}"}")
}
# shellcheck disable=SC2329  # called through the trap below
wait_children_gone() { # wait_children_gone <seconds>: lab-remote takes up to about 30 s to end the run on the host
    local t=0 pid alive
    while [ "$t" -lt "$1" ]; do
        alive=0
        for pid in "${PIDS[@]+"${PIDS[@]}"}"; do
            kill -0 "$pid" 2>/dev/null && alive=1
        done
        [ "$alive" = 0 ] && return 0
        sleep 1
        t=$((t + 1))
    done
    echo "still running after $1 s: ${PIDS[*]}"
    return 1
}
# shellcheck disable=SC2329  # called from interrupted
kill_survivors() { # a part that ignored the TERM and outlasted the wait: the lock must not be released over a live part
    local pid live
    # Parts only (a seed fetch's TERM handler is what ends its ssh; SIGKILL would orphan them), and only pids still among
    # this shell's jobs: a part already reaped may have had its pid reissued to a stranger.
    live=" $(jobs -p | tr '\n' ' ') "
    for pid in "${PART_PID[@]+"${PART_PID[@]}"}"; do
        [ -n "$pid" ] || continue
        case "$live" in *" $pid "*) ;; *) continue ;; esac
        if kill -0 "$pid" 2>/dev/null; then
            echo "killing $pid (SIGKILL): it was still running after the TERM"
            kill -KILL "$pid" 2>/dev/null || true
            wait "$pid" 2>/dev/null || true # reaped here, so bash's "Killed: 9" job notice is not printed after the verdict
        fi
    done
}
# shellcheck disable=SC2329  # the trap handler
interrupted() {
    stop_parts
    wait_children_gone "$INTERRUPT_WAIT" || kill_survivors # the lock is released only when they are gone
    echo "UPGRADE REHEARSAL GATE: NOT RUN: interrupted"
    exit 2
}

# One driver at a time over the part worktrees. The lock is a symlink whose target is the holder's pid, so taking
# it is one atomic step with its content.
#
# A lock of a dead pid is taken over under a second lock of the same kind, $LOCK.takeover (a symlink to the taker's pid;
# not a mkdir plus a pid file, which would leave a window with no pid; no flock, macOS has none). Holding it, the taker
# re-reads the lock and only when it still names the dead pid it saw removes it and links its own. A live lock is never
# renamed or moved, so a driver that saw the same dead pid earlier and arrives late finds the new holder's pid and leaves
# the lock alone. The guard is dropped on every path, the EXIT trap included. A guard whose pid is dead is not removed by
# a driver (another taker could hold it by then): the operator removes it when no driver runs.
LOCK="$PARTS_ROOT/.lock"
TAKEOVER="$LOCK.takeover"
LOCK_HELD=0
GUARD_HELD=0
drop_guard() {
    if [ "$GUARD_HELD" = 1 ] && [ "$(readlink "$TAKEOVER" 2>/dev/null || true)" = "$$" ]; then
        rm -f "$TAKEOVER"
    fi
    GUARD_HELD=0
}
# shellcheck disable=SC2329  # the EXIT trap
release_lock() {
    drop_guard
    if [ "$LOCK_HELD" = 1 ] && [ "$(readlink "$LOCK" 2>/dev/null || true)" = "$$" ]; then
        rm -f "$LOCK"
    fi
    LOCK_HELD=0
}
trap release_lock EXIT
trap interrupted INT TERM HUP
mkdir -p "$PARTS_ROOT" || die "cannot make the parts root $PARTS_ROOT"
if ! ln -s "$$" "$LOCK" 2>/dev/null; then
    holder="$(readlink "$LOCK" 2>/dev/null || true)"
    case "$holder" in ""|*[!0-9]*) die "$LOCK is held by '$holder', which is not a pid: another driver may be using the part worktrees; remove it only when none is" ;; esac
    if kill -0 "$holder" 2>/dev/null; then
        die "another upgrade-rehearsal-parallel.sh (pid $holder) holds $LOCK: its part worktrees are in use; wait for it"
    fi
    GUARD_HELD=1 # before the ln, so a trap between the ln and here still drops it (drop_guard checks it names $$)
    if ! ln -s "$$" "$TAKEOVER" 2>/dev/null; then
        GUARD_HELD=0
        taker="$(readlink "$TAKEOVER" 2>/dev/null || true)"
        case "$taker" in
            "") die "another driver is taking over the stale $LOCK (pid $holder is dead); run again" ;;
            *[!0-9]*) die "$TAKEOVER is held by '$taker', which is not a pid: remove it once no upgrade-rehearsal-parallel.sh runs, then run again" ;;
        esac
        if kill -0 "$taker" 2>/dev/null; then
            die "another driver (pid $taker) is taking over the stale $LOCK (pid $holder is dead); run again"
        fi
        die "$TAKEOVER names pid $taker, which is dead: a driver was killed while taking over the stale $LOCK; remove $TAKEOVER once no upgrade-rehearsal-parallel.sh runs, then run again"
    fi
    [ "$(readlink "$LOCK" 2>/dev/null || true)" = "$holder" ] || die "$LOCK no longer names the dead pid $holder (it changed hands, or was released): left as it is; run again"
    ! kill -0 "$holder" 2>/dev/null || die "pid $holder, named by $LOCK, is alive again (a reused pid): left as it is; run again"
    rm -f "$LOCK"
    ln -s "$$" "$LOCK" 2>/dev/null || die "could not take $LOCK (another driver took it first)"
    LOCK_HELD=1
    drop_guard
fi
LOCK_HELD=1

# Each part's worktree: made on first use, then put back at this worktree's HEAD with nothing else in it (the
# verdict and evidence of an earlier run, and ignored files, go). The part's path must be the real top of a worktree
# of this repository at the place the parts root says, so no part path can aim a reset at another checkout.
PARTS_REAL="$(cd "$PARTS_ROOT" && pwd -P)" || die "cannot enter the parts root $PARTS_ROOT"
prep_part() { # part index
    local i=$1 n=$(($1 + 1)) dir real top state
    dir="$(part_dir "$i")"
    if [ -e "$dir" ] || [ -L "$dir" ]; then
        [ -e "$dir/.git" ] || die "$dir exists and is not a git worktree: remove it or point NEXUS_6E_PARTS_ROOT elsewhere"
        real="$(cd "$dir" && pwd -P)" || die "cannot enter $dir"
        [ "$real" = "$PARTS_REAL/part-$n" ] || die "$dir resolves to $real, not $PARTS_REAL/part-$n (a link?): it is not reset"
        top="$(git -C "$dir" rev-parse --show-toplevel 2>/dev/null || true)"
        [ -n "$top" ] && [ "$(cd "$top" && pwd -P)" = "$real" ] || die "$dir is not the top of a git worktree (git says '${top:-nothing}'): it is not reset"
        [ "$(git -C "$dir" rev-parse --path-format=absolute --git-common-dir 2>/dev/null || true)" = "$GIT_COMMON" ] ||
            die "$dir is a worktree of another repository than $REPO_ROOT: remove it or point NEXUS_6E_PARTS_ROOT elsewhere"
        if ! { git -C "$dir" checkout -q --detach -f "$REL_HEAD" && git -C "$dir" reset -q --hard "$REL_HEAD" &&
            git -C "$dir" clean -fdxq; } >/dev/null; then
            die "could not put $dir back at $REL_HEAD (git's message is above)"
        fi
        state=reused
    else
        # no `git worktree prune`: it would unregister every other worktree of this repository whose directory is away
        git -C "$REPO_ROOT" worktree add -q -f --detach "$dir" "$REL_HEAD" >/dev/null || die "could not make the part worktree $dir at $REL_HEAD (git's message is above)"
        state=created
    fi
    echo "part $n: worktree $dir ($state)"
    if [ -n "$DRAFT_TAG" ]; then
        mkdir -p "$dir/.engine-draft" && cp -R "$REPO_ROOT/.engine-draft/$DRAFT_TAG" "$dir/.engine-draft/" ||
            die "could not copy the draft engine assets into $dir"
        echo "part $n: ENGINE FROM DRAFT RELEASE $DRAFT_TAG (gate-only)"
    fi
}
for i in "${!PLAN[@]}"; do
    prep_part "$i"
done
echo "RELEASE_SHA $REL_HEAD"
for i in "${!PLAN[@]}"; do
    part_head="$(git -C "$(part_dir "$i")" rev-parse HEAD 2>/dev/null || true)"
    echo "part $((i + 1)) HEAD $part_head"
    [ "$part_head" = "$REL_HEAD" ] || die "part $((i + 1))'s worktree $(part_dir "$i") is at '${part_head:-nothing}', not RELEASE_SHA $REL_HEAD: no part was started"
done

mkdir -p "$(dirname "$OUT")"
mkdir "$OUT"
{
    for h in "${HOST_LIST[@]}"; do
        if [ "$SEED_FETCH" = 1 ]; then
            fetch_cmd "$h"
            [ "${#FETCH[@]}" -eq 0 ] || echo "seed fetch $h: ${FETCH[*]} > $OUT/fetch-$h.log 2>&1"
        fi
    done
    for i in "${!PLAN[@]}"; do
        part_cmd "$i"
        echo "part $((i + 1)): (cd $(part_dir "$i") && ${CMD[*]}) > ${FILES[$i]%.json}.out 2>&1; echo \$? > ${FILES[$i]%.json}.rc"
        echo "collect $((i + 1)): $(collect_cmd "$i")"
    done
    echo "merge: ${MERGE_CMD[*]}"
} >"$OUT/commands.txt"

echo "upgrade rehearsal (parallel): run $RUN_ID, $PARTS_N parts, output in $OUT, slots $SLOTS_SHOWN"
[ -z "$PLAN_NOTE" ] || echo "$PLAN_NOTE"
reduced_notes
if [ "$SEED_FETCH" = 1 ]; then
    # The seeds, relayed from the shared store before any part starts, to each start's planned host and to the Linux hosts
    # it could move to (host_bases). A fetch never fails the gate: the restore checks what arrived, and a start with no
    # entry seeds in full (the prepare row of its table says which).
    FETCH_PIDS=()
    for i in "${!HOST_LIST[@]}"; do
        h="${HOST_LIST[$i]}"
        fetch_cmd "$h"
        if [ "${#FETCH[@]}" -eq 0 ]; then
            [ -z "$(host_bases "$h")" ] || echo "host $h: no ssh destination for the seed fetch (--seed-dest $h=user@host); its parts seed in full unless its cache holds the entry"
            continue
        fi
        # a direct child, so $! is the fetch itself and the INT trap can TERM it (the fetch then stops its own ssh children)
        "${FETCH[@]}" >"$OUT/fetch-$h.log" 2>&1 &
        PIDS+=("$!")
        FETCH_PIDS[i]=$!
    done
    for i in "${!HOST_LIST[@]}"; do
        [ -n "${FETCH_PIDS[$i]:-}" ] || continue
        frc=0
        wait "${FETCH_PIDS[$i]}" || frc=$?
        reap "${FETCH_PIDS[$i]}"
        [ "$frc" = 0 ] || echo "SEED FETCH: failed (the fetch command exited $frc)" >>"$OUT/fetch-${HOST_LIST[$i]}.log"
    done
    NEEDS=()
    for h in "${HOST_LIST[@]}"; do
        [ -f "$OUT/fetch-$h.log" ] || continue
        while IFS= read -r line; do
            case "$line" in
                "NEEDS BAKE:"*) NEEDS+=("host $h: $line"); continue ;;
                "INSTALL FETCH: none "*|"INSTALL FETCH: needs-bake "*|"INSTALL FETCH: blamed "*|"INSTALL FETCH: failed "*)
                    continue ;; # listed, for planned starts only, in the INSTALL CACHES MISSING block below
                "SEED FETCH: none "*)
                    # no entry for the host's platform: reported for a start planned on this host (its part seeds in full),
                    # quiet for a relay to a host that may never get the part
                    base="${line#SEED FETCH: none }"; base="${base%%:*}"
                    if planned_pair "$h" "$base"; then
                        plat="$(echo "$line" | sed -n 's/.* for \([A-Za-z0-9_-]*\).*/\1/p')"
                        NEEDS+=("host $h: NEEDS BAKE: $base ${plat:-this platform} (the shared store holds no entry for it)")
                    else
                        continue
                    fi
                    ;;
            esac
            echo "host $h $line"
        done <"$OUT/fetch-$h.log"
    done
    if [ "${#NEEDS[@]}" -gt 0 ]; then
        echo "SEEDS NEED A BAKE: the shared store has no entry for this tree for these starts, so each seeds in full (13 to 45 minutes, and a part that seeds its start can pass lab-run's 7200 s grant):"
        printf '    %s\n' "${NEEDS[@]}"
        BAKE_STARTS="$(printf '%s\n' "${NEEDS[@]}" | sed -n 's/.*NEEDS BAKE: \([^ ]*\) .*/\1/p' | sort -u | paste -sd, -)"
        echo "    rebake it, on a host of each platform named above (tests/e2e/upgrade-rehearsal.sh, 'Shared seed store'): scripts/upgrade_rehearsal_seed_store.py bake --from-version $BAKE_STARTS"
    fi
    MISSING=()
    UNMATCHED=() # a refusal line whose version is not X.Y.Z: it cannot be matched to a planned start, so it is shown as reported
    for h in "${HOST_LIST[@]}"; do
        [ -f "$OUT/fetch-$h.log" ] || continue
        while IFS= read -r line; do
            # an install cache missing for a start planned on this host; quiet for a relay to a host that may never get the part
            ver="$(echo "$line" | sed -nE 's/^INSTALL FETCH: [a-z-]+ ([0-9]+\.[0-9]+\.[0-9]+).*/\1/p')"
            if [ -z "$ver" ]; then
                UNMATCHED+=("host $h: $line")
            elif planned_pair "$h" "$ver"; then
                MISSING+=("host $h: $line")
            fi
        done < <(grep -E '^INSTALL FETCH: (none|needs-bake|blamed|failed) ' "$OUT/fetch-$h.log" || true)
    done
    if [ "${#MISSING[@]}" -gt 0 ] || [ "${#UNMATCHED[@]}" -gt 0 ]; then
        echo "INSTALL CACHES MISSING: these starts install their previous client from PyPI (no gate input; a slow download can pass install-prev's 900 s ceiling):"
        [ "${#MISSING[@]}" -eq 0 ] || printf '    %s\n' "${MISSING[@]}"
        if [ "${#UNMATCHED[@]}" -gt 0 ]; then
            echo "    not matched to a start (the version is not X.Y.Z), as the fetch reported it:"
            printf '        %s\n' "${UNMATCHED[@]}"
        fi
    fi
    if [ "${#MISSING[@]}" -gt 0 ]; then
        INSTALL_STARTS="$(printf '%s\n' "${MISSING[@]}" | sed -nE 's/.*INSTALL FETCH: [a-z-]+ ([0-9]+\.[0-9]+\.[0-9]+).*/\1/p' | sort -u | paste -sd, -)"
        echo "    bake them with no seed, on a host of the platform of each host named above (linux-x86_64: chas, which holds the store; darwin-arm64: hellmini): scripts/upgrade_rehearsal_seed_store.py bake --install-only --from-version $INSTALL_STARTS --platform <linux-x86_64|darwin-arm64>"
        echo "    a bake on hellmini ends 'SAVED, NOT PUBLISHED' and is relayed from this laptop: scripts/upgrade_rehearsal_seed_store.py publish --kind install --from-version <start> --from hhildebrand@hellmini --to nxtest@chas"
    fi
fi
for i in "${DISPATCH[@]}"; do
    n=$((i + 1))
    echo "part $n on ${PART_HOST[$i]} ($(class_for "${PART_HOST[$i]}")): ${PLAN[$i]}"
    part_cmd "$i"
    # the subshell execs lab-remote, so $! is lab-remote itself and the INT trap can TERM it; the redirections are
    # made before the cd, in this directory
    ( cd "$(part_dir "$i")" || exit 1; exec "${CMD[@]}" ) >"$OUT/part-$n.out" 2>&1 &
    PART_PID[i]=$!
    PIDS+=("$!")
done

for i in "${!PLAN[@]}"; do
    n=$((i + 1))
    rc=0
    wait "${PART_PID[$i]}" || rc=$?
    reap "${PART_PID[$i]}"
    echo "$rc" >"$OUT/part-$n.rc"
    # the verdict and the evidence, from the part worktree to the output directory: the merge reads $OUT. A copy that
    # fails is said and does not stop the run: the other parts are still running, and the merge names a missing file.
    pdir="$(part_dir "$i")"
    if [ -f "$pdir/${REL_JSON[$i]}" ]; then
        cp "$pdir/${REL_JSON[$i]}" "${FILES[$i]}" || echo "part $n: could not copy its verdict file out of $pdir"
    fi
    if [ -d "$pdir/${REL_EVD[$i]}" ]; then
        if ! { mkdir -p "$OUT/part-$n/evidence" && cp -R "$pdir/${REL_EVD[$i]}/." "$OUT/part-$n/evidence"; }; then
            echo "part $n: could not copy all of its evidence out of $pdir"
        fi
    fi
    echo "part $n (${PART_HOST[$i]}, ${PLAN[$i]}) ended, lab-remote exit $rc: $(grep -E '^UPGRADE REHEARSAL GATE:' "$OUT/part-$n.out" | tail -n1 || true)"
    if [ ! -f "${FILES[$i]}" ]; then
        echo "part $n left no verdict file; the end of its output:"
        tail -n 15 "$OUT/part-$n.out" | sed 's/^/    /'
    fi
done

rc=0
"${MERGE_CMD[@]}" || rc=$?
exit "$rc"
