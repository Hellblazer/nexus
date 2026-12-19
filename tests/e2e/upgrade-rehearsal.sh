#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# nexus-f3yqd.5: UPGRADE REHEARSAL FROM THE USER'S SEAT -- a release gate.
#
# Why: two upgrades in a row did a ~20 minute silent rewrite at the first engine boot after
# `nx upgrade`, and no gate looked at what a user sees. This one takes a real install of a
# previous conexus with a sizeable local store, upgrades the package the way a user does, runs
# `nx upgrade`, `nx doctor` and `nx search`, and times each step: a step fails when it prints
# nothing for more than the silence limit (default 10 s), runs past its ceiling, or exits
# non-zero. The mechanics live in scripts/upgrade_rehearsal.py (offline self-test:
# tests/test_upgrade_rehearsal_watchdog.py).
#
# Starting points, each in its own work dir with its own step table and its own
# "UPGRADE REHEARSAL START (from X)" line:
#   the newest published version below the candidate (8.0.0 while 8.1.0 is the candidate) and, for a
#   candidate above 8.2.0, the two old-bundle starts (8.2.0 and 8.2.0+engine-first). The last published 7.x is not a default
#   start since 2026-12-17 (Sam, nexus-uy54u: 6e tests no 7.x upgrade); `--from-version 7.99.0` runs it by hand.
#   7.76.0 (before per-collection indexes: its upgrade boot builds every pci_ index, and the PCI keep check restarts the
#   engine mid-build, during nx upgrade, and judges by pid) is not a default start since 2026-12-17 (Sam, nexus-uy54u);
#   `--from-version 7.76.0` still runs it by hand, and engine-release Step 3h Leg B covers the restart on every engine cut.
#   `--from-version X.Y.Z[,X.Y.Z...]` runs some of them alone (and is then not the release gate; with --json-out it
#   is one part of the parallel form, tests/e2e/upgrade-rehearsal-parallel.sh, whose merge is the gate). Around
#   `nx upgrade` the driver also records the WAL bytes and MB/s PG wrote (see the driver's docstring
#   for the extrapolation). A start whose nx upgrade ceiling is unset (a None entry in the driver's
#   UPGRADE_CEILINGS_S) cannot pass, and the gate ends NOT RUN (exit 2).
#
# Self-provisioning: builds the wheel from THIS checkout (or, with NEXUS_TARGET_RELEASE=X.Y.Z,
# installs that published version), uses a throwaway HOME and NEXUS_CONFIG_DIR under a work dir,
# NX_LOCAL=1, no cloud, no Voyage key, NX_NO_TELEMETRY=1. Ambient state is not trusted: every
# step runs under an allowlisted environment built by the driver.
#
# Usage: tests/e2e/upgrade-rehearsal.sh [driver flags]
#   --from-version X.Y.Z[,X.Y.Z...]|both   (default both)
#   --standin                   small stand-in prepare instead of the real seeder (development)
#   --rows-floor N, --silence-limit S, --upgrade-ceiling S, ...   see scripts/upgrade_rehearsal.py --help
#   --engine-jar PATH           run the new client's engine from a built jar (also NEXUS_SERVICE_JAR),
#                               e.g. one built from the PCI restart fix
#   --keep-work                 keep the work tree on success too (failure always keeps the logs) and each
#                               start's PG store (base, pg_wal), which the driver frees after every start otherwise
#   --no-seed-cache             seed every start in full (see "Seed cache"); a non-default setting
#   --evidence-dir DIR          keep each start's small evidence (its step logs with the chunk log of `nx upgrade`, the engine
#                               logs, pg.log, verdict.json and prepare.json, and the run's verdict.json and build.log) under DIR
#                               on success as well as on failure; DIR is relative, inside this copy, and is created at the
#                               start so a fetch of it always finds a directory; a file over 20 MiB (a pg.log or engine log)
#                               keeps its last 20 MiB and TRUNCATED.txt in DIR names it. The parallel script gives each part one and
#                               fetches it. config.yml, credentials and tokens are never copied. A wrapper option: the driver
#                               never sees it, so it is not a non-default setting
#
# Seed cache (preparation only): the prepared store of each start is kept on the run host under
# ~/.cache/lab-remote/upgrade-rehearsal-seeds/ ($NEXUS_UPGRADE_REHEARSAL_SEED_CACHE moves it; never the work
# dir above) and restored in place of the seeder when the key matches: the previous release, the engine tag it
# pins, the platform, the prepare command and SEED_FORMAT (scripts/upgrade_rehearsal_seed_format.py: bump it when the
# seeder's output changes; the seeder files' hashes are recorded in the entry, and a hit whose files differ says "seeder
# changed since bake <date>" on its prepare row instead of missing). One entry per start and prepare
# family (real or --standin); one unused for 30 days is removed. The cache changes no criterion: a corrupt,
# partial or mismatched entry, a dirty destination, a failing read of the restored store, or a row count under the
# floor or different from the manifest, seeds in full (a defective entry is deleted). A hit gives the store a fresh
# PG port and rewrites the old run dir to the new one in text files and the catalog's path columns. Each start's
# table has a "prepare (setup)" row that says "store restored from cache <key> (saved <date>)" or "seeded (cache
# miss, saved <key>)". The cache is on by default and does not make a run non-default; --no-seed-cache does.
#
# Shared seed store (nexus-zzbtl): the entries are baked once and kept on chas (~nxtest/.cache/lab-remote/
# upgrade-rehearsal-seeds-shared/<platform>/<key>.tar.zst, or .tar.gz for darwin-arm64: hellmini has no zstd), so a fresh
# host or a new seeder edit does not pay the seed (13 minutes for an 86,000-row start on chas and qwent, 20 for 7.76.0,
# 45 for 7.76.0 on hellmini). The parallel script fetches each host's entries into its cache before it dispatches, and
# lists the starts whose store entry cannot serve this tree (another SEED_FORMAT, Python or prepare command) as
# "NEEDS BAKE: <start> <platform> (store holds SEED_FORMAT n, tree has m)" instead of relaying a useless entry.
# For this single form, fetch by hand from the laptop first (only the laptop reaches every host; hellmini cannot ssh to chas):
#   uv run python scripts/upgrade_rehearsal_seed_store.py fetch --from-version 8.2.0,8.9.0 --to hhildebrand@hellmini
# First use, and after a SEED_FORMAT bump or for a new release line: bake each platform's entries, one command per host
# (bake takes several starts, X.Y.Z[,X.Y.Z...], and each is published when it is done):
#   lab-remote --host chas! -c lab-m -- uv run python scripts/upgrade_rehearsal_seed_store.py bake --from-version 8.2.0 --platform linux-x86_64
#   lab-remote --host hellmini! -c lab-mac-m -- uv run python scripts/upgrade_rehearsal_seed_store.py bake --from-version 8.2.0 --platform darwin-arm64
# hellmini cannot reach chas, so its bake ends with exit 3 ("SAVED ..., NOT PUBLISHED") and the entry is relayed from the
# laptop, once per start:
#   uv run python scripts/upgrade_rehearsal_seed_store.py publish --from-version 8.2.0 --from hhildebrand@hellmini --to nxtest@chas
# A full seed on chas publishes its save only into an empty slot or over the same key, and says why on its prepare row
# when it does not (another host: "no shared store on this host"; another key: "bake to replace it"). A fetch that cannot
# finish says why and the start seeds in full. The store changes no criterion: the restore checks a fetched entry as it
# checks any (inventory, row floor, manifest row count).
#
# Install cache (nexus-zzbtl): install-prev downloads the previous release's wheels (torch alone is 847 MB), and a slow
# PyPI download ran the 7.76.0 start past its 900 s ceiling on chas twice. A bake therefore also keeps the uv wheel cache of
# its cold install as a second store entry, <version>-install-<hash> beside the seed (key: version, platform, Python), with a
# digest of its files, and the fetch above relays it into the host's install root (~/.cache/lab-remote/upgrade-rehearsal-installs,
# $NEXUS_UPGRADE_REHEARSAL_INSTALL_CACHE) and checks the digest after the unpack. install-prev then seeds the throwaway HOME's
# own uv cache from the entry (hardlinks for the wheels, copies for the rest; the entry is never written, and UV_CACHE_DIR
# stays unset so the judged package-upgrade step finds the same warm cache) and runs the SAME `uv tool install --python 3.12
# conexus==X.Y.Z`: uv still resolves against PyPI and installs what it resolves, and only wheels it already holds are not
# downloaded again. The "install (setup)" row of each table says which way it went, how many MB uv still fetched and how the
# files were put in HOME. A host with no entry, an entry baked by another uv minor version, a failed digest check, or a cached
# attempt that failed twice installs from PyPI as before (worst case for the step: 600 + 600 + 900 s), and none of that changes what is judged (--no-install-cache does the
# same on purpose and, like --no-seed-cache, is a non-default setting). A start with no usable entry in the store is listed as
# "INSTALL CACHES MISSING"; add it, with no seed: scripts/upgrade_rehearsal_seed_store.py bake --install-only --from-version X.Y.Z.
#
# --engine-from-draft engine-service-vX.Y.Z (emergency patch release only, gate-only): take that engine from the DRAFT release's assets,
# fetched beforehand by scripts/fetch_draft_engine.py into .engine-draft/<tag>/ of this copy. They pass the same sha256 and sigstore gates;
# the PASSED line then ends "[engine from DRAFT release <tag>, gate-only]", and the --acquire gate on the published bytes is still required
# before the client tag. Not a non-default setting: the verdict is the gate's, labelled by its source.
#
# Heavy: run it on a lab host, e.g.
#   lab-remote -c lab-m -- tests/e2e/upgrade-rehearsal.sh
# The last line is the gate's own, "UPGRADE REHEARSAL GATE: <word> ...", and the exit says the same:
#   exit 0  PASSED                every start passed, no non-default setting
#   exit 1  FAILED                a breach, a failed step, a non-vacuity finding, a surviving postmaster,
#                                 a wheel build that failed
#   exit 2  NOT RUN               the harness could not start (no usable Python, an unreadable PyPI listing, a
#                                 wheel version already published), or a start's ceiling is pending
#           NOT THE RELEASE GATE  every start passed under any non-default flag (--standin, a single
#                                 --from-version, --engine-jar or NEXUS_SERVICE_JAR, any --*-ceiling, ...):
#                                 a development run. --work, the target and --json-out, --keep-work and --evidence-dir do not count.
# Only the "GATE:" line counts; the per-start lines never start with it. A run whose driver ends without
# one (a crash, a bad flag) prints "UPGRADE REHEARSAL GATE: FAILED" and exits 1, whatever the driver's code
# was. Run it in the background. A start costs its installs and nx upgrade (13 to 1018 s measured) plus, on a seed cache
# miss, 13 to 45 minutes of seeding; lab-run ends a grant at 7200 s, so the release runs the parallel form (release skill, Step 6e).
set -euo pipefail

