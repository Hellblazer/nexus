#!/bin/bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
#
# Reinstall the nx CLI as a NEW generation, leaving every live holder alone.
# nexus-utpuw.8 (P4). This script satisfies the acceptance criterion in
# nexus-utpuw comment 1: bare `scripts/reinstall-tool.sh`, zero flags, zero
# steps, ALWAYS succeeds under any number of live sessions.
#
# ── WHY THERE IS NO LONGER ANYTHING TO REFUSE ────────────────────────────────
# `uv tool install --reinstall` rebuilt the venv IN PLACE, so every live holder
# (nx-mcp in every Claude session, the storage service, an in-flight `nx index`)
# suffered delayed lazy-import failures after the swap: vanished certifi cacert,
# package metadata reading as version '0.0.0', ModuleNotFoundError for modules
# that are on disk (nexus-q3xrx, diagnosed 2026-06-11 from 95 cacert tracebacks).
# Safety was structurally impossible, so this script grew a refusal, then
# --force to override it, then a whole choreography (nexus-otnvr) that KILLED
# Claude-session MCP servers and stopped and restarted the aspect-worker, MinerU
# and the storage service to clear the tree before swapping it.
#
# None of that is needed now and all of it is gone. An install builds a fresh
# <tools>/gen-<stamp> and atomically repoints <tools>/current. The tree a
# running process resolved at spawn stays byte-identical underneath it, so
# holders are not an obstacle to be cleared -- they are a fact to report. They
# converge on their next spawn. The refusal path, --force, --cycle-daemons,
# --cycle-mcp and --no-cycle are DELETED, not kept as escape hatches: an exit
# status meaning "occupied" smuggles the refusal back in wearing a different hat.
#
# ── WHAT SURVIVES, AND WHY IT IS NOT THE SAME THING ──────────────────────────
# The downgrade and divergent-source guards are a DIFFERENT failure class and
# comment 1 preserves them explicitly. They do not protect live processes from a
# swap; they protect the install from being replaced by something older or from
# a different source. Each keeps its OWN narrow override (F4): a guard you
# cannot deliberately override is not a guard, it is a wall. There is
# deliberately NO single flag that bypasses both -- that is --force wearing a
# new name, and it drifts back into bypassing everything.
#
# Usage:
#   scripts/reinstall-tool.sh [source] [--allow-downgrade]
#                             [--allow-registry-over-dev] [--reuse-current]
#     --reuse-current: preserve a matching pinned registry generation during a rollout.
#     Omit for deliberate repair, even at the same version.
#     source: install source (default "." for local dev, "conexus" for PyPI)
set -euo pipefail

_here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
_INSTALL="$_here/../src/nexus/_install"

# layout.sh dispatches to layout_core.py beside it, and a sourced file
# cannot find its own directory under POSIX sh. We already know it.
NX_LAYOUT_HOME="$_INSTALL"
# shellcheck source=/dev/null
. "$_INSTALL/layout.sh"
# shellcheck source=/dev/null
. "$_INSTALL/flip.sh"
# shellcheck source=/dev/null
. "$_INSTALL/shims.sh"
# shellcheck source=/dev/null
. "$_INSTALL/census.sh"
# shellcheck source=/dev/null
. "$_INSTALL/gc.sh"
# shellcheck source=/dev/null
. "$_INSTALL/legacy.sh"

SOURCE="."
ALLOW_DOWNGRADE=0
REUSE_CURRENT=0
ALLOW_REGISTRY_OVER_DEV=0

_removed() {
    echo "$1 no longer exists." >&2
    echo "" >&2
    echo "  It existed because an in-place venv swap broke live holders, so the" >&2
    echo "  only choices were to refuse or to break them deliberately. Installs" >&2
    echo "  are side-by-side now: a new generation is built alongside the one" >&2
    echo "  live processes are running from, and nothing is swapped underneath" >&2
    echo "  anybody. There is nothing left to force, cycle, or opt out of." >&2
    echo "" >&2
    echo "  Run it with no flags:  scripts/reinstall-tool.sh" >&2
    exit 64
}

