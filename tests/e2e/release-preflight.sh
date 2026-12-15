#!/usr/bin/env bash
# owner: release
# guards: nexus-0r1uz; scripts/publish-mineru-weights.py,src/nexus/mineru_weights.py
# class: U
# Release PREFLIGHT: every seconds-scale, deterministic release blocker, run
# FIRST and run ALL — never abort on the first red. The ONE preflight (cleanup
# step 11, nexus-0r1uz): the former pin-sweep script is folded in here.
#
# WHY THIS EXISTS (2026-08-22, the 7.15.0 cut). The battery was ordered
# expensive-legs-first and abort-on-first-red, so each blocker cost a full
# replay of everything before it and hid every other blocker behind it. One
# blocker that day was a pure assertion costing well under a second:
# REQUIRED_CHECK_CONTEXTS drift vs main's live branch protection, found 13.5
# minutes into local-service-gate, at the very end of its run. Cheap checks
# first, all of them, collecting every failure, before a single expensive leg
# starts. A red here costs seconds; the same red found downstream costs an hour
# and masks its siblings.
#
# THE CHECKS:
#   wire-contract-ledger   check_engine_release_floor.py --ledger-only (merge-blocking on every PR to main)
#   wire-ledger-shipped    on a release tree, no ## Unshipped wire-ledger entry may ship in it (release skill Step 4b)
#   ci-evidence-contexts   the required-context drift tests, run with `-m ""` so the live check executes
#   mandatory-pins         the GitHub-backed mandatory_regression_pin tests, under the operator's real HOME
#   pin sweep              the non-lint pin tests, wire-contract pairing, ruff over src
#   mineru-weights-published  the MinerU weights tag serves the client's pinned MANIFEST.tsv and every asset (F35)
#
# NO LINT BUCKET (nexus-jh1f2 cut 3, Sam 2026-11-10). The `-m lint` bucket was about
# 15 of this file's ~19 minutes. PR CI's test-lint job runs it on the release PR and
# feeds pytest-gate, main's required check, and develop CI ran it on the parent; the
# two lint reds a release preflight caught in the audit window (7.98.0, 7.88.0) are
# both tests test-lint runs. Do not add it back here.
#
# ADMISSION CRITERIA -- a check belongs here only if it is genuinely release-
# BLOCKING and deterministic (no ambient service, no sandbox HOME). Anything
# slower stays in the battery proper. This file must never grow into a second
# battery. A pytest leg here runs with NX_TEST_T2_SUBSTRATE=none (or, if it ever
# needs the engine, NX_SUITE_LEASE_WAIT=0) so it never queues on the suite lease
# behind another session's run, silently, for up to 30 minutes
# (tests/test_release_preflight_lease_detail.py pins this).
#
# NON-VACUITY: a check whose dependency is absent reports SKIP and the run
# ends UNVERIFIED (exit 2), never PASSED. "Could not check" is not "fine".
#
# --only <leg>[,<leg>]  (nexus-zzbtl.14): run exactly the named legs and nothing else. The CI job
# release-preflight-unique runs `--only wire-ledger-shipped,mineru-weights-published` on PRs into main:
# those two legs have no other home, the rest of this file is covered by stage-0 --release and PR CI.
# An unknown name exits 64 before any leg runs and names the bad leg and the known ones. A partial
# run is not the full preflight's verdict, so an --only run neither clears nor writes the verdict
# marker below. Exit codes otherwise as for a full run: 0 passed, 1 a leg failed, 2 unverified.
set -uo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."

# `cmd | head -1` pipes a producer into an early-exit consumer, which
# tests/test_pipefail_early_exit_consumer_lint.py forbids under `set -o
# pipefail`: head can exit before the producer finishes, masking its status
# (or SIGPIPE-ing it). This script is NEW, so it takes the clean shape rather
# than joining that lint's exemption list -- capture the whole value, then
# slice the first line with a parameter expansion. No pipe, no early exit.
first_line () { printf '%s' "${1%%$'\n'*}"; }

PASS=0; FAIL=0; SKIP=0
declare -a RESULTS=()