# shellcheck source=lib/python.sh disable=SC1091
source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/lib/python.sh"
# shellcheck source=lib/engine_draft.sh disable=SC1091
source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/lib/engine_draft.sh"
e2e_python_resolve || {
    echo "UPGRADE REHEARSAL GATE: NOT RUN: no usable Python for the harness (see the message above)"
    exit 2
}

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
KEEP_WORK=0
EVIDENCE_DIR=""
DRIVER_ARGS=()
DRAFT_TAG="${NX_ENGINE_FROM_DRAFT:-}"
while [ $# -gt 0 ]; do
    case "$1" in
        --keep-work) KEEP_WORK=1; DRIVER_ARGS+=("$1"); shift ;; # the driver keeps the PG store too
        --evidence-dir|--evidence-dir=*)
            if [ "$1" = --evidence-dir ]; then
                [ $# -ge 2 ] || { echo "UPGRADE REHEARSAL GATE: NOT RUN: --evidence-dir needs a value (see --help)"; exit 2; }
                EVIDENCE_DIR="$2"; shift 2
            else
                EVIDENCE_DIR="${1#--evidence-dir=}"; shift
            fi
            case "/$EVIDENCE_DIR/" in
                "//"|/../*|*/../*|*/./*) EVIDENCE_DIR="/" ;; # not a path inside the copy
            esac
            case "$EVIDENCE_DIR" in
                /*) echo "UPGRADE REHEARSAL GATE: NOT RUN: --evidence-dir must be a relative path inside the copy, without .."; exit 2 ;;
            esac
            ;;
        --engine-from-draft|--engine-from-draft=*)
            if [ "$1" = --engine-from-draft ]; then
                [ $# -ge 2 ] || { echo "UPGRADE REHEARSAL GATE: NOT RUN: --engine-from-draft needs an engine tag (see --help)"; exit 2; }
                DRAFT_TAG="$2"; shift 2
            else
                DRAFT_TAG="${1#--engine-from-draft=}"; shift
            fi
            ;;
        -h|--help)
            sed -n '2,/^set -euo/p' "${BASH_SOURCE[0]}" | sed '$d' | sed 's/^# \{0,1\}//'
            exit 0
            ;;
        *) DRIVER_ARGS+=("$1"); shift ;;
    esac
done
EVIDENCE_ABS=""
if [ -n "$DRAFT_TAG" ]; then
    NX_ENGINE_FROM_DRAFT="$DRAFT_TAG"
    NX_ENGINE_DRAFT_DIR="$REPO_ROOT/.engine-draft/$DRAFT_TAG"
    export NX_ENGINE_FROM_DRAFT NX_ENGINE_DRAFT_DIR
fi
engine_draft_check || { echo "UPGRADE REHEARSAL GATE: NOT RUN: the engine-from-draft opt-in is not usable (see the message above)"; exit 2; }
[ -z "$EVIDENCE_DIR" ] || EVIDENCE_ABS="$REPO_ROOT/${EVIDENCE_DIR%/}"

MVV_TMP="${TMPDIR:-/tmp}"
MVV_TMP="${MVV_TMP%/}"
WORK="$(mktemp -d "$MVV_TMP/upgrade-rehearsal-XXXXXX")"
[ -z "$EVIDENCE_ABS" ] || mkdir -p "$EVIDENCE_ABS"
GATE_OK=0
GATE_MATCH='^UPGRADE REHEARSAL GATE: (PASSED|FAILED|NOT RUN|NOT THE RELEASE GATE)'
LAST_LINE="UPGRADE REHEARSAL GATE: FAILED: the harness did not finish"

EVIDENCE_MAX_BYTES=20971520
# shellcheck disable=SC2329  # called from copy_evidence, which cleanup runs
truncate_evidence() { # truncate_evidence DEST: a file over 20 MiB keeps its last 20 MiB, and TRUNCATED.txt names it
    local f size
    while IFS= read -r f; do
        size="$(wc -c <"$f" | tr -d ' ')"
        if tail -c "$EVIDENCE_MAX_BYTES" "$f" >"$f.tail" 2>/dev/null && mv "$f.tail" "$f"; then
            echo "${f#"$1"/}: kept the last $EVIDENCE_MAX_BYTES of $size bytes" >>"$1/TRUNCATED.txt"
        else
            rm -f "$f.tail"
        fi
    done < <(find "$1" -type f -size +20480k 2>/dev/null)
}

# shellcheck disable=SC2329  # called from cleanup, which the EXIT trap runs
copy_evidence() { # copy_evidence DEST: the small evidence of every start, and the run's own verdict and build log
    local dest=$1 run rdest
    mkdir -p "$dest"
    for run in "$WORK"/from-*; do
        [ -d "$run" ] || continue
        rdest="$dest/${run##*/}"
        mkdir -p "$rdest"
        cp -R "$run/logs" "$rdest/logs" 2>/dev/null || true
        cp "$run/verdict.json" "$run/prepare.json" "$rdest/" 2>/dev/null || true
        [ -d "$run/config/logs" ] && cp -R "$run/config/logs" "$rdest/engine-logs" 2>/dev/null || true
        [ -f "$run/config/postgres/pg.log" ] && cp "$run/config/postgres/pg.log" "$rdest/pg.log" 2>/dev/null || true
    done
    cp "$WORK/verdict.json" "$WORK/build.log" "$dest/" 2>/dev/null || true
    truncate_evidence "$dest"
}