for arg in "$@"; do
    case "$arg" in
        --reuse-current)           REUSE_CURRENT=1 ;;
        --allow-downgrade)          ALLOW_DOWNGRADE=1 ;;
        --allow-registry-over-dev)  ALLOW_REGISTRY_OVER_DEV=1 ;;
        # Refused BY NAME rather than ignored. A caller passing --force believes
        # it forced something; accepting the flag and quietly doing nothing
        # special turns a removed safety story into a false one.
        --force|--cycle-daemons|--cycle-mcp|--no-cycle) _removed "$arg" ;;
        -*) echo "unknown option: $arg" >&2; exit 64 ;;
        *)  SOURCE="$arg" ;;
    esac
done

TOOLS_DIR="$(nx_tools_dir)"
BIN_DIR="$(nx_bin_dir)"

# THE CALLER'S OBLIGATION (nexus-14u80): install_generation.sh claims its
# directory with a bare `mkdir` -- never `mkdir -p` -- because that is what
# makes claiming a stamp race-free. It therefore cannot create its own parent,
# and on a missing tools root it fails reporting stamp collisions that never
# happened. migrate_legacy.sh:102 carries the same line for the same reason.
mkdir -p "$TOOLS_DIR"

CURRENT_LINK="$(nx_current_link "$TOOLS_DIR")"
CURRENT_GEN=""
if [ -L "$CURRENT_LINK" ]; then
    CURRENT_GEN="$(readlink "$CURRENT_LINK")"
fi

# ── Divergent-source guard (nexus-q3xrx incident #2, 2026-06-12) ─────────────
# A PyPI reinstall over a dev install wiped 31 unreleased modules while keeping
# the version string. The signal used to be a `directory = ` line in uv's
# receipt; it is now source_kind in ours, which is the same fact stated by the
# half of the system that owns it.
#
# The receipt is read by the real reader (nx_receipt_kind / nx_receipt_extras ->
# layout_core.read_receipt), not by inline python (nexus-ff366): the inline copies
# had no schema rule, so a receipt written by a newer installer was parsed by a
# private, drifting reader, and a field they could not coerce silently dropped the
# box's extras. The generation path is an argv word to a script, never interpolated
# into python source (nexus-2fyb R5-I1). An unreadable receipt STOPS the script: a
# reinstall that guessed would re-open the 768->384 embedder downgrade.
SOURCE_KIND="$(nx_source_kind "$SOURCE")"

if [ -n "$CURRENT_GEN" ] && [ "$SOURCE_KIND" = "registry" ] \
   && [ "$ALLOW_REGISTRY_OVER_DEV" != "1" ]; then
    _receipt="$(nx_receipt_path "$CURRENT_GEN")"
    if [ -f "$_receipt" ]; then
        _kind="$(nx_receipt_kind "$CURRENT_GEN")" || {
            echo "REFUSING: cannot read the install receipt ${_receipt} (above)." >&2
            echo "  The divergent-source guard needs it; a reinstall that guessed could wipe a dev checkout." >&2
            exit 1
        }
        if [ "$_kind" = "directory" ]; then
            echo "REFUSING: the installed conexus came from a DIRECTORY source (dev"
            echo "  checkout, per ${_receipt}), and '${SOURCE}' is a registry package —"
            echo "  a PyPI reinstall over a dev install wipes unreleased modules while"
            echo "  keeping the version string (nexus-q3xrx incident #2, 2026-06-12)."
            echo "  Pass --allow-registry-over-dev to deliberately return to the"
            echo "  released package."
            exit 1
        fi
    fi
fi