record () { # status, name, detail
  RESULTS+=("$1|$2|$3")
  case "$1" in
    PASS) PASS=$((PASS+1)) ;;
    FAIL) FAIL=$((FAIL+1)) ;;
    SKIP) SKIP=$((SKIP+1)) ;;
  esac
  printf '  [%s] %s%s\n' "$1" "$2" "${3:+ -- $3}"
}

# lease_refusal_detail OUTPUT: "suite lease held by <holder>" when OUTPUT carries the
# suite lease's pytest.exit banner ("Exit: suite lease: refusing to start|run. The
# lease is held by <holder>; ..." or "... held by <holder> after waiting N s ..."),
# else nothing. Anchored at LINE START on pytest's own "Exit: " line (pytest writes it
# to stderr on its own line before the "! _pytest.outcomes.Exit: ... !" banner), so a
# failing test whose assertion QUOTES the refusal ("E   ... Exit: suite lease: ...",
# or the banner's mid-line "_pytest.outcomes.Exit:") is not mistaken for it. No pipe
# into an early-exit consumer (tests/test_pipefail_early_exit_consumer_lint.py).
lease_refusal_detail () {
  local line holder
  line="$(printf '%s' "$1" | grep -aE '^Exit: suite lease: refusing to (start|run)\.')"
  [ -n "$line" ] || return 0
  line="$(first_line "$line")"
  case "$line" in
    *'The lease is held by '*) holder="${line#*The lease is held by }" ;;
    *) holder="unknown (the refusal line carries no holder)" ;;
  esac
  holder="${holder%%;*}"
  holder="${holder%% after waiting*}"
  printf 'suite lease held by %s' "$holder" | cut -c1-160
}

check () { # name, command...
  local name="$1"; shift
  local out rc
  out="$("$@" 2>&1)"; rc=$?
  if [ $rc -eq 0 ]; then
    record PASS "$name" ""
  else
    # Strip ANSI first: pytest colourises source context, and an un-stripped
    # grep happily returns a highlighted SOURCE line instead of the assertion.
    # The detail line is what the next person reads -- it must name the cause.
    local detail stripped
    stripped="$(printf '%s' "$out" | sed -e 's/\x1b\[[0-9;]*m//g')"
    # A pytest leg that exits through the suite lease (tests/conftest.py
    # _take_suite_lease: another substrate-heavy run held the box for the whole
    # wait, or NX_SUITE_LEASE_WAIT=0) prints one pytest.exit banner and no test
    # output at all, so every pattern below used to miss it and the leg read as
    # a broken test. Name the lease and its holder instead (nexus-tvt6u).
    detail="$(lease_refusal_detail "$stripped")"
    if [ -n "$detail" ]; then
      record FAIL "$name" "$detail"
      return 0
    fi
    detail="$(printf '%s' "$stripped" \
      | grep -aE '^(FAILED|E  +|FATAL)|GATE (FAILED|UNVERIFIABLE|BLOCKED)|assert' \
      | sed -e 's/^E  *//' | cut -c1-160)"
    # A red whose reason matched no pattern above used to record an EMPTY
    # detail -- the reader gets "[FAIL] wire-contract-ledger" and nothing
    # else, and has to re-run the leg by hand to learn why. Second tier: this repo's loud-verdict shape -- a line opening
    # with an ALL-CAPS label followed by "(" or ":". Deliberately NOT a
    # last-non-empty-line fallback: these gates interleave PASSING lines
    # after the failing one, so last-line attributed the red to a green
    # ("engine source is current") -- a wrong reason is worse than none.
    if [ -z "$detail" ]; then
      detail="$(printf '%s' "$stripped" \
        | grep -aE '^[A-Z][A-Z0-9 ]{2,}[(:]' | cut -c1-160)"
      detail="$(first_line "$detail")"
    fi
    [ -n "$detail" ] || detail="(no verdict line matched -- re-run this leg alone to see its output)"
    record FAIL "$name" "$(first_line "$detail")"
  fi
}