cleanup() {
    local rc=$?
    # --evidence-dir: the evidence is kept whatever the outcome, before anything below can end the cleanup early
    [ -z "$EVIDENCE_ABS" ] || copy_evidence "$EVIDENCE_ABS"
    # A postmaster still running over a work dir we are about to delete holds a SysV shm segment
    # for good. The driver stops its own stack; this only verifies, by the pid the cluster wrote
    # in OUR work dir, and keeps the tree rather than orphan one.
    local f pid
    while IFS= read -r f; do
        pid="$(head -n1 "$f" 2>/dev/null || true)"
        if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null; then
            echo "WORK KEPT: $WORK (postmaster $pid from $f is still running; removing the tree would orphan it)" >&2
            # A run that left a postmaster behind is not a pass, whatever the driver printed.
            echo "UPGRADE REHEARSAL GATE: FAILED: postmaster $pid from $f survived the run (was: $LAST_LINE)"
            exit 1
        fi
    done < <(find "$WORK" -name postmaster.pid 2>/dev/null)
    if [ "$GATE_OK" != 1 ] && [ "$KEEP_WORK" != 1 ]; then
        # Keep only small evidence: step logs, verdicts, the prepare JSON and the service-side
        # root causes under the sandbox config dir. config.yml, credentials and tokens are never
        # copied. The multi-GB tree is removed.
        local evidence="$MVV_TMP/${WORK##*/}-logs"
        copy_evidence "$evidence"
        echo "FAILURE EVIDENCE PRESERVED: $evidence (work tree removed; --keep-work keeps it)" >&2
    fi
    if [ "$GATE_OK" = 1 ] && [ "$KEEP_WORK" = 1 ]; then
        echo "WORK KEPT: $WORK (--keep-work)" >&2
    elif [ "$KEEP_WORK" != 1 ]; then
        rm -rf "$WORK" || true
    fi
    echo "$LAST_LINE"
    return "$rc"
}
DRIVER_PID=""
TEE_PID=""
# A signal must reach the driver, which runs its own cleanup (stack stop, postmaster reap): bash would
# otherwise hold the trap until a foreground driver ended. The driver runs in the background so that
# `wait` is interruptible; then this waits for the driver's cleanup before the work dir is judged.
forward_signal() {
    local code=$1
    if [ -n "$DRIVER_PID" ] && kill -0 "$DRIVER_PID" 2>/dev/null; then
        kill -TERM "$DRIVER_PID" 2>/dev/null || true
        wait "$DRIVER_PID" 2>/dev/null || true
    fi
    if [ -n "$TEE_PID" ]; then wait "$TEE_PID" 2>/dev/null || true; fi
    exit "$code"
}
trap cleanup EXIT
trap 'forward_signal 130' INT
trap 'forward_signal 143' TERM
trap 'forward_signal 129' HUP