# ── Downgrade / stale-checkout guard (nexus-q3xrx, nexus-r024j) ──────────────
# nexus-zfutt, PRESERVED VERBATIM IN INTENT: resolve the installed version from
# the TARGET tree this invocation is about to replace, never from a bare `nx`
# lookup on the ambient $PATH. A sandbox gate (since deleted) activated a sandbox
# HOME and prepended its own bin dir before calling this script; on a fresh
# sandbox no `nx` exists there yet, so a PATH lookup falls through to the REAL
# global install and a lagging develop pyproject reads as a false downgrade of
# an install this run has nothing to do with. Under generations the target is
# whatever `current` resolves to. A missing one (nothing installed yet)
# correctly skips the comparison -- there is nothing to downgrade.
if [ -n "$CURRENT_GEN" ] && [ "$SOURCE_KIND" = "directory" ] \
   && [ -f "${SOURCE}/pyproject.toml" ] && [ -x "${CURRENT_GEN}/bin/nx" ]; then
    # Pipe-free tail (nexus-i66g4/wbeyi class): capture sed's full output, then
    # take the first line by parameter expansion. Under `set -o pipefail` a
    # still-writing sed closed early by `head -1` risks its SIGPIPE being
    # promoted over head's own successful exit status.
    SRC_VERSION_ALL="$(sed -n "s/^version *= *[\"']\([^\"']*\)[\"']/\1/p" "${SOURCE}/pyproject.toml")"
    SRC_VERSION="${SRC_VERSION_ALL%%$'\n'*}"
    [ -n "$SRC_VERSION" ] || echo "warn: could not parse version from ${SOURCE}/pyproject.toml — downgrade guard inactive"
    INSTALLED_ALL="$("${CURRENT_GEN}/bin/nx" --version 2>/dev/null | sed -n 's/.*version \([0-9][0-9.]*\).*/\1/p' || true)"
    INSTALLED_VERSION="${INSTALLED_ALL%%$'\n'*}"
    if [ -n "$SRC_VERSION" ] && [ -n "$INSTALLED_VERSION" ]; then
        NEWEST="$(printf '%s\n%s\n' "$SRC_VERSION" "$INSTALLED_VERSION" | sort -V | tail -1)"
        if [ "$SRC_VERSION" != "$INSTALLED_VERSION" ] && [ "$NEWEST" = "$INSTALLED_VERSION" ] \
           && [ "$ALLOW_DOWNGRADE" != "1" ]; then
            echo "REFUSING to reinstall: source checkout is ${SOURCE} at version"
            echo "  ${SRC_VERSION}, but the installed nx is ${INSTALLED_VERSION} — this is a"
            echo "  DOWNGRADE (stale checkout? wrong directory?). Two incidents of this"
            echo "  class silently broke the shared install (nexus-q3xrx)."
            echo "  Pass --allow-downgrade to downgrade deliberately."
            exit 1
        fi
        if [ "$SRC_VERSION" = "$INSTALLED_VERSION" ]; then
            echo "WARNING: source ${SOURCE} (branch $(git -C "${SOURCE}" branch --show-current 2>/dev/null || echo '?')) is at ${SRC_VERSION} — the SAME"
            echo "  version as the installed nx (${INSTALLED_VERSION}). Working-tree changes WILL be"
            echo "  picked up, but the version string won't move (release bumps live on"
            echo "  main, not develop — nexus-r024j). To install a released build instead:"
            echo "  scripts/reinstall-tool.sh 'conexus==${INSTALLED_VERSION}'"
        fi
    fi
fi

# ── Extras carry forward from the generation being replaced ──────────────────
# nexus-2fyb: mineru was promoted from an extra to a default dep, so a stale
# receipt still naming it must not propagate. Genuinely optional extras (e.g.
# [local]) are receipt-driven and survive the reinstall.
EXTRAS=""
if [ -n "$CURRENT_GEN" ]; then
    _receipt="$(nx_receipt_path "$CURRENT_GEN")"
    if [ -f "$_receipt" ]; then
        # nexus-2k66t.4.2: the receipt stores extras as a JSON list, and a
        # receipt whose installer_schema is below 2 predates
        # the PDF split: that box has had the stack in every generation, so an
        # existing install carries `pdf` forward (Sam, 2026-10-23). Only a box
        # with no receipt at all (a fresh install) goes without it.
        EXTRAS="$(nx_receipt_extras "$CURRENT_GEN")" || {
            if [ -z "${NX_REINSTALL_EXTRAS:-}" ]; then
                echo "REFUSING: cannot read the install receipt ${_receipt} (above)." >&2
                echo "  Its extras decide what the rebuilt generation carries; guessing would drop them" >&2
                echo "  (the 768->384 embedder downgrade). Name the extras yourself to proceed:" >&2
                echo "  NX_REINSTALL_EXTRAS=local,pdf $0 ...   (or repair the receipt, then re-run)." >&2
                exit 1
            fi
            echo "WARNING: cannot read the install receipt ${_receipt}; using NX_REINSTALL_EXTRAS=${NX_REINSTALL_EXTRAS} as the extras." >&2
            EXTRAS=""
        }
    fi