# mineru_weights_record RC OUTPUT: the mineru-weights-published leg's verdict from
# `publish-mineru-weights.py --check-published` (F35). Only the script's own codes map:
# 0 PASS; 2 (the network gave no answer) SKIP, so the run ends UNVERIFIED; 1 (the tag or an
# asset is absent: an upload fixes it) and 3 (the tag serves other bytes: an upload never
# overwrites, so a new tag and pins) FAIL with their own remedy; anything else (a crash, a
# failed `uv run`) FAIL as a broken check. Defined above the source-only return so the
# mapping is tested by calling it (tests/test_f35_mineru_publish_script.py).
mineru_weights_record () {
  local rc="$1" out="$2"
  case $rc in
    0) record PASS "mineru-weights-published" "" ;;
    2) record SKIP "mineru-weights-published" "UNVERIFIED: $(first_line "$out")" ;;
    1)
      printf '%s\n' "$out" | sed -e 's/^/      /'
      record FAIL "mineru-weights-published" "weights tag absent: run scripts/publish-mineru-weights.py --stage-dir <dir> --upload (release skill step 8b) under the release's go" ;;
    3)
      printf '%s\n' "$out" | sed -e 's/^/      /'
      record FAIL "mineru-weights-published" "weights tag serves other bytes than the pins: publish a new tag and bump WEIGHTS_ASSET_TAG and the pins (step 8b); never re-upload" ;;
    *)
      printf '%s\n' "$out" | sed -e 's/^/      /'
      record FAIL "mineru-weights-published" "the check itself failed (exit $rc): see its output above" ;;
  esac
}

# Sourced with RELEASE_PREFLIGHT_SOURCE_ONLY=1, the script defines its helpers and
# stops (tests/test_release_preflight_lease_detail.py drives `check` that way).
[ "${RELEASE_PREFLIGHT_SOURCE_ONLY:-}" = 1 ] && [ "${BASH_SOURCE[0]}" != "$0" ] && return 0

# Every leg this script can run, in run order. --only is validated against this list.
KNOWN_LEGS=(wire-contract-ledger ci-evidence-contexts mandatory-pins pin-tests wire-contract-pairing
            wire-ledger-shipped mineru-weights-published ruff-src)
ONLY=()   # the legs --only named; empty means every leg

usage_error () { # message
  printf 'release-preflight: %s\n' "$1" >&2
  printf 'usage: release-preflight.sh [--only <leg>[,<leg>]]\n  known legs: %s\n' "${KNOWN_LEGS[*]}" >&2
  exit 64
}

parse_only () { # the value of --only
  local value="$1" name known found
  [ -n "$value" ] || usage_error "--only needs a leg name"
  local IFS=,
  local -a names=($value)
  unset IFS
  [ "${#names[@]}" -gt 0 ] || usage_error "--only needs a leg name"
  for name in "${names[@]}"; do
    found=0
    for known in "${KNOWN_LEGS[@]}"; do [ "$name" = "$known" ] && found=1; done
    [ "$found" = 1 ] || usage_error "unknown leg '$name' for --only"
    ONLY+=("$name")
  done
}

while [ $# -gt 0 ]; do
  case "$1" in
    --only) [ $# -ge 2 ] || usage_error "--only needs a leg name"; parse_only "$2"; shift 2 ;;
    --only=*) parse_only "${1#--only=}"; shift ;;
    *) usage_error "unknown argument '$1'" ;;
  esac
done

# want LEG: 0 when LEG is to run (every leg without --only, else only the named ones).
want () {
  local leg
  [ "${#ONLY[@]}" -gt 0 ] || return 0
  for leg in "${ONLY[@]}"; do [ "$leg" = "$1" ] && return 0; done
  return 1
}

# Step 0: refresh remote refs. ci-evidence reads origin/main's live branch
# protection and the ledger check reads tags; release.yml checks out with
# fetch-depth:0, so CI sees origin's refs. A tag published since your last
# fetch therefore GREENS locally and REDS AT PUBLISH -- where the tree is
# frozen at the tag and a same-tag re-run reads the identical tree, so the
# remedy is a whole new tag rather than a retry.
git fetch --tags --force --quiet origin 2>/dev/null || echo "  [warn] could not fetch remote refs -- tag/branch checks may be stale"