if [ -n "${NEXUS_TARGET_RELEASE:-}" ]; then
    TARGET_ARGS=(--target-release "$NEXUS_TARGET_RELEASE")
    echo "upgrade rehearsal: target is the PUBLISHED conexus $NEXUS_TARGET_RELEASE"
else
    echo "── build the wheel under test ──"
    if ! ( cd "$REPO_ROOT" && uv build --wheel -o "$WORK/dist" ) >"$WORK/build.log" 2>&1; then
        LAST_LINE="UPGRADE REHEARSAL GATE: FAILED: wheel build failed (see $WORK/build.log)"
        echo "$LAST_LINE" >&2
        exit 1
    fi
    WHEELS=("$WORK"/dist/conexus-*.whl)
    WHEEL="${WHEELS[0]}"
    [ -f "$WHEEL" ] || { LAST_LINE="UPGRADE REHEARSAL GATE: FAILED: the build produced no wheel"; exit 1; }
    TARGET_ARGS=(--target-wheel "$WHEEL")
fi

mkfifo "$WORK/driver.fifo"
tee "$WORK/driver.out" <"$WORK/driver.fifo" &
TEE_PID=$!
set +e
"$E2E_PYTHON" -u "$REPO_ROOT/scripts/upgrade_rehearsal.py" \
    --work "$WORK" "${TARGET_ARGS[@]}" "${DRIVER_ARGS[@]+"${DRIVER_ARGS[@]}"}" \
    >"$WORK/driver.fifo" 2>&1 &
DRIVER_PID=$!
wait "$DRIVER_PID"
rc=$?
wait "$TEE_PID"
set -e
DRIVER_PID=""
TEE_PID=""

LAST_LINE="$(grep -E "$GATE_MATCH" "$WORK/driver.out" | tail -n1 || true)"
if [ -z "$LAST_LINE" ]; then
    # No gate line from the driver: the wrapper's own FAILED line, and exit 1 whatever the driver's code
    # was (an argparse error exits 2, which the release skill reads as NOT RUN).
    LAST_LINE="UPGRADE REHEARSAL GATE: FAILED: the driver ended (exit $rc) without a verdict line"
    exit 1
fi
if [ "$rc" = 0 ] && [[ "$LAST_LINE" == "UPGRADE REHEARSAL GATE: PASSED"* ]]; then
    GATE_OK=1
    exit 0
fi
# A driver that exits 0 without the PASSED gate line, or any non-zero exit, is not a pass.
[ "$rc" != 0 ] || rc=1
exit "$rc"
