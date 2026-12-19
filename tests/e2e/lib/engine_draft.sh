# shellcheck shell=bash
# The gate-only opt-in that lets a release leg install the engine from a DRAFT engine release
# (emergency patch release; docs/agents/engine-service-release.md § Emergency client legs).
# Source it, then call `engine_draft_check`.
#
#   NX_ENGINE_FROM_DRAFT=engine-service-vX.Y.Z   the tag to take from the draft
#   NX_ENGINE_DRAFT_DIR=<dir>                    what scripts/fetch_draft_engine.py fetched
#
# Unset (the default) changes nothing. Set, the product's download of that one tag is served from the
# directory and still passes the sha256 and sigstore gates (src/nexus/daemon/draft_engine.py). The
# check sets ENGINE_DRAFT_NOTE, which a leg appends to its verdict line, so a draft-sourced run reads
# differently from a published one. Never set these for an end-user install.

# engine_draft_check: (returns 2 on a bad opt-in; callers `|| exit 2`) validate the opt-in, print the banner, set ENGINE_DRAFT_NOTE ("" when off).
engine_draft_check() {
    # shellcheck disable=SC2034  # read by the sourcing leg
    ENGINE_DRAFT_NOTE=""
    [ -n "${NX_ENGINE_FROM_DRAFT:-}" ] || return 0
    local tag="$NX_ENGINE_FROM_DRAFT" dir="${NX_ENGINE_DRAFT_DIR:-}"
    case "$tag" in
        engine-service-v[0-9]*) ;;
        *) echo "NX_ENGINE_FROM_DRAFT=$tag is not an engine-service-vX.Y.Z tag" >&2; return 2 ;;
    esac
    [ -n "$dir" ] || { echo "NX_ENGINE_FROM_DRAFT is set but NX_ENGINE_DRAFT_DIR is not: run scripts/fetch_draft_engine.py $tag" >&2; return 2; }
    [ -d "$dir" ] || { echo "NX_ENGINE_DRAFT_DIR=$dir is not a directory: run scripts/fetch_draft_engine.py $tag" >&2; return 2; }
    dir="$(cd "$dir" && pwd)"
    [ "$(cat "$dir/DRAFT-RELEASE" 2>/dev/null)" = "$tag" ] ||
        { echo "$dir is not a fetched copy of the draft $tag (no matching DRAFT-RELEASE): run scripts/fetch_draft_engine.py $tag" >&2; return 2; }
    export NX_ENGINE_DRAFT_DIR="$dir"
    # shellcheck disable=SC2034  # read by the sourcing leg
    ENGINE_DRAFT_NOTE=" [engine from DRAFT release $tag, gate-only]"
    echo "== ENGINE FROM DRAFT RELEASE $tag (gate-only; the --acquire gate on the published bytes is still required before the client tag) ==" >&2
}