# The verdict marker (nexus-jh1f2 review r1): a PASS records the HEAD it judged and whether the
# tree was clean, and the battery's --skip-preflight refuses unless that HEAD is the one it is
# about to test on a clean tree. Cleared first, so a red or an interrupted run leaves no pass behind.
# An --only run is a partial verdict and leaves the marker alone (nexus-zzbtl.14).
VERDICT_MARKER=""
if [ "${#ONLY[@]}" -eq 0 ]; then
  VERDICT_MARKER="$(git rev-parse --path-format=absolute --git-path release-preflight-verdict 2>/dev/null || true)"
  [ -z "$VERDICT_MARKER" ] || rm -f "$VERDICT_MARKER"
fi

if [ "${#ONLY[@]}" -gt 0 ]; then echo "== release preflight (only: ${ONLY[*]}) =="; else echo "== release preflight =="; fi

# 1. Merge-blocking on EVERY PR to main -- an unacknowledged ## Unshipped entry
#    blocks the release PR itself, not just the tag.
want wire-contract-ledger && check "wire-contract-ledger"      uv run python scripts/check_engine_release_floor.py --ledger-only
# 2. THE 13.5-MINUTE ONE. Markers disabled so the integration-marked live
#    branch-protection drift test actually RUNS -- under default selection it
#    is deselected and this proves nothing.
#    NX_TEST_T2_SUBSTRATE=none: it needs no engine (40 passed, 0 skipped under none,
#    2026-10-25), so it takes no suite lease and never queues behind another run.
want ci-evidence-contexts && check "ci-evidence-contexts"      env NX_TEST_T2_SUBSTRATE=none uv run pytest tests/scripts/test_check_release_ci_evidence.py -q -m ""

# 3. The GitHub-backed `mandatory_regression_pin` tests (nexus-z0o2p.41), run
#    here under the operator's REAL HOME where gh auth exists. They need `gh`
#    authenticated, so they cannot run under the local-service gate's fenced
#    HOME (which never mirrors ~/.config/gh; see tests/e2e/lib/mandatory_pins.sh
#    for the decision and the reason). They are `integration` marked, so the
#    default selection excludes them too. NX_MANDATORY_PIN_SKIP_BUDGET defaults
#    to 0, so a skipped pin fails the run in conftest's session guard. The count
#    is asserted EXACT before the run: a new pin bumps MANDATORY_PIN_EXPECTED.
#    The suite runs every test under a throwaway HOME, so a `gh` login that
#    lives in the real HOME's config is invisible to `gh auth token` inside
#    pytest; the token is resolved here and handed over in the environment
#    variable the pins read first. It is never printed.
mandatory_pins_run () {
  # shellcheck source=lib/mandatory_pins.sh disable=SC1091
  . tests/e2e/lib/mandatory_pins.sh
  local collected
  if [ -z "${GITHUB_TOKEN:-}" ]; then
    if [ -n "${GH_TOKEN:-}" ]; then
      GITHUB_TOKEN="$GH_TOKEN"
    elif command -v gh >/dev/null 2>&1; then
      GITHUB_TOKEN="$(gh auth token 2>/dev/null || true)"
    fi
    [ -z "${GITHUB_TOKEN:-}" ] || export GITHUB_TOKEN
  fi
  export NX_TEST_T2_SUBSTRATE=none NX_MANDATORY_PIN_SKIP_BUDGET="${NX_MANDATORY_PIN_SKIP_BUDGET:-0}"
  collected="$(uv run pytest -o addopts="" -m "$MANDATORY_PIN_MARK_EXPR" --collect-only -q 2>/dev/null | grep -cE '::' || true)"
  [ "$collected" -eq "$MANDATORY_PIN_EXPECTED" ] \
    || { echo "FATAL: collected $collected mandatory_regression_pin test(s), expected exactly $MANDATORY_PIN_EXPECTED (a new pin must bump MANDATORY_PIN_EXPECTED in tests/e2e/lib/mandatory_pins.sh)"; return 1; }
  uv run pytest -o addopts="" -m "$MANDATORY_PIN_MARK_EXPR" -q -rs --color=no
}
want mandatory-pins && check "mandatory-pins"            mandatory_pins_run