fi
# NX_REINSTALL_EXTRAS=pdf adds extras to the rebuilt generation (the way a
# directory-source install gets the PDF stack: `nx self install --extras` does
# not apply to one).
if [ -n "${NX_REINSTALL_EXTRAS:-}" ]; then
    EXTRAS="$(printf '%s,%s' "$EXTRAS" "$NX_REINSTALL_EXTRAS" | tr ',' '\n' | sed '/^$/d' | sort -u | paste -sd, -)"
fi

# A pinned registry spec (conexus==7.86.0, or conexus[pdf]==7.86.0) goes to the
# builder as name and version, its own extras folded into EXTRAS, so build_spec
# assembles the spec once with the extras before the pin. Passed whole as the
# source, a preserved extra landed after it: conexus==7.86.0[pdf], which uv
# refuses, and claude-restart-sessions --nx 7.86.0 aborted on it (nexus-jea5y).
BUILD_SOURCE="$SOURCE"
BUILD_VERSION=""
if [ "$SOURCE_KIND" = "registry" ] && [[ "$SOURCE" == *==* ]]; then
    BUILD_SOURCE="${SOURCE%%==*}"
    BUILD_VERSION="${SOURCE#*==}"
    if [[ "$BUILD_SOURCE" == *\[*\] ]]; then
        _spec_extras="${BUILD_SOURCE#*\[}"
        _spec_extras="${_spec_extras%\]}"
        BUILD_SOURCE="${BUILD_SOURCE%%\[*}"
        EXTRAS="$(printf '%s,%s' "$EXTRAS" "$_spec_extras" | tr ',' '\n' | sed 's/^ *//;s/ *$//;/^$/d' | sort -u | paste -sd, -)"
    fi
fi
[ -n "$EXTRAS" ] && echo "Preserving extras: [$EXTRAS]"

# ── Build the new generation, then flip ──────────────────────────────────────
# An unnecessary flip invalidates the Desktop receipt and stops its watcher.
# Compare after normalizing all extras and before creating a generation.
if [ "$REUSE_CURRENT" = 1 ] && [ -n "$CURRENT_GEN" ] && [ "$BUILD_SOURCE" = conexus ] \
   && [ -n "$BUILD_VERSION" ] && [ "${NX_INSTALL_UNPINNED:-}" != 1 ] && [ ! -f "$SOURCE/uv.lock" ]; then
    # The receipt has no Torch backend field. Honor explicit Linux requests.
    if [ -n "${NX_TORCH_BACKEND:-}" ] && [ "$(uname -s)" = Linux ]; then
        _reuse=no
    else
        _reuse="$(python3 -I "$_here/reuse_nx_release.py" "$CURRENT_GEN" "$BUILD_VERSION" "$EXTRAS")"
    fi
    if [ "$_reuse" = yes ]; then
        echo "Keeping current generation $CURRENT_GEN for conexus==$BUILD_VERSION"
        exit 0
    fi
fi

_build_args=(--source "$BUILD_SOURCE")
[ -n "$BUILD_VERSION" ] && _build_args+=(--version "$BUILD_VERSION")
[ -n "$EXTRAS" ] && _build_args+=(--extras "$EXTRAS")