# 4. The pin sweep: the cheap ratchet, ledger, parity and reference-rot checks
#    that are NOT lint-marked. The lint-marked ones run in PR CI's test-lint job
#    (see the header: no lint bucket here).
#    The pin tests that are NOT lint-marked (engine version, release ledgers,
#    PG bundle parity, deadline ordering).
#    NX_TEST_T2_SUBSTRATE=none: none of them needs the engine (120 passed, 0 skipped
#    under none, 2026-10-25), so none takes the suite lease.
#    NX_LEDGER_MODE=block (RDR-258 Phase 4): the plugin ledger is a release gate, so a
#    NX_LEDGER_MODE=report left exported by another session must not turn its findings
#    into a listing here.
want pin-tests && check "pin-tests"                 env NX_TEST_T2_SUBSTRATE=none NX_LEDGER_MODE=block uv run pytest -q -p no:cacheprovider \
                                    tests/test_engine_version.py tests/test_plugin_release_drift_ledger.py \
                                    tests/test_ci_release_ledger_gate.py tests/test_pg_bundle_version_parity.py \
                                    tests/test_embed_deadline_default_ordering.py
want wire-contract-pairing && check "wire-contract-pairing"     uv run python scripts/check_wire_contract_pairing.py

# 5. A release tree (pyproject newer than the newest v* tag) must already have moved every
#    ## Unshipped wire-ledger entry it carries to ## Shipped (release skill Step 4b): the entry
#    goes STALE the moment the v* tag exists and turns develop's -m lint red (7.74.2).
#    NOT-APPLICABLE on any other tree. Exit 2 (tags or ancestry unreadable) is UNVERIFIED,
#    never a pass. Seconds-scale: one tag listing and one ancestry query per Unshipped entry
#    (nexus-mm3u5).
wire_ledger_shipped_leg () {
  local out rc
  out="$(uv run python scripts/check_wire_contract_pairing.py --release-tree 2>&1)"; rc=$?
  case $rc in
    0)
      if [[ "$out" == *NOT-APPLICABLE* ]]; then
        record PASS "wire-ledger-shipped" "NOT-APPLICABLE: not a release tree"
      else
        record PASS "wire-ledger-shipped" ""
      fi ;;
    2)
      record SKIP "wire-ledger-shipped" "UNVERIFIED: $(first_line "$out")" ;;
    *)
      printf '%s\n' "$out" | sed -e 's/^/      /'
      record FAIL "wire-ledger-shipped" "$(first_line "$out")" ;;
  esac
}
want wire-ledger-shipped && wire_ledger_shipped_leg

# 6. The MinerU pipeline weights a fresh install downloads (F35, nexus-7t3w1) live on the immutable
#    release tag mineru-pipeline-ed6b654c. A client cut from a tree whose pinned tag is absent, or
#    serves another MANIFEST.tsv, fails every fresh install (404, exit 75). Read-only: one GET of
#    MANIFEST.tsv and one HEAD per pinned asset, against the public download URL a client uses.
#    Exit 2 (no answer from the network) is UNVERIFIED, never a pass.
mineru_weights_published_leg () {
  local out rc
  out="$(uv run python scripts/publish-mineru-weights.py --check-published 2>&1)"; rc=$?
  mineru_weights_record "$rc" "$out"
}
want mineru-weights-published && mineru_weights_published_leg
want ruff-src && check "ruff-src"                  uv run ruff check src

echo
echo "== preflight summary: $PASS passed, $FAIL failed, $SKIP skipped =="
if [ "$FAIL" -gt 0 ]; then
  echo "PREFLIGHT FAILED -- fix ALL of the above before starting the expensive battery:"
  for r in "${RESULTS[@]}"; do
    [ "${r%%|*}" = "FAIL" ] || continue
    r="${r#FAIL|}"
    printf '  - %s: %s\n' "${r%%|*}" "${r#*|}"
  done
  exit 1
fi
if [ "$SKIP" -gt 0 ]; then
  echo "PREFLIGHT UNVERIFIED -- a dependency was absent; 'could not check' is not 'fine'."
  exit 2
fi
if [ -n "$VERDICT_MARKER" ]; then
  if [ -z "$(git status --porcelain --untracked-files=no 2>/dev/null)" ]; then clean=yes; else clean=no; fi
  printf 'head=%s\nclean=%s\n' "$(git rev-parse HEAD)" "$clean" > "$VERDICT_MARKER"
fi
echo "PREFLIGHT PASSED"