# nexus-jd8fi drift: install what the lock says, not what PyPI says today.
# Without this the generation resolved mineru 3.4.5 while
# uv.lock and every gate on this box ran 3.1.11. `uv export` of
# the committed lock (frozen: never re-resolves) becomes a constraints file;
# the builder hands it to `uv pip install -c`. Only a checkout carries a lock.
CONSTRAINTS_FILE=""
if [ -f "$SOURCE/uv.lock" ]; then
    CONSTRAINTS_FILE="$(mktemp "${TMPDIR:-/tmp}/nx-constraints.XXXXXX")"
    # --all-extras: a receipt-preserved extra (e.g. [local]) is installed in the
    # same `uv pip install`, so its dependencies must be constrained too.
    if uv export --frozen --no-hashes --no-emit-project --no-dev --all-extras --directory "$SOURCE" \
            > "$CONSTRAINTS_FILE" 2>/dev/null; then
        _build_args+=(--constraints "$CONSTRAINTS_FILE")
        echo "Constraining to uv.lock ($(grep -c '==' "$CONSTRAINTS_FILE") pins)"
    else
        echo "reinstall-tool: uv export of $SOURCE/uv.lock failed; refusing an unconstrained install" >&2
        rm -f "$CONSTRAINTS_FILE"
        exit 1
    fi
fi

GEN="$("$_INSTALL/install_generation.sh" "${_build_args[@]}")"
[ -n "$CONSTRAINTS_FILE" ] && rm -f "$CONSTRAINTS_FILE"
nx_flip_current "$GEN" "$TOOLS_DIR"
nx_write_shims "$GEN" "$BIN_DIR"

# ── Register a legacy uv tree, if one exists, in the GC ledger ───────────────
# Every checkout-driven generation box is a HYBRID: this script builds a
# generation beside whatever `uv tool install conexus` left behind, and until
# nexus-hibpr nothing on this path told gc.sh about that tree. migrate_legacy.sh
# registers it; this path never ran migrate_legacy.sh. So the tree sat outside
# the ledger for good -- never reaped once its holders left, invisible to the
# holder census, and still a valid target for a stray `uv tool upgrade conexus`
# (the box this was measured on had 8 processes bound to an unregistered
# 7.19.0 tree). Registration is the whole fix: gc.sh already reaps a
# registered pseudo-generation once nothing holds it. Nothing is deleted here.
_legacy="$(nx_legacy_venv_dir "" 2>/dev/null)" || _legacy=""
if [ -n "$_legacy" ] && [ -d "$_legacy/bin" ]; then
    if nx_register_legacy_generation "$_legacy" "$TOOLS_DIR"; then
        echo "Registered the legacy uv tree for reap once nothing runs from it: $_legacy"
    fi
fi

"${GEN}/bin/nx" --version || true

# ── Report holders. Do not act on them. ──────────────────────────────────────
# Guard semantics INVERT here (design point 5): the old script used this census
# to decide whom to refuse or kill. Nothing is killed and nothing is refused;
# the holders of older generations are named so the operator knows why those
# trees are still on disk, and told the one true thing about them -- they
# converge by themselves.
_snapshot="$(_nx_ps_snapshot refresh)"
for _gen in "$TOOLS_DIR"/"$NX_GENERATION_PREFIX"*; do
    [ -e "$_gen" ] || continue
    [ "$_gen" = "$GEN" ] && continue
    _pids="$(nx_generation_holder_pids "$_gen" "$_snapshot" || true)"
    [ -n "$_pids" ] || continue
    _count="$(printf '%s\n' "$_pids" | grep -c . || true)"
    echo "${_count} holder(s) still bound to $(basename "$_gen"); they converge at their next spawn."
done

# Reap what no rule protects. The five never-delete rules (current, previous,
# any generation with a live holder (the process census, or a live interpreter
# holding its lease), the generation hosting this installer, and the lease itself)
# are absolute, so a held tree survives this call however old it is.
nx_gc_generations --keep 3 "$TOOLS_DIR" || true
