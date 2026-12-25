#!/usr/bin/env bash
# nexus-nolqs: FRESH-INSTALL MVV — the virgin-journey release gate.
#
# Why this exists (release-process root cause, 2026-07-21): every other E2E
# release gate (rehearsal, era-hop, guided MVV, package-upgrade convergence)
# starts from a POPULATED install and tests the UPGRADE axis; the unit suite
# pins the SQLite opt-out backend; and the fresh-box bugs were silent
# best-effort skips — so an entire defect class (f1itv/e9ru2/kmo9h/r5f3c/
# 9xfx5: lost catalog registrations, divergent local substrates, voyage-env
# mode flips, vacuous pending rungs) shipped through a heavyweight release
# process untouched. This gate is the missing axis: PROVE the full data
# journey on a virgin box with the wheel under test.
#
# Journey: install (wheel or PyPI, see below) -> isolated venv + scrubbed
# env + virgin HOME -> NX_LOCAL init (engine download + portable PG +
# bge-768) -> ladder converged at init -> store put (catalog row asserted,
# manifest warning absent) -> index md (catalog row asserted) -> semantic
# search returns both -> doctor has zero X and zero non-allowlisted
# warnings.
#
# TWO INSTALL LAYERS (nexus-796zn; T2 nexus/shakedown-playbook SS2 S1 GAP):
#   (default)          builds the wheel from THIS checkout and `uv pip
#                       install`s it into an isolated venv. This is the
#                       release-battery layer: "does the tree under test
#                       work end to end." Dependency versions resolve from
#                       whatever `uv.lock`/the wheel's own metadata pins —
#                       it does NOT reproduce a fresh `uv tool install`'s
#                       independent dependency resolution.
#   --published [X.Y.Z] installs the PUBLISHED artifact from PyPI via
#                       `uv tool install conexus[==X.Y.Z]` — the exact
#                       layer that killed nexus-l2ku5 (mcp>=1.0 unbounded
#                       resolved mcp 2.0.0 on fresh uv-tool installs,
#                       killing both MCP servers for 4 days; every OTHER
#                       gate ran pinned to the dev venv's uv.lock and saw
#                       nothing). This is the SHAKEDOWN layer: post-publish
#                       (T1) or ad hoc verification of what PyPI is
#                       actually serving. Omitted version = latest.
#
# Both layers run the SAME journey legs after install; only the install
# (NO COUNT here on purpose: this said "9" while the headings below said
# /10, because nexus-utpuw.19 added a leg and renumbered the headings but
# not this sentence. A tally in prose beside numbered headings is a
# second place for the same fact to live, and it is the copy that rots.)
# step (and the mode-aware bits called out inline) differs. The final
# PASSED line always names which layer ran, so a transcript can never be
# mistaken for the other (a shakedown that silently ran the local-wheel
# layer would be a vacuous S1 leg — see the playbook's honest-recording
# concern).
#
# Self-provisioning (feedback_gates_scripted_not_ambient): everything it
# needs it builds; nothing ambient is trusted. Env is allowlist-scrubbed —
# an exported VOYAGE_API_KEY must NOT reach the journey (the r5f3c lesson).
# --published never touches the live uv tool install: HOME is redirected to
# the sandbox BEFORE `uv tool install` runs, so `uv tool dir` (which is
# purely HOME-derived — see scripts/reinstall-tool.sh's identical pattern)
# resolves entirely inside the sandbox. Failure is always loud: an
# unreachable PyPI, a version that does not exist, or a resolver failure
# hard-fails with a named cause — there is no skip-pass path (a skip-pass
# here would be vacuous exactly where nexus-l2ku5 lived).
#
# Cost: ~2-4 min warm (engine binary + PG bundle + bge ONNX are cached under
# the sandbox only for the run; cold downloads dominate the first run).
# --published re-resolves the full dependency set from PyPI every run (no
# ambient uv cache is trusted either) and so is typically slower than the
# default layer.
#
# Usage: tests/e2e/fresh-install-mvv.sh [--published [VERSION]]
#   (no args)          install the LOCAL wheel built from this checkout
#                       (release-battery layer, default)
#   --published        install the LATEST published conexus from PyPI
#   --published X.Y.Z  install that EXACT published version from PyPI
#   --self-test        run the pure-function unit checks (nexus-1ktd5 items
#                       A/B/C) against synthetic fixtures only — no wheel
#                       build, no venv, no engine, no network. Safe anywhere.
#
# Legs 9 and 9b (nexus-2k66t.4.9, Sam 2026-10-23: install everything by default): leg 9
# builds a GENERATION the way both one-line installers and the plugin's setup do, with the
# `pdf` extra (so the probe's pdf branches run: the opencv lock witness, the pdftext/pypdfium2
# bound on the generation, the receipt's extras). Leg 9b builds the SLIM generation (a bare
# `uv tool install conexus`, the .mcpb bundle, `--slim`) in its own virgin home. Set
# NX_MVV_SKIP_SLIM_LEG=1 to skip 9b; the run then says so. Legs 1-8 install the checkout's
# wheel bare (the venv layer), which is slim by design and is what leg 8c asserts.
#
# Leg 8c (always-on, every mode, independent of the formula-PDF check): a
# fresh resolve's own pdftext/pypdfium2 versions are asserted below the
# GH #1533 bound directly against $PROBE_PYTHON -- no model weights, so
# it costs nothing to run by default and closes the gap the pre-tag
# battery's dev-venv-only lint (tests/test_install_source_wiring_pins.py)
# cannot: that lint proves the LOCAL checkout's uv.lock is bounded, not
# that a fresh --published resolve actually landed there.
#
# The formula-PDF check (both modes since F34, nexus-7t3w1: the local mode runs it on the
# candidate wheel before the tag, --published on the published bytes after it; nexus-gqrg0 /
# GH #1533; default-on since nexus-tr1rj.20, RDR-237): indexes tests/fixtures/bft-to-smr.pdf
# through the real MinerU path in the virgin HOME with an empty model cache, asserts the index
# fetched MinerU's pipeline weights as its own step first (F34), BEFORE
# leg 9 replaces the uv-tool shim with a generation, and asserts the ADDED chunk's
# extraction_method is literally mineru (the nexus-jy4hd chunk-id-set-diff shape,
# not a LaTeX-content grep). It pays a MinerU pipeline model download (~2-3 GB).
# Every PDF goes to MinerU now, and PR CI carries no MinerU end-to-end check, so
# this is the release's one: the release skill's Step 11c post-publish invocation
# runs it. A skip needs a recorded reason: NX_MVV_FORMULA_PDF_CHECK=0 together with
# NX_MVV_FORMULA_PDF_SKIP_REASON='<why>', else the script refuses (exit 2) before
# it does anything; the summary block above the PASSED sentinel names the
# skip and its reason. On the local-wheel layer the check does not apply (nothing
# is published), so neither variable is read there.
# Exit 0 == FRESH-INSTALL MVV PASSED (the literal sentinel on the last line).
set -euo pipefail

# One interpreter >= 3.10, resolved once, before anything (the --self-test arm below calls
# helpers that run it); never a bare python3 (nexus-u67ow).
# shellcheck source=lib/python.sh disable=SC1091
source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/lib/python.sh"
# shellcheck source=lib/engine_draft.sh disable=SC1091
source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/lib/engine_draft.sh"
e2e_python_resolve || exit 2

# ── pure helper functions (exercised directly by --self-test) ──────────────
# House precedent: a since-deleted memory gate extracted pure
# functions + a --self-test arm for exactly this reason (nexus-1ktd5
# MANDATORY ACCEPTANCE CRITERION) — a full sandboxed run of THIS script
# costs minutes (wheel build, engine download, PG bundle) and --published
# additionally hits the real network/PyPI, so RED/GREEN demonstrations of
# an assertion's logic run here against synthetic fixtures instead of a
# live end-to-end run.

# Extract `version = "X.Y.Z"` from a pyproject.toml-shaped file. Echoes the
# bare version string, or empty if no `version =` line is found (missing
# file included — read failure is not an error here, just "unknown").
_pyproject_version() {
    local file="$1"
    [ -r "$file" ] || return 0
    grep -m1 -E '^version[[:space:]]*=' "$file" 2>/dev/null \
        | sed -E 's/^version[[:space:]]*=[[:space:]]*"([^"]*)".*/\1/'
}

# nexus-1ktd5 item A: decide whether an installed conexus version matches
# what was EXPECTED (an explicit --published X.Y.Z, or this checkout's own
# pyproject.toml version when no version was given — the shakedown-layer
# contract: confirm PyPI actually served what was just tagged, not a stale
# index cache entry or an unrelated version). Pure — echoes "PASS|<msg>" or
# "FAIL|<msg>", touches neither filesystem nor network.
_version_check_verdict() {
    local expected="$1" installed="$2" source="$3"
    if [ -z "$expected" ]; then
        echo "FAIL|could not determine an expected version (source: $source) — cannot verify what PyPI actually served"
        return
    fi
    if [ -z "$installed" ]; then
        echo "FAIL|could not determine the installed version — cannot verify it against expected $expected (source: $source)"
        return
    fi
    if [ "$expected" != "$installed" ]; then
        echo "FAIL|PyPI served $installed but expected $expected (source: $source) — index mismatch, stale cache, or resolver bug; the run must not pass silently on a different artifact than intended"
        return
    fi
    echo "PASS|confirmed installed version $installed matches expected $expected (source: $source)"
}

# nexus-1ktd5 item B: does *log* carry the discriminating evidence that the
# MARKDOWN doc's own search leg matched -- not just any "fresh-mvv"
# substring, which the store-put doc's output ALSO satisfies (title
# "fresh-mvv-sentinel"). "fresh-mvv-markdown-note" is the markdown file's
# stem, embedded in its source_path (formatters.py format_plain's
# source_path:line:content rendering for file-backed results) and absent
# from the store-put doc's title/content -- a disjoint, leg-specific
# literal. Extracted so --self-test exercises the SAME logic the runtime
# leg calls, not a parallel copy of it.
_search_log_confirms_markdown_leg() {
    grep -q "fresh-mvv-markdown-note" "$1"
}

# nexus-1ktd5 item C: real non-vacuity check for a journey leg's log file.
# `test -s` alone (the prior check) proves only that SOME bytes were
# written — a log holding nothing but an uncaught traceback (e.g. a
# background-thread exception that never propagates a nonzero exit)
# satisfies `-s` and adds no evidence beyond what each leg's own content
# assertion already checks elsewhere in this script. This adds the one
# thing `-s` cannot: no unhandled Python traceback anywhere in the leg's
# own log. Echoes "OK" or "FAIL|<reason>".
_leg_log_is_substantive() {
    local f="$1"
    if [ ! -s "$f" ]; then
        echo "FAIL|empty — a journey leg silently skipped"
        return
    fi
    if grep -q "Traceback (most recent call last)" "$f" 2>/dev/null; then
        echo "FAIL|contains an uncaught Python traceback — the leg's own log is non-empty but that is not evidence it worked (nexus-1ktd5 item C)"
        return
    fi
    echo "OK"
}

# nexus-gqrg0 round 2 (GH #1533): the formula-PDF identity verdict helpers
# below were DUPLICATED from a since-deleted sandbox gate's nexus-jy4hd
# shape rather than sourced -- that gate was an executable script
# with its own unconditional `case "$MODE" in ... esac` dispatch at the
# bottom, not a library; `source`ing it here would have run THAT dispatch
# inside this script's own shell and aborted the journey.
# F34 (nexus-7t3w1): the first index on a virgin HOME must fetch MinerU's pipeline weights as its own
# step, before any page budget starts, and finish it. F35: from nexus's own release assets, never from
# Hugging Face. stdin: that index's log -> "OK" or "FAIL|<cause>".
# The lines are nx's own (src/nexus/mineru_weights.py); a page that timed out while MinerU
# downloaded (the defect) shows as mineru_server_timeout, which also fails.
_f34_weights_fetch_verdict() {
    local log
    log="$(cat)"
    if ! grep -q "MinerU's pipeline weights are not on this machine yet. Fetching them now" <<<"$log"; then
        echo "FAIL|the first MinerU index on a virgin HOME did not fetch the pipeline weights as its own step"
    elif ! grep -q "MinerU pipeline weights are ready." <<<"$log"; then
        echo "FAIL|the MinerU weight fetch began but never reported ready"
    elif ! grep -q "fetched from nexus asset" <<<"$log"; then
        echo "FAIL|the MinerU weights were not fetched from the nexus release asset (no 'fetched from nexus asset' line)"
    elif grep -qi "huggingface[.]co" <<<"$log"; then
        echo "FAIL|the first MinerU index contacted huggingface.co; the weights must come from the nexus asset only"
    elif grep -q "mineru_server_timeout" <<<"$log"; then
        echo "FAIL|a MinerU page timed out (mineru_server_timeout) after the weight fetch"
    else
        echo "OK"
    fi
}

# F35 (nexus-7t3w1): `python -u -m http.server 0` prints "Serving HTTP on 127.0.0.1 port N ..." once it is
# listening. stdin: that output -> the port number, or nothing.
_http_server_port() {
    sed -n '/Serving HTTP on/{s/.*port \([0-9][0-9]*\).*/\1/p;q;}'
}

# F35 (nexus-7t3w1): the nexus-owned mineru.json every MinerU child of this journey was pointed at must exist
# and name the nexus weights root as models-dir.pipeline. stdin: that file's text; $1: the expected root
# -> "OK" or "FAIL|<cause>".
_f35_mineru_json_verdict() {
    "$E2E_PYTHON" -c '
import json, sys
expected = sys.argv[1]
text = sys.stdin.read()
try:
    config = json.loads(text)
except ValueError as exc:
    print("FAIL|the nexus mineru.json is not JSON: %s" % exc)
    raise SystemExit(0)
pipeline = (config.get("models-dir") or {}).get("pipeline") if isinstance(config, dict) else None
if pipeline != expected:
    print("FAIL|the nexus mineru.json names models-dir.pipeline=%r, expected the nexus root %r" % (pipeline, expected))
else:
    print("OK")
' "$1"
}

_mineru_doctor_verdict() {
    # stdin: `nx doctor --check-mineru` output → "OK" or "FAIL|<cause>"
    "$E2E_PYTHON" -c '
import sys
out = sys.stdin.read()
lines = [l for l in out.splitlines() if "MinerU" in l]
if not lines:
    print("FAIL|doctor output carries no MinerU line at all — the probe ran nothing")
    raise SystemExit(0)
bad = [l.strip() for l in lines if "✗" in l]
if bad:
    print("FAIL|" + "; ".join(bad)[:300])
else:
    print("OK")
'
}

_new_chunk_ids() {
    # $1 = file of before-ids, $2 = file of after-ids -> new ids, one/line
    comm -13 <(sort -u "$1") <(sort -u "$2")
}

_extractor_identity_verdict() {
    # stdin: `nx store get <chunk-id>` output → "OK" or "FAIL|<cause>"
    "$E2E_PYTHON" -c '
import sys
out = sys.stdin.read()
for line in out.splitlines():
    if line.startswith("Extractor:"):
        method = line.split(":", 1)[1].strip()
        if method == "mineru":
            print("OK")
        else:
            print(f"FAIL|indexed chunk carries extraction_method={method!r}, not mineru — the step exercised a DIFFERENT extractor than the one it claims to gate")
        raise SystemExit(0)
print("FAIL|no Extractor field on the indexed chunk — extraction_method missing, identity unproven")
'
}

_self_test() {
    local failures=0 t
    t="$(mktemp -d "${TMPDIR:-/tmp}/fresh-install-mvv-selftest-XXXXXX")"
    trap 'rm -rf "$t"' RETURN

    _assert_eq() {
        if [ "$2" = "$3" ]; then
            echo "  PASS $1"
        else
            echo "  FAIL $1 -- expected [$3] got [$2]"
            failures=$((failures + 1))
        fi
    }
    _assert_prefix() {
        case "$2" in
            "$3"*) echo "  PASS $1" ;;
            *) echo "  FAIL $1 -- expected prefix [$3] got [$2]"; failures=$((failures + 1)) ;;
        esac
    }

    echo "== self-test: _pyproject_version =="
    printf '[project]\nname = "conexus"\nversion = "7.10.0"\ndescription = "x"\n' > "$t/pyproject.toml"
    _assert_eq "reads a normal version line" "$(_pyproject_version "$t/pyproject.toml")" "7.10.0"
    printf '[project]\nname = "conexus"\n' > "$t/no-version.toml"
    _assert_eq "no version line -> empty" "$(_pyproject_version "$t/no-version.toml")" ""
    _assert_eq "missing file -> empty, not an error" "$(_pyproject_version "$t/does-not-exist.toml")" ""

    echo "== self-test: _version_check_verdict (item A -- RED/GREEN) =="
    # RED: the exact break item A describes -- PyPI served a DIFFERENT
    # version than expected. Must FAIL and name both versions.
    _assert_prefix "RED: served != expected -> FAIL naming both versions" \
        "$(_version_check_verdict "7.10.0" "7.9.0" "explicit --published arg")" "FAIL|PyPI served 7.9.0 but expected 7.10.0"
    # GREEN: repaired -- served == expected.
    _assert_prefix "GREEN: served == expected -> PASS" \
        "$(_version_check_verdict "7.10.0" "7.10.0" "explicit --published arg")" "PASS|"
    _assert_prefix "no expected version resolvable -> FAIL, not a silent pass" \
        "$(_version_check_verdict "" "7.10.0" "this checkout's pyproject.toml")" "FAIL|could not determine an expected version"

    echo "== self-test: item B -- markdown-search literal must not cross-satisfy the store-put doc (RED/GREEN) =="
    # Synthetic fixtures standing in for the two 'nx search' output shapes:
    # the store-put doc's own output (title-style, no source_path -- see
    # formatters.py format_plain) and the indexed-markdown doc's output
    # (source_path-style, filename embedded in the path column).
    printf '[0.1234] fresh-mvv-sentinel\n  fresh-mvv-sentinel: portable pgvector never ships the builder ISA\n' > "$t/store-doc-search-output.log"
    printf '/tmp/xxx/fresh-mvv-markdown-note.md:1:The era-32 wire re-id recomputes during re-embed, and fresh boxes register markdown in the service catalog.\n' > "$t/markdown-doc-search-output.log"
    # RED: the OLD weak literal "fresh-mvv" is satisfied by BOTH fixtures --
    # a search leg using it cannot prove it searched the markdown doc's OWN
    # indexing path, since the store-put doc's output also contains it.
    # (Exercised directly, not via the shared function -- this documents
    # the bug the fix replaced; the GREEN checks below exercise the REAL
    # runtime function.)
    if grep -q "fresh-mvv" "$t/store-doc-search-output.log" && grep -q "fresh-mvv" "$t/markdown-doc-search-output.log"; then
        echo "  PASS RED: old literal 'fresh-mvv' cross-satisfies both fixtures (the bug)"
    else
        echo "  FAIL RED: expected the old literal to cross-satisfy both fixtures"
        failures=$((failures + 1))
    fi
    # GREEN: the REAL runtime function (_search_log_confirms_markdown_leg,
    # the same one the 7/9 leg calls) matches ONLY the markdown doc's own
    # output, never the store-put doc's.
    if _search_log_confirms_markdown_leg "$t/markdown-doc-search-output.log"; then
        echo "  PASS GREEN: runtime function matches the markdown doc's own output"
    else
        echo "  FAIL GREEN: runtime function did not match the markdown doc's own output"
        failures=$((failures + 1))
    fi
    if _search_log_confirms_markdown_leg "$t/store-doc-search-output.log"; then
        echo "  FAIL GREEN: runtime function spuriously matches the store-put doc's output too -- not disjoint"
        failures=$((failures + 1))
    else
        echo "  PASS GREEN: runtime function does NOT match the store-put doc's output (disjoint)"
    fi

    echo "== self-test: _leg_log_is_substantive (item C -- RED/GREEN) =="
    printf '' > "$t/empty.log"
    _assert_prefix "empty log -> FAIL" "$(_leg_log_is_substantive "$t/empty.log")" "FAIL|empty"
    printf 'Traceback (most recent call last):\n  File "x.py", line 1, in <module>\nRuntimeError: boom\n' > "$t/traceback-only.log"
    # RED: the OLD check (`test -s`) treats this as fine (non-empty) even
    # though the leg crashed -- this is the exact "-s only" vacuity item C
    # describes. Demonstrate that directly.
    if [ -s "$t/traceback-only.log" ]; then
        echo "  PASS RED: old '-s only' check would treat a traceback-only log as fine (the bug)"
    else
        echo "  FAIL RED: expected the traceback fixture to be non-empty"
        failures=$((failures + 1))
    fi
    _assert_prefix "GREEN: new check FAILs a traceback-only log naming the real cause" \
        "$(_leg_log_is_substantive "$t/traceback-only.log")" "FAIL|contains an uncaught Python traceback"
    printf 'Stored: %s\n' "$(printf 'a%.0s' $(seq 1 64))" > "$t/real-content.log"
    _assert_eq "GREEN: a real, traceback-free log -> OK" "$(_leg_log_is_substantive "$t/real-content.log")" "OK"

    echo "== self-test: _mineru_doctor_verdict (nexus-gqrg0 round 2, duplicated from a since-deleted sandbox gate) =="
    out=$(printf '✓ MinerU import\n✓ MinerU parse: parsed a synthesized one-page probe PDF\n' | _mineru_doctor_verdict)
    _assert_eq "passing doctor output -> OK" "$out" "OK"
    out=$(printf '✓ MinerU import\n✗ MinerU parse: TypeError: '"'"'PageChars'"'"' object is not iterable\n' | _mineru_doctor_verdict)
    _assert_prefix "RED: real-parse PageChars TypeError -> FAIL naming it" "$out" "FAIL|"
    out=$(printf 'unrelated doctor chatter\n' | _mineru_doctor_verdict)
    _assert_prefix "RED: no MinerU line at all -> FAIL, never a silent pass" "$out" "FAIL|doctor output carries no MinerU line"

    echo "== self-test: _f34_weights_fetch_verdict (F34, nexus-7t3w1) =="
    _f34_fetch="nx: MinerU's pipeline weights are not on this machine yet. Fetching them now, before any page is parsed"
    _f35_asset="nx:   fetched from nexus asset: Layout__PP-DocLayoutV2__model.safetensors (214.8 MB)"
    out=$(printf '%s\n%s\nnx: MinerU pipeline weights are ready.\nIndexed 12 chunks\n' "$_f34_fetch" "$_f35_asset" | _f34_weights_fetch_verdict)
    _assert_eq "fetch step ran from the nexus asset and finished -> OK" "$out" "OK"
    out=$(printf 'Indexed 12 chunks\n' | _f34_weights_fetch_verdict)
    _assert_prefix "RED: no fetch step on a virgin HOME (the F34 fix reverted) -> FAIL" "$out" "FAIL|the first MinerU index on a virgin HOME did not fetch"
    out=$(printf '%s\n%s\n' "$_f34_fetch" "$_f35_asset" | _f34_weights_fetch_verdict)
    _assert_prefix "RED: fetch began, never ready -> FAIL" "$out" "FAIL|the MinerU weight fetch began but never reported ready"
    out=$(printf '%s\nnx:   pp_doclayout_v2\nnx: MinerU pipeline weights are ready.\n' "$_f34_fetch" | _f34_weights_fetch_verdict)
    _assert_prefix "RED: fetched, but not from the nexus asset (the F34 Hugging Face path) -> FAIL" "$out" "FAIL|the MinerU weights were not fetched from the nexus release asset"
    out=$(printf '%s\n%s\nGET https://huggingface.co/opendatalab/PDF-Extract-Kit-1.0/resolve/main/x\nnx: MinerU pipeline weights are ready.\n' "$_f34_fetch" "$_f35_asset" | _f34_weights_fetch_verdict)
    _assert_prefix "RED: huggingface.co contacted -> FAIL" "$out" "FAIL|the first MinerU index contacted huggingface.co"
    out=$(printf '%s\n%s\nnx: MinerU pipeline weights are ready.\nmineru_server_timeout pages=1\n' "$_f34_fetch" "$_f35_asset" | _f34_weights_fetch_verdict)
    _assert_prefix "RED: a page still timed out -> FAIL" "$out" "FAIL|a MinerU page timed out"

    echo "== self-test: _f35_mineru_json_verdict (F35, nexus-7t3w1) =="
    out=$(printf '{"models-dir": {"pipeline": "/h/.cache/nexus/mineru/pipeline-ed6b654c"}}' | _f35_mineru_json_verdict "/h/.cache/nexus/mineru/pipeline-ed6b654c")
    _assert_eq "mineru.json names the nexus root -> OK" "$out" "OK"
    out=$(printf '{"models-dir": {"pipeline": "/elsewhere"}}' | _f35_mineru_json_verdict "/h/.cache/nexus/mineru/pipeline-ed6b654c")
    _assert_prefix "RED: mineru.json names another root -> FAIL" "$out" "FAIL|the nexus mineru.json names models-dir.pipeline="
    out=$(printf '{}' | _f35_mineru_json_verdict "/h/root")
    _assert_prefix "RED: no models-dir at all -> FAIL" "$out" "FAIL|the nexus mineru.json names models-dir.pipeline=None"
    out=$(printf 'not json' | _f35_mineru_json_verdict "/h/root")
    _assert_prefix "RED: not JSON -> FAIL" "$out" "FAIL|the nexus mineru.json is not JSON"

    echo "== self-test: _http_server_port (F35, nexus-7t3w1) =="
    out=$(printf 'Serving HTTP on 127.0.0.1 port 51234 (http://127.0.0.1:51234/) ...\n' | _http_server_port)
    _assert_eq "the served port is read from http.server's banner" "$out" "51234"
    out=$(printf 'Traceback (most recent call last):\n' | _http_server_port)
    _assert_eq "RED: no banner -> no port" "$out" ""

    echo "== self-test: _new_chunk_ids + _extractor_identity_verdict (nexus-gqrg0 round 2) =="
    printf '%s\n' "$(printf '0a%.0s' $(seq 32))" > "$t/before-ids"
    printf '%s\n%s\n' "$(printf '0a%.0s' $(seq 32))" "$(printf 'ff%.0s' $(seq 32))" > "$t/after-ids"
    new_id="$(_new_chunk_ids "$t/before-ids" "$t/after-ids")"
    _assert_eq "set diff isolates only the step-added chunk" "$new_id" "$(printf 'ff%.0s' $(seq 32))"
    out=$(printf 'ID: abc\nExtractor:  mineru\n' | _extractor_identity_verdict)
    _assert_eq "mineru-extracted chunk -> OK" "$out" "OK"
    out=$(printf 'ID: abc\nExtractor:  pymupdf_normalized\n' | _extractor_identity_verdict)
    _assert_prefix "RED: silent substitution (pymupdf_normalized) -> FAIL naming it" "$out" "FAIL|indexed chunk carries extraction_method='pymupdf_normalized'"

    echo "== self-test: bash -n on this script itself =="
    if bash -n "${BASH_SOURCE[0]}"; then
        echo "  PASS bash -n clean"
    else
        echo "  FAIL bash -n reported a syntax error"
        failures=$((failures + 1))
    fi

    echo
    if [ "$failures" -eq 0 ]; then
        echo "SELF-TEST PASSED -- nexus-1ktd5 items A/B/C verified against synthetic fixtures (no wheel build, no venv, no engine, no network)"
        return 0
    else
        echo "SELF-TEST FAILED -- $failures check(s)"
        return 1
    fi
}

PUBLISHED_MODE=0
PUBLISHED_VERSION=""
SELF_TEST=0
while [ $# -gt 0 ]; do
    case "$1" in
        --published)
            PUBLISHED_MODE=1
            shift
            if [ $# -gt 0 ] && [[ "$1" != -* ]]; then
                PUBLISHED_VERSION="$1"
                shift
            fi
            ;;
        --self-test)
            SELF_TEST=1
            shift
            ;;
        -h|--help)
            echo "Usage: $0 [--published [VERSION]] [--self-test]"
            echo "  (no args)          install the LOCAL wheel built from this checkout (default)"
            echo "  --published        install the latest PUBLISHED conexus from PyPI"
            echo "  --published X.Y.Z  install that exact PUBLISHED version from PyPI"
            echo "  --self-test        run the pure-function unit checks (nexus-1ktd5 items"
            echo "                     A/B/C) against synthetic fixtures only -- no wheel"
            echo "                     build, no venv, no engine, no network. Safe anywhere."
            exit 0
            ;;
        *)
            echo "unknown argument: $1" >&2
            exit 2
            ;;
    esac
done

if [ "$SELF_TEST" = 1 ]; then
    _self_test
    exit $?
fi

# Gate-only opt-in (emergency patch release): NX_ENGINE_FROM_DRAFT + NX_ENGINE_DRAFT_DIR, see lib/engine_draft.sh.
engine_draft_check || exit 2
if [ -n "${NX_ENGINE_FROM_DRAFT:-}" ] && [ "$PUBLISHED_MODE" = 1 ]; then
    echo "--published installs the PUBLISHED artifact: NX_ENGINE_FROM_DRAFT does not apply to it" >&2
    exit 2
fi

# nexus-tr1rj.20: the formula-PDF check is default-on. FORMULA_PDF_CHECK_ON is the one switch
# every later site reads (1 = run it). Turning it off takes NX_MVV_FORMULA_PDF_CHECK=0 AND a
# non-empty NX_MVV_FORMULA_PDF_SKIP_REASON; a skip with no reason is refused here, before any
# work, so it can never be a silent pass. F34 (nexus-7t3w1; Sam 2026-11-21, T2
# nexus/sam-ruling-855-go-2026-11-21): it runs in BOTH modes. Until then it ran with
# --published only, so the pre-tag battery's mvv leg (local wheel) never parsed a PDF through
# MinerU, and a first-run MinerU defect shipped; the local mode now runs the same block on the
# candidate wheel, in the virgin HOME with an empty model cache, before the tag.
FORMULA_PDF_CHECK_ON=0
if [ "$PUBLISHED_MODE" = 1 ]; then
    FORMULA_PDF_LAYER="published bytes, uv-tool layer"
else
    FORMULA_PDF_LAYER="candidate wheel, local layer"
fi
if [ "${NX_MVV_FORMULA_PDF_CHECK:-1}" = "0" ]; then
    if [ -z "${NX_MVV_FORMULA_PDF_SKIP_REASON:-}" ]; then
        echo "refusing to skip the formula-PDF check without a reason: set NX_MVV_FORMULA_PDF_SKIP_REASON='<why>' alongside NX_MVV_FORMULA_PDF_CHECK=0 (nexus-tr1rj.20). It is the release's only end-to-end MinerU check." >&2
        exit 2
    fi
    FORMULA_PDF_STATUS="SKIPPED (reason: $NX_MVV_FORMULA_PDF_SKIP_REASON)"
else
    FORMULA_PDF_CHECK_ON=1
    # "ran" is set at the summary, from FORMULA_PDF_CHECK_RAN, so it names what happened.
    FORMULA_PDF_STATUS="did not run (check on, block not reached)"
fi

if [ "$PUBLISHED_MODE" = 1 ]; then
    # nexus-2k66t.4.2: a plain `conexus` is SLIM (MinerU, torch,
    # torchvision and pdftext are the on-demand `pdf` extra). The formula-PDF
    # check parses a real PDF through MinerU on THIS uv-tool layer, which an
    # on-demand install cannot reach (it builds a generation), so that run
    # installs the extra up front (the default; a skip with a reason stays slim).
    _PKG_EXTRAS=""
    [ "$FORMULA_PDF_CHECK_ON" = "1" ] && _PKG_EXTRAS="[pdf]"
    # PKG_BASE_SPEC: the same pin without the extra, for the overrides fetch.
    if [ -n "$PUBLISHED_VERSION" ]; then
        PKG_SPEC="conexus${_PKG_EXTRAS}==$PUBLISHED_VERSION"
        PKG_BASE_SPEC="conexus==$PUBLISHED_VERSION"
    else
        PKG_SPEC="conexus${_PKG_EXTRAS}"
        PKG_BASE_SPEC="conexus"
    fi
    echo "================================================================"
    echo " FRESH-INSTALL MVV — PUBLISHED artifact (uv-tool resolution layer)"
    echo " installing: $PKG_SPEC  (from PyPI, NOT this checkout)"
    echo "================================================================"
else
    echo "================================================================"
    echo " FRESH-INSTALL MVV — LOCAL WHEEL (release-battery layer, default)"
    echo "================================================================"
fi

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
engine_draft_check_pin "$REPO_ROOT" "$E2E_PYTHON" || exit 2
# nexus-0tqr7: the bulky work tree (venv, wheel, model cache, PG cluster:
# ~2.5 GB) goes under the operator's TMPDIR, not a hardcoded /tmp (hellmini
# points TMPDIR at /Volumes/Bulk to keep this off the internal SSD). A
# trailing slash is stripped so a macOS-style TMPDIR=/var/folders/.../T/ does
# not yield a // path.
#
# UNIX-SOCKET PATH LIMIT (macOS caps sun_path at 104 bytes): this journey
# creates NO unix socket, so no short socket-only dir is needed. The bundled
# Postgres runs TCP-only: _configure_cluster (src/nexus/db/pg_managed_conf/__init__.py)
# writes unix_socket_directories = '' and _pg_ctl_start passes no -k, and the
# engine service speaks HTTP over 127.0.0.1. The only would-be socket path,
# $HOME_DIR/.config/nexus/postgres/.s.PGSQL.<port>, is never opened. Its
# length for a 60-char TMPDIR is 120 bytes (60 + /fresh-mvv-XXXXXX 17 +
# /home 5 + /.config/nexus/postgres 23 + /.s.PGSQL.54321 15), over the limit,
# which is why the no-socket property is pinned by
# tests/test_fresh_install_mvv_tmpdir.py. Were a socket ever added, it must
# live in its own short dir (not under $WORK).
MVV_TMP="${TMPDIR:-/tmp}"
MVV_TMP="${MVV_TMP%/}"
WORK="$(mktemp -d "$MVV_TMP/fresh-mvv-XXXXXX")"
HOME_DIR="$WORK/home"
VENV="$WORK/venv"
LOGS="$WORK/logs"
mkdir -p "$HOME_DIR" "$LOGS"

# BIN_DIR: directory holding the installed `nx` / `nx-mcp` / `nx-mcp-catalog`
# console scripts (used by _nx()'s PATH and the MCP-handshake leg).
# PROBE_PYTHON: the interpreter of the venv the journey actually installed
# into (used for sysconfig/dist-info introspection). Both are mode-dependent
# and set once the install step completes.
BIN_DIR=""
PROBE_PYTHON=""
# nexus-tt5vm: the propagation wait's own elapsed-time data point (Sam's
# goal -- every release that hits it contributes to a distribution), set
# ONLY when --published mode's propagation branch actually ran (leg 1's, or
# leg 9's generation-install wait, which is added to it; nexus-qfeez). Declared
# here (empty) so `set -u` never trips referencing it from the final
# verdict line in a mode/run that never touched it.
PROPAGATION_WAIT_S=""

# Optional download cache (CI cost discipline): seed the virgin HOME's
# ~/.cache/nexus (the 416MB bge ONNX) from FRESH_MVV_CACHE and save it back
# on success. The engine binary + PG bundle are still downloaded + verified
# fresh every run (that verification IS part of the journey under test).
if [ -n "${FRESH_MVV_CACHE:-}" ] && [ -d "$FRESH_MVV_CACHE/nexus" ]; then
    mkdir -p "$HOME_DIR/.cache"
    cp -R "$FRESH_MVV_CACHE/nexus" "$HOME_DIR/.cache/nexus"
    echo "  (seeded model cache from $FRESH_MVV_CACHE)"
fi

GATE_OK=0
_fail() { echo "FRESH-INSTALL MVV FAILED: $*" >&2; exit 1; }

# F35 (nexus-7t3w1): the local mode's asset server (the formula-PDF block starts it) and the base URL the nx
# children fetch the MinerU weights from. Empty in --published mode, where the real release tag is used.
MINERU_ASSET_SERVER_PID=""
MINERU_WEIGHTS_BASE_URL=""

cleanup() {
    if [ -n "$MINERU_ASSET_SERVER_PID" ]; then
        kill "$MINERU_ASSET_SERVER_PID" >/dev/null 2>&1 || true
    fi
    # Stop the sandbox service + PG so nothing leaks past the gate.
    if [ -n "$BIN_DIR" ] && [ -x "$BIN_DIR/nx" ]; then
        # The aspect worker an nx call spawned outlives the service by design
        # (nexus-wl9pk): stop it by its lease in the sandbox config dir first. The
        # installed nx may predate the verb (--published installs the previous
        # release), so the CHECKOUT's nx stops it: the verb reads the lease and
        # signals by pid, which also reaches a worker the older nx spawned.
        ( cd "$REPO_ROOT" && env HOME="$HOME_DIR" NEXUS_CONFIG_DIR="$HOME_DIR/.config/nexus" NX_NO_TELEMETRY=1 \
            uv run --no-sync nx daemon aspect-worker stop --config-dir "$HOME_DIR/.config/nexus" ) >/dev/null 2>&1 || true
        _nx daemon service stop --with-pg >/dev/null 2>&1 || true
    fi
    if [ "$GATE_OK" != 1 ]; then
        if [ "${FRESH_MVV_KEEP_WORK:-0}" = 1 ]; then
            # Debug knob: keep the whole multi-GB tree for post-mortem.
            echo "FAILURE EVIDENCE PRESERVED: $LOGS (home: $HOME_DIR)" >&2
            return 0
        fi
        # nexus-0tqr7: a failed run used to strand the whole ~2.5 GB tree.
        # Keep only the small evidence: the script's own per-leg logs PLUS the
        # service-side root causes that live under the sandbox HOME (engine
        # logs, hs_err, the PG log). config.yml, credentials and tokens are
        # never copied. The tree itself is removed.
        local evidence="$MVV_TMP/${WORK##*/}-logs" kept="" cfg="$HOME_DIR/.config/nexus"
        if [ -d "$LOGS" ] && cp -R "$LOGS" "$evidence" 2>/dev/null; then
            kept="legs"
            if [ -d "$cfg/logs" ] && cp -R "$cfg/logs" "$evidence/engine-logs" 2>/dev/null; then
                kept="$kept engine-logs"
            fi
            if [ -f "$cfg/postgres/pg.log" ] && cp "$cfg/postgres/pg.log" "$evidence/pg.log" 2>/dev/null; then
                kept="$kept pg.log"
            fi
            if [ -f "$cfg/postgres/pg_ctl.out" ] && cp "$cfg/postgres/pg_ctl.out" "$evidence/pg_ctl.out" 2>/dev/null; then
                kept="$kept pg_ctl.out"
            fi
            echo "FAILURE EVIDENCE PRESERVED: $evidence (kept: $kept; work tree removed; FRESH_MVV_KEEP_WORK=1 keeps it)" >&2
        else
            echo "FAILURE: no logs could be preserved (work tree removed; FRESH_MVV_KEEP_WORK=1 keeps it)" >&2
        fi
    fi
    # The service stop above is unverified (|| true). A postmaster still
    # running over a deleted datadir holds a SysV shm segment for good, so
    # reap any under our WORK before the rm, as release-battery.sh does:
    # INT (fast shutdown), a short wait, then KILL. Matches only -D under
    # $WORK, so a peer's cluster is never touched.
    local pids
    pids="$(pgrep -f "postgres -D $WORK" 2>/dev/null || true)"
    if [ -n "$pids" ]; then
        # shellcheck disable=SC2086
        kill -INT $pids 2>/dev/null || true
        sleep 2
        pids="$(pgrep -f "postgres -D $WORK" 2>/dev/null || true)"
        # shellcheck disable=SC2086
        [ -n "$pids" ] && kill -KILL $pids 2>/dev/null || true
        sleep 1
        pids="$(pgrep -f "postgres -D $WORK" 2>/dev/null || true)"
    fi
    if [ -n "$pids" ]; then
        echo "WORK KEPT: $WORK (a postmaster under it survived INT and KILL; removing the tree would orphan it)" >&2
        return 0
    fi
    rm -rf "$WORK" || true
}
trap cleanup EXIT
# A signal must run the EXIT trap too, or an interrupted run strands $WORK.
# Bash defers a trapped signal until the current FOREGROUND child exits, so an
# INT/TERM during a long leg takes effect when that leg finishes.
trap 'exit 130' INT
trap 'exit 143' TERM

# ── env allowlist: the ONLY ambient state the journey may see ───────────────
# Deliberately absent: VOYAGE_API_KEY (r5f3c — an ambient key must not flip
# the engine voyage-only), NX_* steering vars, XDG overrides.
_nx() {
    env -i \
        HOME="$HOME_DIR" \
        PATH="$BIN_DIR:/usr/bin:/bin" \
        TERM="${TERM:-dumb}" \
        NX_NO_TELEMETRY=1 \
        NX_LOCAL=1 \
        ${HTTPS_PROXY:+HTTPS_PROXY="$HTTPS_PROXY"} \
        ${HTTP_PROXY:+HTTP_PROXY="$HTTP_PROXY"} \
        ${NX_ENGINE_FROM_DRAFT:+NX_ENGINE_FROM_DRAFT="$NX_ENGINE_FROM_DRAFT"} \
        ${NX_ENGINE_FROM_DRAFT:+NX_ENGINE_DRAFT_DIR="$NX_ENGINE_DRAFT_DIR"} \
        ${MINERU_WEIGHTS_BASE_URL:+NX_MINERU_WEIGHTS_BASE_URL="$MINERU_WEIGHTS_BASE_URL"} \
        ${MINERU_WEIGHTS_BASE_URL:+NO_PROXY="127.0.0.1,localhost"} \
        "$BIN_DIR/nx" "$@"
}

# nexus-enfoh CRITICAL (code-review-expert + substantive-critic, empirically
# verified 2026-08-05): a bare `env HOME=... uv ...` invocation does NOT
# clear the rest of the ambient environment — it only sets/overrides HOME
# while everything else, including UV_TOOL_DIR, still leaks through. An
# operator with UV_TOOL_DIR exported (or UV_TOOL_BIN_DIR, XDG_DATA_HOME,
# XDG_BIN_HOME — any of which can independently override the HOME-derived
# tool location) would have this step install straight into their LIVE
# conexus tool venv, exactly the class this whole sandbox exists to prevent
# (feedback_dont_break_live_nexus_install). Fixed with the SAME `env -i`
# allowlist pattern `_nx()` already uses above, not the earlier "just set
# HOME" shape. Ambient `PATH` (not the sandboxed BIN_DIR one) is
# deliberately kept — this step needs to find the real `uv` binary and any
# system Python — but everything UV_*/XDG_*/PIP_* is scrubbed, INCLUDING
# UV_INDEX_URL/UV_DEFAULT_INDEX/UV_EXTRA_INDEX_URL/PIP_INDEX_URL/
# PIP_EXTRA_INDEX_URL: this is a RESOLUTION-layer test (nexus-l2ku5) and
# must resolve against the REAL PyPI, never an operator's configured mirror
# or proxy index. scripts/reinstall-tool.sh's `uv tool dir` pattern is NOT
# an equivalent precedent to copy here — that script deliberately targets
# the LIVE ambient install (that is its entire job); this script's job is
# the opposite; the two must not share an env-handling shape.
_uv_sandboxed() {
    env -i \
        HOME="$HOME_DIR" \
        PATH="$PATH" \
        TERM="${TERM:-dumb}" \
        NX_NO_TELEMETRY=1 \
        ${HTTPS_PROXY:+HTTPS_PROXY="$HTTPS_PROXY"} \
        ${HTTP_PROXY:+HTTP_PROXY="$HTTP_PROXY"} \
        uv "$@"
}

if [ "$PUBLISHED_MODE" = 1 ]; then
    echo "── 1/10 Install PUBLISHED artifact from PyPI (uv-tool resolution layer) ──"
    # nexus-796zn / T2 nexus/shakedown-playbook SS2 S1 GAP: HOME is
    # redirected to the sandbox BEFORE `uv tool install` runs, via
    # _uv_sandboxed()'s env -i allowlist (see its definition above for why
    # a plain `env HOME=...` was insufficient — nexus-enfoh). `uv tool dir`
    # (and `--bin`) are purely HOME-derived (verified against this uv
    # release) once UV_TOOL_DIR/UV_TOOL_BIN_DIR/XDG_* are out of the way, so
    # the tool venv and its exposed console scripts land entirely inside
    # $HOME_DIR/.local/{share/uv/tools,bin} and NEVER touch the operator's
    # live ~/.local/share/uv or ~/.local/bin.
    _published_install() {
        # --no-cache (nexus-tt5vm review round 2, code-review-expert +
        # substantive-critic): the propagation PROBE already carries
        # --no-cache so a stale negative resolution from an earlier probe
        # attempt is never served back from uv's own local cache -- but
        # the retried INSTALL calls did not, leaving local-cache
        # staleness as a second, lower-layer instance of exactly the
        # class of bug this bead exists to close. Uniform across every
        # call this function makes (the mandatory first attempt included,
        # not only the post-probe retries): one function, one cache
        # policy, nothing to keep in sync between call sites.
        # Linux installs with --torch-backend cpu, exactly as the install
        # page and README tell Linux users to (the PyPI default there is the
        # 3.9 GB CUDA torch). macOS and Windows torch wheels carry no CUDA,
        # so the documented command there has no flag and neither does this.
        local torch_flag=()
        [ "$(uname -s)" = "Linux" ] && torch_flag=(--torch-backend cpu)
        # nexus-11x9o: apply the release's own overrides and constraints, as
        # install_generation.sh does for every documented route (install.sh/ps1,
        # setup, nx self install, the on-demand PDF install; the .mcpb's uv sync
        # reads the same overrides). A bare `uv tool install` reads neither
        # src/nexus/_install/overrides.txt nor constraints.txt, so opencv-python and
        # opencv-python-headless both landed in one cv2/, the non-headless one
        # won 6/6 on chas, and MinerU's `import cv2` died on libGL.so.1 there.
        # Both files are the PUBLISHED package's, fetched below, never this
        # checkout's, so the run tests the bytes users get.
        _fetch_published_install_inputs || return 1
        _uv_sandboxed tool install --python 3.12 --no-cache \
            --overrides "$OVERRIDES_FILE" --constraints "$CONSTRAINTS_FILE" \
            "$PKG_SPEC" "${torch_flag[@]+"${torch_flag[@]}"}" \
            >"$LOGS/install.log" 2>&1
    }
    # Fetch the conexus wheel ALONE (--no-deps: ~4 MB, no dependency resolve)
    # into a scratch --target dir and keep its nexus/_install/overrides.txt and
    # constraints.txt. This is the first resolver call of a published run, so a
    # version the index does not serve yet fails HERE with uv's own "no solution"
    # text in install.log, which _is_propagation_miss and the propagation wait
    # below handle exactly as they do a failed `uv tool install`. Done once per run.
    #
    # Whether `uv pip install --python 3.12` downloads a missing interpreter
    # depends on the uv version (uv 0.12.24 on chas does; the harness cannot count
    # on it), and this harness runs under `env -i` with a virgin HOME, so on a
    # host with no system python3.12 a uv that does not would die before
    # installing anything. `uv venv --python 3.12` downloads a managed Python on
    # every uv, as the propagation probe's venv relies on, so a scratch venv comes
    # first and the fetch names that venv's interpreter. The venv's output goes to
    # its own log (it never mentions conexus, so it cannot read as a propagation
    # miss) and reaches install.log only when it fails.
    OVERRIDES_FILE="$WORK/published-overrides.txt"
    CONSTRAINTS_FILE="$WORK/published-constraints.txt"
    _fetch_published_install_inputs() {
        [ -s "$OVERRIDES_FILE" ] && [ -s "$CONSTRAINTS_FILE" ] && return 0
        local fetch_dir="$WORK/published-conexus-wheel"
        local fetch_venv="$WORK/overrides-fetch-venv"
        rm -rf "$fetch_dir" "$fetch_venv"
        if ! _uv_sandboxed venv --python 3.12 -q "$fetch_venv" >"$LOGS/overrides-fetch-venv.log" 2>&1; then
            cp "$LOGS/overrides-fetch-venv.log" "$LOGS/install.log"
            return 1
        fi
        _uv_sandboxed pip install --python "$fetch_venv/bin/python" --no-cache --no-deps \
            --target "$fetch_dir" "$PKG_BASE_SPEC" \
            >"$LOGS/install.log" 2>&1 || return 1
        local name
        for name in overrides constraints; do
            if [ ! -s "$fetch_dir/nexus/_install/$name.txt" ]; then
                echo "the published conexus package carries no nexus/_install/$name.txt; the harness cannot apply the release's $name" >>"$LOGS/install.log"
                return 1
            fi
        done
        cp "$fetch_dir/nexus/_install/overrides.txt" "$OVERRIDES_FILE"
        cp "$fetch_dir/nexus/_install/constraints.txt" "$CONSTRAINTS_FILE"
    }
    # The tool env must hold ONE OpenCV. opencv-python (non-headless) needs a
    # system libGL.so.1 and shares cv2/ with opencv-python-headless; the
    # release's overrides keep only headless. A dist-info of the non-headless
    # build means an install route that ignored the overrides. Non-vacuity: a
    # formula run installs [pdf], which brings headless, so its absence there
    # means this check looked at nothing.
    _assert_one_opencv_build() {
        local site="$TOOL_VENV/lib/python*/site-packages"
        local bad headless
        # shellcheck disable=SC2086 — the glob in $site is deliberate
        bad="$(find $site -maxdepth 1 -name 'opencv_python-*.dist-info' 2>/dev/null)"
        # shellcheck disable=SC2086
        headless="$(find $site -maxdepth 1 -name 'opencv_python_headless-*.dist-info' 2>/dev/null)"
        if [ -n "$bad" ]; then
            _fail "the installed tool env carries the non-headless OpenCV build ($(basename "$bad")): it needs a system libGL.so.1 and shares cv2/ with opencv-python-headless, so MinerU's import cv2 fails on a Linux box without libGL; the install ignored the release's overrides (nexus-11x9o)"
        fi
        if [ "$FORMULA_PDF_CHECK_ON" = "1" ] && [ -z "$headless" ]; then
            _fail "the [pdf] install carries no opencv_python_headless dist-info under $TOOL_VENV, so the check for the non-headless build passed over nothing (vacuous; nexus-11x9o)"
        fi
        if [ -n "$headless" ]; then
            echo "  OpenCV: $(basename "$headless") only (no non-headless build)"
        fi
    }
    # The one propagation-signature test, shared by the retry trigger and
    # the bounded retry loop below. Signature set kept in parity with
    # mcpb/src/bootstrap.py's _is_resolution_unavailable (pinned by
    # test_fresh_install_mvv_published_mode.py::test_retry_signature_parity_with_mcpb_bootstrap).
    _is_propagation_miss() {
        grep -qi "conexus" "$LOGS/install.log" \
            && grep -qiE "no solution found|no version of conexus|not found in the package registry" "$LOGS/install.log"
    }
    # nexus-tt5vm follow-up: a propagation-class uv error is ALSO exactly
    # what an operator typo in --published looks like (a version that will
    # never appear). Distinguish the two WITHOUT depending on PyPI itself
    # (the very surface under test) by asking GitHub whether the release
    # tag exists. The canonical repo identity, not a local checkout's
    # `origin` remote: this script deliberately trusts no ambient local
    # config for anything else either (see _uv_sandboxed's own nexus-enfoh
    # comment), and a local remote could be misnamed, absent, or point at a
    # fork/mirror. Same identity other install-time code already hardcodes
    # (src/nexus/daemon/binary_install.py's `_REPO = "Hellblazer/nexus"`,
    # mcpb/src/server.py's `_RELEASE_URL`).
    NEXUS_CANONICAL_REPO_URL="https://github.com/Hellblazer/nexus.git"
    _release_tag_exists_on_origin() {
        # $1 = version -> echoes "yes" | "no" | "unreachable" on stdout;
        # diagnostic detail to $LOGS/tag-check.log (never install.log --
        # keeps _is_propagation_miss's grep scoped to uv's own output).
        #
        # nexus-tt5vm review round 2 (code-review-expert + substantive-
        # critic): GIT_HTTP_LOW_SPEED_LIMIT/TIME only bounds an in-progress
        # transfer that has already started sending bytes -- it does
        # nothing for a hung DNS lookup or a connect() that never
        # completes, which is exactly the "unreachable" case this
        # discriminator must not mistake for "tag absent" (a false
        # fast-fail on a genuinely-released version). A hard wall-clock
        # bound covers every hang shape uniformly. Routed through
        # python3's subprocess.run(timeout=...) rather than the shell
        # `timeout`/`gtimeout` binary -- GNU-only, absent on macOS by
        # default (verified: this box has neither on PATH) -- and this
        # script already leans on `python3 -c` for verdict/arithmetic
        # logic elsewhere (_version_check_verdict, the backoff doubling
        # above), so this is the established pattern, not a new one.
        # subprocess.run's own timeout kills the whole process tree on
        # expiry; no zombie git left hanging past the bound either way.
        #
        # Same env-isolation allowlist as _uv_sandboxed/_nx (HOME, PATH,
        # TERM, NX_NO_TELEMETRY, HTTPS_PROXY/HTTP_PROXY passthrough only)
        # -- passed as explicit argv, not inherited via os.environ, so
        # this call is exactly as sandboxed as every other network call
        # this script makes.
        local version="$1"
        "$E2E_PYTHON" -c '
import os
import subprocess
import sys

url, version, timeout_s, home_dir, path = sys.argv[1:6]
env = {
    "HOME": home_dir,
    "PATH": path,
    "TERM": os.environ.get("TERM", "dumb"),
    "NX_NO_TELEMETRY": "1",
}
for k in ("HTTPS_PROXY", "HTTP_PROXY"):
    v = os.environ.get(k)
    if v:
        env[k] = v
try:
    result = subprocess.run(
        ["git", "ls-remote", "--tags", url, f"refs/tags/v{version}"],
        capture_output=True, text=True, timeout=float(timeout_s), env=env,
    )
except subprocess.TimeoutExpired:
    print(f"TIMEOUT after {timeout_s}s contacting {url}", file=sys.stderr)
    print("unreachable")
    sys.exit(0)
sys.stderr.write(result.stderr)
if result.returncode != 0:
    print("unreachable")
elif result.stdout.strip():
    print("yes")
else:
    print("no")
' "$NEXUS_CANONICAL_REPO_URL" "$version" \
            "${FRESH_MVV_TAG_CHECK_TIMEOUT_SECONDS:-15}" "$HOME_DIR" "$PATH" \
            2>"$LOGS/tag-check.log"
    }
    if ! _published_install; then
        # nexus-tt5vm (three live occurrences: 7.26.0 ~90s, 7.55.3 ~6min,
        # 7.57.0 >300s): the original nexus-r433b fix waited on a SEPARATE
        # HTTP probe of PyPI's simple index (PEP 691 JSON, even down to the
        # exact wheel-in-files-array check) — a DIFFERENT surface than the
        # one `uv tool install` actually resolves against. All three live
        # occurrences show that surface passing green while uv itself kept
        # failing for minutes afterward; the 7.55.3/7.57.0 occurrences also
        # show the follow-on fixed 300s install-retry bound (fitted to the
        # single 7.26.0 measurement) getting exceeded. Sam's decision
        # (2026-09-24, bead notes): probe THROUGH uv's own resolution — the
        # exact path the real install uses — instead of a bespoke HTTP
        # client, retry to a ~30min ceiling with bounded backoff, and log
        # the elapsed wait so every release adds a data point. When (and
        # only when) the failure is the resolver's no-matching-version class
        # on an explicitly requested version, enter the propagation wait.
        # Every other failure shape still fails immediately, unchanged.
        if [ -n "$PUBLISHED_VERSION" ] && _is_propagation_miss; then
            TAG_CHECK_VERDICT="$(_release_tag_exists_on_origin "$PUBLISHED_VERSION")"
            case "$TAG_CHECK_VERDICT" in
                no)
                    _fail "uv tool install $PKG_SPEC failed and $NEXUS_CANONICAL_REPO_URL has no v$PUBLISHED_VERSION tag (see $LOGS/tag-check.log) — this version was never released; an operator typo in --published, not a propagation wait; no skip-pass permitted"
                    ;;
                unreachable)
                    echo "  could not reach $NEXUS_CANONICAL_REPO_URL to check for a v$PUBLISHED_VERSION release tag (see $LOGS/tag-check.log) — proceeding with the full propagation wait rather than risking a false fast-fail"
                    ;;
                yes)
                    echo "  $NEXUS_CANONICAL_REPO_URL carries tag v$PUBLISHED_VERSION — a real release, not a typo"
                    ;;
            esac
            echo "  resolver does not see conexus==$PUBLISHED_VERSION yet — waiting on uv's own resolution (nexus-tt5vm)"
            # Cheapest uv invocation that exercises the SAME resolution
            # `uv tool install` performs — same _uv_sandboxed env, same
            # ambient index config — without paying for a real
            # download+install on every attempt: a --dry-run --no-deps
            # resolve of the exact version, against a disposable venv built
            # once. --no-cache on every call: the staleness under test lives
            # upstream on PyPI's CDN edge, but a locally cached "no version"
            # answer from an earlier attempt would independently mask a
            # since-resolved edge and defeat the retry outright.
            PROPAGATION_PROBE_VENV="$WORK/propagation-probe-venv"
            _uv_sandboxed venv --python 3.12 -q "$PROPAGATION_PROBE_VENV" \
                >>"$LOGS/propagation-probe.log" 2>&1
            _propagation_probe() {
                _uv_sandboxed pip install --dry-run --no-deps --no-cache \
                    --python "$PROPAGATION_PROBE_VENV/bin/python" "$PKG_SPEC" \
                    >>"$LOGS/propagation-probe.log" 2>&1
            }
            # Env overrides exist for the unit tests only (a small ceiling +
            # small backoff makes the retry loop exercise for real, no
            # sleeping injected, in well under a second).
            PROPAGATION_WAIT_START=$(date +%s)
            PROPAGATION_CEILING_SECONDS="${FRESH_MVV_PROPAGATION_CEILING_SECONDS:-1800}"
            PROPAGATION_DEADLINE=$(( PROPAGATION_WAIT_START + PROPAGATION_CEILING_SECONDS ))
            PROPAGATION_BACKOFF_SECONDS="${FRESH_MVV_PROPAGATION_INITIAL_BACKOFF_SECONDS:-15}"
            PROPAGATION_MAX_BACKOFF_SECONDS="${FRESH_MVV_PROPAGATION_MAX_BACKOFF_SECONDS:-60}"
            PROPAGATION_ATTEMPT=1
            until _propagation_probe; do
                NOW=$(date +%s)
                if [ "$NOW" -ge "$PROPAGATION_DEADLINE" ]; then
                    ELAPSED_MIN=$(( (NOW - PROPAGATION_WAIT_START) / 60 ))
                    _fail "conexus==$PUBLISHED_VERSION's PyPI CDN edge stayed stale for ~${ELAPSED_MIN} min (ceiling ${PROPAGATION_CEILING_SECONDS}s exceeded — nexus-tt5vm) — re-run this leg; this is a post-publish propagation lag, not an install failure; see $LOGS/propagation-probe.log"
                fi
                PROPAGATION_ATTEMPT=$((PROPAGATION_ATTEMPT + 1))
                echo "  uv still does not resolve $PKG_SPEC (attempt $PROPAGATION_ATTEMPT, $(( NOW - PROPAGATION_WAIT_START ))s elapsed, next retry in ${PROPAGATION_BACKOFF_SECONDS}s)"
                sleep "$PROPAGATION_BACKOFF_SECONDS"
                PROPAGATION_BACKOFF_SECONDS="$("$E2E_PYTHON" -c "print(min(float(\"$PROPAGATION_BACKOFF_SECONDS\") * 2, float(\"$PROPAGATION_MAX_BACKOFF_SECONDS\")))")"
            done
            PROPAGATION_WAIT_S=$(( $(date +%s) - PROPAGATION_WAIT_START ))
            echo "  PROPAGATION_WAIT_S=$PROPAGATION_WAIT_S  (uv now resolves conexus==$PUBLISHED_VERSION; probe attempts=$PROPAGATION_ATTEMPT)"
            # The probe confirming resolvability an instant ago does not
            # guarantee the real `uv tool install` call hits the identical
            # edge/cache state; retry a small, fixed handful of times (NOT
            # a second propagation window) before giving up.
            _published_install || _published_install \
                || _fail "uv tool install $PKG_SPEC failed even though uv's own resolve just confirmed conexus==$PUBLISHED_VERSION is visible (see $LOGS/install.log); no skip-pass permitted"
        else
            _fail "uv tool install $PKG_SPEC failed (see $LOGS/install.log) — network unreachable, version not published on PyPI, or dependency resolution failed at the uv-tool layer (the nexus-l2ku5 layer); no skip-pass permitted"
        fi
    fi
    TOOL_DIR="$(_uv_sandboxed tool dir)"
    TOOL_BIN_DIR="$(_uv_sandboxed tool dir --bin)"
    TOOL_VENV="$TOOL_DIR/conexus"
    [ -d "$TOOL_VENV" ] \
        || _fail "uv tool install reported success but $TOOL_VENV does not exist"
    _assert_one_opencv_build
    BIN_DIR="$TOOL_BIN_DIR"
    PROBE_PYTHON="$TOOL_VENV/bin/python"
    [ -x "$BIN_DIR/nx" ] \
        || _fail "uv tool install did not expose $BIN_DIR/nx"
    [ -x "$PROBE_PYTHON" ] \
        || _fail "uv tool install did not produce a python interpreter at $PROBE_PYTHON"
    echo "  installed into (sandbox): $TOOL_VENV"
    echo "  console scripts at (sandbox): $BIN_DIR"

    echo "── 2/10 Confirm the installed version resolved from PyPI ──"
    _nx --version
else
    echo "── 1/10 Build the wheel under test ──"
    ( cd "$REPO_ROOT" && uv build --wheel -o "$WORK/dist" ) >"$LOGS/build.log" 2>&1 \
        || _fail "wheel build failed (see $LOGS/build.log)"
    WHEEL="$(ls "$WORK"/dist/conexus-*.whl)"
    echo "  $WHEEL"

    # PyPI upload validation, pre-tag. Until 2026-08-11 the FIRST execution of
    # twine's metadata check anywhere in the pipeline was the publish step
    # itself, so a nine-gates-green release could still die at upload.
    #
    # SCOPE HONESTY — read this before trusting it. This does NOT reproduce the
    # 2026-08-11 7.6.0 failure ("InvalidDistribution: '2.5' is not a valid
    # metadata version"). That was VERSION SKEW between the uploader's bundled
    # twine (pinned at a 2026-02 commit) and the Metadata-Version 2.5 that
    # hatchling 1.32.0 emits. This check runs a CURRENT twine, which accepts
    # 2.5 — verified: it passes on the exact wheel PyPI rejected. Keeping the
    # uploader current is Dependabot's job (.github/dependabot.yml), not this
    # check's.
    #
    # What this DOES catch: a wheel whose metadata is genuinely malformed or
    # unrenderable, which PyPI refuses regardless of uploader version. That is
    # worth catching while a fix is still cheap, but do not read a pass here as
    # "the upload will succeed".
    echo "  [check] twine metadata validation (what PyPI's upload gate runs)"
    if ! uvx twine check --strict "$WHEEL" >"$LOGS/twine-check.log" 2>&1; then
        sed 's/^/    /' "$LOGS/twine-check.log" >&2
        _fail "twine check rejected the wheel — PyPI would refuse this upload (see $LOGS/twine-check.log)"
    fi
    sed 's/^/    /' "$LOGS/twine-check.log"

    echo "── 2/10 Virgin venv + install ──"
    # nexus-1ktd5 item E (wave-2 review fast-follow): the local-wheel
    # install layer used to run with the AMBIENT env while --published ran
    # under _uv_sandboxed's env -i — an operator's UV_INDEX_URL /
    # PIP_INDEX_URL / UV_* overrides could steer THIS layer's dependency
    # resolution at a mirror (the nexus-l2ku5 resolver-drift class) while
    # the sandboxed layer resolved the real index. Same helper both layers.
    _uv_sandboxed venv --python 3.12 -q "$VENV"
    # nexus-11x9o: same overrides the published layer applies, taken from the
    # wheel under test (its own bytes, not a second copy in the checkout).
    OVERRIDES_FILE="$WORK/wheel-overrides.txt"
    "$E2E_PYTHON" -I -c '
import sys, zipfile
wheel, out = sys.argv[1:3]
with zipfile.ZipFile(wheel) as z:
    data = z.read("nexus/_install/overrides.txt")
if not data.strip():
    sys.exit("wheel carries an empty nexus/_install/overrides.txt")
open(out, "wb").write(data)
' "$WHEEL" "$OVERRIDES_FILE" \
        || _fail "wheel under test carries no usable nexus/_install/overrides.txt"
    # F34: the formula-PDF check parses through MinerU, so its run installs the candidate wheel WITH the
    # `pdf` extra (a skip with a reason stays slim), and on Linux with the cpu torch the install page names.
    _LOCAL_SPEC="$WHEEL"
    _local_torch_flag=()
    if [ "$FORMULA_PDF_CHECK_ON" = "1" ]; then
        _LOCAL_SPEC="conexus[pdf] @ file://$WHEEL"
        [ "$(uname -s)" = "Linux" ] && _local_torch_flag=(--torch-backend cpu)
    fi
    # The release's constraints too, from the wheel under test, so the candidate resolves the way users'
    # installs do (install_generation.sh and the published layer apply both files).
    CONSTRAINTS_FILE="$WORK/wheel-constraints.txt"
    "$E2E_PYTHON" -I -c '
import sys, zipfile
wheel, out = sys.argv[1:3]
with zipfile.ZipFile(wheel) as z:
    data = z.read("nexus/_install/constraints.txt")
if not data.strip():
    sys.exit("wheel carries an empty nexus/_install/constraints.txt")
open(out, "wb").write(data)
' "$WHEEL" "$CONSTRAINTS_FILE" \
        || _fail "wheel under test carries no usable nexus/_install/constraints.txt"
    _uv_sandboxed pip install -q --python "$VENV/bin/python" --overrides "$OVERRIDES_FILE" \
        --constraints "$CONSTRAINTS_FILE" "$_LOCAL_SPEC" "${_local_torch_flag[@]+"${_local_torch_flag[@]}"}"
    BIN_DIR="$VENV/bin"
    PROBE_PYTHON="$VENV/bin/python"
    _nx --version
fi

echo "── 3/10 MCP entry-point handshake (nexus-l2ku5 layer test) ──"
# nexus-l2ku5: mcp 2.0.0 (2026-07-28) removed mcp.server.fastmcp; the
# unbounded `mcp>=1.0` floor let it into every fresh install for 4 days —
# both nx-mcp and nx-mcp-catalog died at import with ZERO signal (Claude
# Code swallows stderr; every OTHER gate runs pinned to the dev venv's
# uv.lock, never booting the entry point a real install resolves fresh).
# This leg is the missing layer test: probe the freshly INSTALLED venv's
# actual nx-mcp / nx-mcp-catalog binaries with a real JSON-RPC `initialize`
# handshake — not `uv run`, not the repo dev venv — using the SAME probe
# (nexus.health._probe_mcp_server) `nx doctor`'s check calls, so a
# regression here mechanically implies a `nx doctor` red on any user box.
# Meaningful in BOTH layers: --published is where this leg matters most
# (it is the layer nexus-l2ku5 actually broke), and the default layer keeps
# it as a release-battery tripwire against a locally-resolved regression.
cat > "$WORK/mcp_probe.py" <<'PYEOF'
import sys

from nexus.health import _MCP_ENTRY_POINTS, _probe_mcp_server

bin_dir = sys.argv[1]
ok_all = True
for binary_name, expected_name in _MCP_ENTRY_POINTS:
    binary_path = f"{bin_dir}/{binary_name}"
    ok, detail = _probe_mcp_server(binary_path, expected_name)
    print(f"{'OK' if ok else 'FAIL'} {binary_name}: {detail}")
    ok_all = ok_all and ok
sys.exit(0 if ok_all else 1)
PYEOF
if ! "$PROBE_PYTHON" "$WORK/mcp_probe.py" "$BIN_DIR" >"$LOGS/mcp-entrypoints.log" 2>&1; then
    cat "$LOGS/mcp-entrypoints.log" >&2
    _fail "MCP entry-point handshake failed (nexus-l2ku5) — the freshly installed venv's nx-mcp/nx-mcp-catalog did not respond to a JSON-RPC initialize with the expected serverInfo.name; see stderr excerpt above"
fi
cat "$LOGS/mcp-entrypoints.log"

# Name the dependency explicitly, not just its symptom: a future unbounded
# floor regression (the root cause here) must be caught even if some future
# mcp release keeps fastmcp importable but breaks something else.
SITE_PACKAGES="$("$PROBE_PYTHON" -c 'import sysconfig; print(sysconfig.get_path("purelib"))')"
MCP_DIST_INFO="$(find "$SITE_PACKAGES" -maxdepth 1 -name 'mcp-*.dist-info' 2>/dev/null | head -1)"
[ -n "$MCP_DIST_INFO" ] \
    || _fail "mcp dist-info not found under $SITE_PACKAGES — cannot verify the mcp>=2.3,<3 pin (nexus-sgmyl)"
MCP_VERSION="$(basename "$MCP_DIST_INFO" | sed -E 's/^mcp-([0-9]+(\.[0-9]+)*).*/\1/')"
MCP_MAJOR="${MCP_VERSION%%.*}"
echo "  mcp dist-info version: $MCP_VERSION"
# nexus-sgmyl: the servers are ported to mcp 2.x (mcp.server.mcpserver), so the
# fresh install must resolve major 2 exactly: major 1 has no MCPServer and
# major 3 is untested against the SDK internals _sdk_patches/_stale_host reach.
if [ "$MCP_MAJOR" -ne 2 ]; then
    _fail "mcp resolved to $MCP_VERSION (major $MCP_MAJOR) in the fresh install — the mcp>=2.3,<3 pin regressed (nexus-sgmyl; nexus-l2ku5 was the unbounded-floor incident)"
fi

# nexus-1ktd5 item A: verify PyPI served the version EXPECTED, always -- not
# only when --published named an explicit version. Before this fix, an
# omitted version (the documented post-tag SHAKEDOWN form, T2
# nexus/shakedown-playbook §2 S1) asserted NOTHING about which version PyPI
# actually resolved. With no explicit version this now compares against
# THIS CHECKOUT's own pyproject.toml version -- the shakedown contract:
# confirm PyPI served exactly what was just tagged from this tree, not a
# stale index cache entry or an unrelated version.
if [ "$PUBLISHED_MODE" = 1 ]; then
    if [ -n "$PUBLISHED_VERSION" ]; then
        EXPECTED_VERSION="$PUBLISHED_VERSION"
        EXPECTED_VERSION_SOURCE="explicit --published arg"
    else
        EXPECTED_VERSION="$(_pyproject_version "$REPO_ROOT/pyproject.toml")"
        EXPECTED_VERSION_SOURCE="this checkout's pyproject.toml (no explicit --published version given)"
    fi
    CONEXUS_DIST_INFO="$(find "$SITE_PACKAGES" -maxdepth 1 -name 'conexus-*.dist-info' 2>/dev/null | head -1)"
    [ -n "$CONEXUS_DIST_INFO" ] \
        || _fail "conexus dist-info not found under $SITE_PACKAGES after a published install"
    INSTALLED_VERSION="$(basename "$CONEXUS_DIST_INFO" | sed -E 's/^conexus-([0-9]+(\.[0-9]+)*).*/\1/')"
    VERSION_VERDICT="$(_version_check_verdict "$EXPECTED_VERSION" "$INSTALLED_VERSION" "$EXPECTED_VERSION_SOURCE")"
    case "$VERSION_VERDICT" in
        PASS\|*) echo "  ${VERSION_VERDICT#PASS|}" ;;
        FAIL\|*) _fail "${VERSION_VERDICT#FAIL|}" ;;
    esac
fi

echo "── 4/10 nx init (local mode, virgin HOME, scrubbed env) ──"
_nx init -y --no-autostart 2>&1 | tee "$LOGS/init.log"
grep -Eq "the service backend is serving" "$LOGS/init.log" \
    || _fail "init did not confirm a serving backend"
# nexus-9xfx5: init converges the ladder — a virgin box must not boot with a
# vacuous pending rung. ("converged and verified" is the runner's literal
# success line — upgrade.py's LadderRunner output.)
grep -q "converged and verified" "$LOGS/init.log" \
    || _fail "init did not converge the upgrade ladder (9xfx5 regression)"
# Save the model cache as soon as it exists — a later-step failure must not
# force the next run to re-download 416 MB.
if [ -n "${FRESH_MVV_CACHE:-}" ] && [ -d "$HOME_DIR/.cache/nexus" ]; then
    mkdir -p "$FRESH_MVV_CACHE"
    rm -rf "$FRESH_MVV_CACHE/nexus"
    cp -R "$HOME_DIR/.cache/nexus" "$FRESH_MVV_CACHE/nexus" 2>/dev/null || true
fi

echo "── 5/10 store put: catalog row + manifest (the f1itv assertions) ──"
SENTINEL="fresh-mvv-sentinel: portable pgvector never ships the builder ISA"
echo "$SENTINEL" | _nx store put - --collection fresh-mvv --title "fresh-mvv-sentinel" \
    >"$LOGS/store.log" 2>&1 || _fail "store put failed (see $LOGS/store.log)"
grep -Eq "Stored: [0-9a-f]{64}" "$LOGS/store.log" \
    || _fail "store put did not emit a full-digest doc id (RDR-180 shape)"
if grep -q "manifest_hook_batch_missing_doc_identity" "$LOGS/store.log"; then
    _fail "manifest skipped — catalog doc identity missing on a fresh box (nexus-f1itv class)"
fi
_nx catalog search "fresh-mvv-sentinel" >"$LOGS/catalog-store.log" 2>&1 || true
grep -q "fresh-mvv-sentinel" "$LOGS/catalog-store.log" \
    || _fail "store put did not register in the engine catalog (nexus-f1itv class)"

# nexus-sdp0u: re-put the SAME title with DIFFERENT content must reconcile
# onto the SAME catalog document (the synthesized source_uri identity),
# never mint a sibling. The production symptom this pins: three puts of
# one title minted three documents (1.1.1/1.1.2/1.1.3) with contradictory
# content, because source_uri was always empty and the engine's
# upsert-on-(tenant, source_uri) identity never matched.
SENTINEL_V2="fresh-mvv-sentinel-v2: the re-put must win, not duplicate"
echo "$SENTINEL_V2" | _nx store put - --collection fresh-mvv --title "fresh-mvv-sentinel" \
    >"$LOGS/store-reput.log" 2>&1 || _fail "re-put failed (see $LOGS/store-reput.log)"
grep -Eq "Stored: [0-9a-f]{64}" "$LOGS/store-reput.log" \
    || _fail "re-put did not emit a full-digest doc id (RDR-180 shape)"
_nx catalog search "fresh-mvv-sentinel" >"$LOGS/catalog-reput.log" 2>&1 || true
REPUT_DOC_COUNT="$(grep -c "fresh-mvv-sentinel" "$LOGS/catalog-reput.log" || true)"
[ "$REPUT_DOC_COUNT" = "1" ] \
    || _fail "re-put of the same title left $REPUT_DOC_COUNT catalog documents instead of reconciling onto one (nexus-sdp0u class); see $LOGS/catalog-reput.log"
_nx search "re-put must win not duplicate" >"$LOGS/search-reput.log" 2>&1 || true
grep -q "fresh-mvv-sentinel-v2" "$LOGS/search-reput.log" \
    || _fail "semantic search after re-put did not surface the NEW content (nexus-sdp0u class); see $LOGS/search-reput.log"

echo "── 6/10 index md: catalog registration (the e9ru2 assertions) ──"
# File stem == frontmatter title on purpose: the pre-flight registration
# titles the catalog row by STEM, and the post-hook's update branch does not
# overwrite title from frontmatter (recorded as nexus bead — see gate docs);
# the assertion must not depend on which one wins.
cat > "$WORK/fresh-mvv-markdown-note.md" <<'EOF'
---
title: fresh-mvv-markdown-note
---
The era-32 wire re-id recomputes during re-embed, and fresh boxes register
markdown in the service catalog.
EOF
_nx index md "$WORK/fresh-mvv-markdown-note.md" --corpus fresh-mvv \
    >"$LOGS/index.log" 2>&1 || _fail "index md failed (see $LOGS/index.log)"
if grep -q "manifest_hook_batch_missing_doc_identity" "$LOGS/index.log"; then
    _fail "markdown manifest skipped on a fresh box (nexus-e9ru2 class)"
fi
_nx catalog search "fresh-mvv-markdown-note" >"$LOGS/catalog-md.log" 2>&1 || true
grep -q "fresh-mvv-markdown-note" "$LOGS/catalog-md.log" \
    || _fail "index md did not register in the engine catalog (nexus-e9ru2 class)"

echo "── 7/10 semantic search returns both ──"
_nx search "portable pgvector builder ISA" >"$LOGS/search1.log" 2>&1 || true
grep -q "fresh-mvv-sentinel" "$LOGS/search1.log" \
    || _fail "search did not return the stored sentinel"
_nx search "era-32 wire re-id re-embed" >"$LOGS/search2.log" 2>&1 || true
_search_log_confirms_markdown_leg "$LOGS/search2.log" \
    || _fail "search did not return the indexed markdown (fresh-mvv-markdown-note)"

echo "── 8/10 doctor: zero ✗, zero FAIL:, zero ⚠, warnings allowlisted ──"
_nx doctor >"$LOGS/doctor.log" 2>&1 || _fail "doctor exited non-zero"
# nexus-e1ti4 follow-up (critic review): doctor's five promoted
# supplementary checks (resources, plan-library, taxonomy, aspect-queue,
# t1) use THREE different failure conventions, not one -- verified against
# doctor.py directly: resources/taxonomy/t1 print a bare or bracketed "✗"
# glyph on failure, plan-library prints "FAIL:" text with no glyph, and
# aspect-queue prints NEITHER (its own gap -- tracked separately as
# nexus-fylxo, deliberately out of scope here). A glyph-only grep is
# structurally blind to the plan-library convention, which is exactly the
# nexus-e1ti4 defect class; grep for both, matching the same widening
# already applied to rehearse_acquire.sh's equivalent assertion. This is a
# grep against a FILE (doctor.log), not a live pipe, so it is not subject
# to the pipefail/early-exit-consumer class rehearse_acquire.sh's DOC_OUT
# variable match had to route around.
if grep -qE "✗|FAIL:" "$LOGS/doctor.log"; then
    grep -E "✗|FAIL:" "$LOGS/doctor.log" >&2
    _fail "doctor shows a red ✗ or FAIL: line on a virgin box (9xfx5 / nexus-e1ti4 class)"
fi

echo "── 8b/10 doctor --check-plan-library: virgin-box builtin plan floor ──"
# nexus-e1ti4: plain `nx doctor`'s default sweep DOES run the plan-library
# check and DOES print a "FAIL:" line when the global-tier builtin floor
# isn't met, but that check's raised Exit is swallowed by the
# supplementary-check loop (non-gating by design) -- it never flips $?, and
# the step-8 "✗"-only grep above never sees it either (the check emits
# "FAIL:" text, not the "✗" glyph). This is exactly why this gate PASSED on
# a virgin box carrying zero builtin plans (nexus-e1ti4 evidence). The
# standalone `--check-plan-library` mode is the one path whose Exit(1)/(2)
# genuinely becomes the process exit code, so it is the only rc-based
# assertion that can catch this class.
if _nx doctor --check-plan-library >"$LOGS/doctor-plan-library.log" 2>&1; then
    PLAN_LIBRARY_RC=0
else
    PLAN_LIBRARY_RC=$?
fi
cat "$LOGS/doctor-plan-library.log" >&2
if [ "$PLAN_LIBRARY_RC" -ne 0 ]; then
    _fail "doctor --check-plan-library failed (rc=$PLAN_LIBRARY_RC) on a virgin box (nexus-e1ti4 class) -- see $LOGS/doctor-plan-library.log"
fi
# Warnings allowlist — EMPTY by design. Every new fresh-box warning is a
# decision: fix it or allowlist it HERE with a rationale + bead reference.
# Covers BOTH channels (critic-3modes M-H): structlog lines
# (level='warning') AND doctor's human-facing soft-warn rows (⚠ — the
# format_health_for_cli warn=True render, which contains no literal
# "warning" text and was invisible to the structlog grep alone).
#
# nexus-ac4id CLOSED by nexus-5xn3k.6: the dangling-manifests check was
# re-armed on manifest_verify_all() (one engine call, no client-side T3
# enumeration) and no longer carried a deliberate DISABLED off-switch.
#
# RETIRED ENTIRELY, RDR-191 Phase 6 (nexus-o8dil.33), 2026-08-15: `nx
# doctor`'s `_check_dangling_manifests` (and its manifest_verify_all() call)
# no longer runs at all — the manifest-chunk FK makes the dangling state it
# detected unreachable by construction. The HISTORY paragraph below
# describes a check that existed at the time; it does not run on this
# checkout's doctor any more, so there is nothing here to allowlist for it
# regardless of engine floor. `_check_manifest_null_collection` (the
# EXPLICITLY-NOT-RETIRED census below) is unaffected and still runs.
#
# HISTORY: from nexus-5xn3k.6 (2026-08-02) until the nexus-koms3 floor bump
# (also 2026-08-02) this allowlist carried a scoped entry for the "engine
# predates the index-run fence" fail-open path (health.py's
# _check_dangling_manifests, `status == 404` branch): REQUIRED_ENGINE_VERSION
# then named v0.1.61, which predates 3cf64d48 (RUNFENCE .2 — the
# manifest/verify* engine routes), so a virgin box's freshly-provisioned
# engine 404'd manifest_verify_all() and the check took its own SKIPPED +
# soft-warning branch. tests/test_engine_version.py::
# TestMvvAllowlistDoesNotOutliveItsTrigger mechanized the removal trigger:
# it reds the moment REQUIRED_ENGINE_VERSION names a tag containing
# 3cf64d48 (v0.1.62+) unless the entry is already gone — it is, as of this
# floor bump, because a virgin box's bundled engine is now fence-aware and
# the check reads clean. (The 404 fail-open path itself stayed exercised in
# tests/test_health_service_checks.py's TestCheckDanglingManifests through
# RDR-191 Phase 5 — that class, and _check_dangling_manifests itself, are
# DELETED as of RDR-191 Phase 6 nexus-o8dil.33, so neither the check nor its
# test coverage exist any more; this journey's allowlist entry for it was
# temporary independent of that later removal.)
#
# CURRENT SCOPED ENTRIES: none. The nexus-796zn entries (chash-conformance
# route [du2dw engine half] + the vw594 engine-half-inert stale-fence
# signal) retired 2026-08-07 with the REQUIRED_ENGINE_VERSION bump to
# (0,1,67) — both engine halves are live at the pinned floor, so a virgin
# box's doctor now reads clean with ZERO allowlisted warnings. The
# removal was enforced mechanically by tests/test_engine_version.py::
# Test8hpadAllowlistDoesNotOutliveItsTrigger (the removal-trigger bead;
# see that test's docstring for the lineage). Future entries need a
# rationale + bead reference + a mechanized removal trigger, per the
# HISTORY above.
#
# NOT HERE BY DESIGN: health.py's `_check_manifest_null_collection` (C2,
# T2 nexus/chroma-residue-plan-2026-08-10) — GET
# /v1/catalog/manifest/null_collection has never shipped on ANY engine tag
# (REQUIRED_ENGINE_VERSION pinned at (0,1,69), before the route). Unlike
# the two allowlist idioms above, this check does NOT take the
# unconditional-WARN-plus-allowlist-entry path — that would put an entry
# in this file on day one that could never be exercised as "removed",
# since the check would never have rendered clean in the first place. It
# instead gates its OWN severity on the live REQUIRED_ENGINE_VERSION
# constant (ok=True informational while the floor is at or below (0,1,69),
# loud WARN once it advances past — see that function's docstring), so it
# self-corrects with no allowlist entry and no manual removal step ever
# required. Substantive critique finding 1, 2026-08-10.
#
# The sentinel below matches NOTHING (an empty regex would match
# everything through grep -v -E and silently allowlist every warning).
ALLOWLIST_REGEX='__NO_ALLOWLISTED_WARNINGS_SENTINEL__'
WARNING_LINES="$(grep -E "level='warning'|\[warning|⚠" "$LOGS/doctor.log" || true)"
UNALLOWLISTED="$(printf '%s\n' "$WARNING_LINES" | grep -v -E "$ALLOWLIST_REGEX" | grep -v '^$' || true)"
if [ -n "$UNALLOWLISTED" ]; then
    echo "$UNALLOWLISTED" >&2
    _fail "non-allowlisted warnings in a virgin box's doctor (add a fix or an allowlist entry with rationale)"
fi
if [ -n "$WARNING_LINES" ]; then
    echo "  (allowlisted, engine-floor-gated warnings present — see ALLOWLIST_REGEX above):"
    printf '%s\n' "$WARNING_LINES" | sed 's/^/    /'
fi

echo "── 8c/10 always-on resolver bound: pdftext/pypdfium2 (nexus-gqrg0 round 2, GH #1533) ──"
# GH #1533 round 2: tests/test_install_source_wiring_pins.py proves the
# LOCAL checkout's own uv.lock/wheel metadata carries the pdftext<0.7 bound
# -- it does not prove a FRESH resolve (this journey's own install layer)
# actually landed below the ceiling. No model weights needed, so this is
# an always-on leg (part of the fixed leg count), not gated behind
# the formula-PDF switch like the deep formula-index proof below. Runs
# against $PROBE_PYTHON (the uv-tool venv in --published mode, the plain
# venv in the local-wheel default) BEFORE leg 9 replaces the shim with a
# generation -- see generation_install_probe.py's matching assertion
# (pattern: its own av-absence check) for the SAME bound checked a second
# time against the GENERATION's python once leg 9 creates it.
# nexus-2k66t.4.2: on a SLIM install (the default since the pdf extra went
# on-demand) pdftext is not installed, so there is no resolve to bound. The leg
# then asserts the slim shape instead -- none of the five stack modules is
# present -- and says SLIM in its output. It is never a quiet pass: a partial
# stack fails, and the formula-PDF check (which installs conexus[pdf])
# requires the stack to be present.
RESOLVER_BOUND_OUT="$(EXPECT_PDF_STACK="$FORMULA_PDF_CHECK_ON" "$PROBE_PYTHON" -c '
import importlib.util, os, sys
from importlib.metadata import version
from packaging.version import Version

MODS = ("mineru", "torch", "torchvision", "pdftext")
found = [m for m in MODS if importlib.util.find_spec(m)]
if len(found) == len(MODS):
    pass
elif not found:
    if os.environ.get("EXPECT_PDF_STACK") == "1":
        print("expected the pdf extra (the formula-PDF check is on) but none of the stack is installed")
        sys.exit(1)
    print("SLIM install: none of mineru/torch/torchvision/pdftext is installed (pdf extra on demand); pdftext/pypdfium2 bound not applicable bound_ok=n/a")
    sys.exit(0)
else:
    print(f"PARTIAL PDF stack {found} -- a broken install, neither slim nor pdf")
    sys.exit(1)

pdftext_v = Version(version("pdftext"))
pypdfium2_v = Version(version("pypdfium2"))
ok = pdftext_v < Version("0.7") and pypdfium2_v < Version("5")
print(f"pdftext={pdftext_v} pypdfium2={pypdfium2_v} bound_ok={ok}")
sys.exit(0 if ok else 1)
' 2>&1)"
RESOLVER_BOUND_RC=$?
echo "  $RESOLVER_BOUND_OUT" | tee "$LOGS/resolver-bound.log" >/dev/null
echo "  $RESOLVER_BOUND_OUT"
if [ "$RESOLVER_BOUND_RC" -ne 0 ]; then
    _fail "the PDF-stack resolver leg failed in $PROBE_PYTHON (pdftext/pypdfium2 above the GH #1533 bound, a partial stack, or a missing expected pdf extra) -- $RESOLVER_BOUND_OUT"
fi

# ── formula-PDF index (both modes since F34; nexus-gqrg0 / GH #1533; default-on, nexus-tr1rj.20) ──
# Not part of the fixed 10-leg count above (a recorded skip turns it off) -- see the usage comment at the top
# of this file. GH #1533: mineru's unbounded `pdftext>=0.6.3` let a fresh resolve
# install pdftext 0.7.x, whose PageChars dropped __iter__ while mineru's own
# span_pre_proc.py still iterates it as a list -- import succeeded, `nx
# doctor --check-mineru` reported healthy, and every real formula-PDF parse
# raised TypeError. The resolver bound (pyproject.toml's [project.dependencies]
# entry plus its [tool.uv] override) and its lint pin cover the LOCAL wheel;
# the leg above covers a fresh resolve's version identity; this block is the
# one place that proves the PUBLISHED dependency resolution actually parses a
# real formula PDF through MinerU and tags the result with its identity.
#
# Runs BEFORE leg 9 (nexus-gqrg0 review C, substantive-critic "Mechanics"):
# leg 9's generation-install probe replaces the uv-owned symlink in
# ~/.local/bin (shims.sh:147-155), so a formula block placed AFTER leg 9
# would exercise the GENERATION's python, not the uv-tool layer this block
# means to prove.
FORMULA_PDF_CHECK_RAN=0
if [ "$FORMULA_PDF_CHECK_ON" = "1" ]; then
    if true; then  # both modes since F34 (nexus-7t3w1); the block keeps its indentation
        echo "── formula-PDF index via MinerU ($FORMULA_PDF_LAYER) ──"
        FORMULA_PDF_CHECK_RAN=1
        FIXTURE_PDF="$REPO_ROOT/tests/fixtures/bft-to-smr.pdf"
        [ -f "$FIXTURE_PDF" ] || _fail "fixture missing: $FIXTURE_PDF (nexus-gqrg0 formula-pdf check)"
        FORMULA_COLLECTION="distributed-systems"

        # nexus-jy4hd's verdict parser (duplicated above, see that comment
        # for why that gate was not sourced): `nx doctor
        # --check-mineru`'s rc is not a reliable failure signal for this
        # one check, and a blind `grep -q '✗'` over the whole doctor
        # transcript is vacuous -- it says nothing about WHICH line
        # failed, and a future check unrelated to MinerU that also prints
        # ✗ would false-positive this one. The verdict function parses
        # every MinerU-carrying line by name.
        # A red row exits 1 (7.86.1), and under `set -e` a bare call would abort the script
        # here, before the log is printed or _fail runs. Keep the rc for the message; the
        # verdict stays the log's.
        mineru_doctor_rc=0
        _nx doctor --check-mineru >"$LOGS/mineru-doctor.log" 2>&1 || mineru_doctor_rc=$?
        MINERU_DOCTOR_VERDICT="$(_mineru_doctor_verdict < "$LOGS/mineru-doctor.log")"
        if [ "$MINERU_DOCTOR_VERDICT" != "OK" ]; then
            cat "$LOGS/mineru-doctor.log" >&2
            _fail "nx doctor --check-mineru (rc=$mineru_doctor_rc): ${MINERU_DOCTOR_VERDICT#FAIL|} — see $LOGS/mineru-doctor.log (nexus-gqrg0 class)"
        fi

        # a since-deleted sandbox gate's proven identity shape (its extractor-identity step):
        # snapshot chunk ids before, index, set-diff to isolate ONLY the
        # chunk THIS step added (the collection is chash-ordered, so a
        # positional pick is the wrong document roughly half the time),
        # then read that chunk back and assert its Extractor field is
        # literally mineru -- belt-and-braces against a silent
        # in-extractor fallback to pymupdf.
        FORMULA_IDS_DIR="$(mktemp -d "$WORK/formula-ids-XXXXXX")"
        # `|| true` on both snapshots (that gate's own shape): an
        # empty/first-use collection makes grep find zero matches (exit 1),
        # which is a legitimate "before" state, not a script-ending error
        # under this file's `set -e` -- the actual pass/fail signal is the
        # SEPARATE set-diff + extractor-identity assert below, never these
        # snapshot lines' own exit status.
        _nx store list --collection "$FORMULA_COLLECTION" 2>/dev/null \
            | grep -oE '\b[0-9a-f]{64}\b' > "$FORMULA_IDS_DIR/before" || true
        # F34 (nexus-7t3w1): _nx runs `env -i` with the virgin HOME, so MinerU's weight cache must be
        # empty here, and the index below must fetch the weights as its own step before any page.
        [ ! -e "$HOME_DIR/.cache/huggingface/hub/models--opendatalab--PDF-Extract-Kit-1.0" ] \
            || _fail "the virgin HOME already holds MinerU's pipeline weights before the first index, so the F34 weight-fetch step cannot be proven (F34)"
        # F35 (nexus-7t3w1): the same for nexus's own copy (a seeded $FRESH_MVV_CACHE could carry it).
        [ ! -e "$HOME_DIR/.cache/nexus/mineru" ] \
            || _fail "the virgin HOME already holds nexus's MinerU weights ($HOME_DIR/.cache/nexus/mineru) before the first index, so the F35 asset fetch cannot be proven (F35)"
        if [ "$PUBLISHED_MODE" = 0 ]; then
            # F35: the candidate has no published tag to fetch from yet. Stage the pinned files with the release
            # script (from the laptop's or host's Hugging Face cache, else a pinned-revision download) and serve
            # them on an ephemeral port; the nx children get the URL through NX_MINERU_WEIGHTS_BASE_URL (_nx).
            # --published mode leaves it unset, so the real release tag is what is fetched.
            MINERU_ASSET_DIR="$WORK/mineru-assets"
            "$PROBE_PYTHON" "$REPO_ROOT/scripts/publish-mineru-weights.py" --stage-dir "$MINERU_ASSET_DIR" \
                >"$LOGS/mineru-stage.log" 2>&1 \
                || { tail -20 "$LOGS/mineru-stage.log" >&2; _fail "staging MinerU's pinned weights with scripts/publish-mineru-weights.py failed — see $LOGS/mineru-stage.log (F35)"; }
            "$PROBE_PYTHON" -u -m http.server 0 --bind 127.0.0.1 --directory "$MINERU_ASSET_DIR" \
                >"$LOGS/mineru-asset-server.log" 2>&1 &
            MINERU_ASSET_SERVER_PID=$!
            MINERU_ASSET_PORT=""
            for _ in $(seq 1 50); do
                MINERU_ASSET_PORT="$(_http_server_port < "$LOGS/mineru-asset-server.log")"
                [ -n "$MINERU_ASSET_PORT" ] && break
                sleep 0.2
            done
            [ -n "$MINERU_ASSET_PORT" ] \
                || _fail "the MinerU asset http server printed no port — see $LOGS/mineru-asset-server.log (F35)"
            MINERU_WEIGHTS_BASE_URL="http://127.0.0.1:$MINERU_ASSET_PORT"
            echo "  (MinerU weights staged in $MINERU_ASSET_DIR, served at $MINERU_WEIGHTS_BASE_URL)"
        fi
        if ! _nx index pdf "$FIXTURE_PDF" --extractor mineru --collection "$FORMULA_COLLECTION" \
                >"$LOGS/index-formula-pdf.log" 2>&1; then
            tail -20 "$LOGS/index-formula-pdf.log" >&2
            _fail "nx index pdf (MinerU path, $FORMULA_PDF_LAYER) exited non-zero — see $LOGS/index-formula-pdf.log (GH #1533 class)"
        fi
        F34_VERDICT="$(_f34_weights_fetch_verdict < "$LOGS/index-formula-pdf.log")"
        [ "$F34_VERDICT" = "OK" ] || _fail "${F34_VERDICT#FAIL|} — see $LOGS/index-formula-pdf.log (F34)"
        echo "  [ok] MinerU pipeline weights fetched as their own step before the first page (F34)"
        # F35: from the nexus asset, into nexus's own root, with Hugging Face never touched on the virgin HOME.
        compgen -G "$HOME_DIR/.cache/nexus/mineru/pipeline-*/.complete" >/dev/null \
            || _fail "no nexus MinerU weights root with a .complete marker under $HOME_DIR/.cache/nexus/mineru after the index (F35)"
        [ ! -e "$HOME_DIR/.cache/huggingface/hub/models--opendatalab--PDF-Extract-Kit-1.0" ] \
            || _fail "the virgin HOME's Hugging Face cache holds MinerU's weights after the index: they were fetched from Hugging Face, not the nexus asset (F35)"
        # F35: the MinerU parse ran from that root, not from some other source: the children's nexus mineru.json
        # exists and names it. (The index's own parse succeeded and extraction_method=mineru is checked below.)
        NEXUS_COMPLETE_MARKERS=( "$HOME_DIR"/.cache/nexus/mineru/pipeline-*/.complete )
        NEXUS_WEIGHTS_ROOT="$(dirname "${NEXUS_COMPLETE_MARKERS[0]}")"
        [ -f "$HOME_DIR/.cache/nexus/mineru/mineru.json" ] \
            || _fail "$HOME_DIR/.cache/nexus/mineru/mineru.json does not exist after the index: no MinerU child was pointed at the nexus root (F35)"
        MINERU_JSON_VERDICT="$(_f35_mineru_json_verdict "$NEXUS_WEIGHTS_ROOT" < "$HOME_DIR/.cache/nexus/mineru/mineru.json")"
        [ "$MINERU_JSON_VERDICT" = "OK" ] || _fail "${MINERU_JSON_VERDICT#FAIL|} (F35)"
        echo "  [ok] weights came from the nexus asset (${MINERU_WEIGHTS_BASE_URL:-the release tag}), not Hugging Face; the nexus mineru.json names the root (F35)"
        _nx store list --collection "$FORMULA_COLLECTION" 2>/dev/null \
            | grep -oE '\b[0-9a-f]{64}\b' > "$FORMULA_IDS_DIR/after" || true
        NEW_FORMULA_IDS="$(_new_chunk_ids "$FORMULA_IDS_DIR/before" "$FORMULA_IDS_DIR/after" || true)"
        FORMULA_CHUNK_ID="${NEW_FORMULA_IDS%%$'\n'*}"
        if [ -n "$FORMULA_CHUNK_ID" ]; then
            IDENT_VERDICT="$(_nx store get "$FORMULA_CHUNK_ID" --collection "$FORMULA_COLLECTION" 2>/dev/null | _extractor_identity_verdict)"
        else
            IDENT_VERDICT="FAIL|nx index pdf added no new chunk ids to $FORMULA_COLLECTION — nothing to verify extractor identity against"
        fi
        if [ "$IDENT_VERDICT" != "OK" ]; then
            echo "$IDENT_VERDICT" >&2
            _fail "extractor identity (mineru): ${IDENT_VERDICT#FAIL|} (GH #1533 class)"
        fi
        echo "  [ok] indexed chunk extraction_method=mineru (identity proven, $FORMULA_PDF_LAYER)"
    fi
fi

echo "── 9/10 generation install path on the virgin HOME (nexus-utpuw.19) ──"
# This gate installs via `uv pip install` into a scrubbed venv and never
# touches the tool layout, so it is unaffected by the generation change AND
# could not catch a regression in it — a gap in the one gate whose subject is
# the virgin journey. This leg closes it, and proves one thing nothing else
# does: that the WHEEL actually ships `nexus/_install/*.sh`. Every other test
# of `packaged_install_dir()` runs against an editable checkout, where that
# path exists because the repo does.
#
# It also restores a semantic assertion this arc lost by accident. Bead .19
# asks to re-point rehearse_chash_window.sh's TOOLPY canary
# ("install root satisfies running_from_tool_install", aborting with "the
# transition gate would never fire"). That file was DELETED by nexus-lgdel.l2
# on 2026-08-16 — its subject, the pre-cutover 32-hex window, died at L1 — and
# the assertion went with it. Every surviving reference in the suite mocks the
# predicate. The probe evaluates it against a REAL generation instead.
#
# Runs LAST of the substantive legs on purpose: it creates a second install
# tree (a generation plus shims) under the same virgin HOME, so putting it
# earlier would let it perturb legs whose subject is the venv install.
if [ "$PUBLISHED_MODE" = 1 ]; then
    # nexus-qfeez: leg 1's propagation wait proves ONE uv resolution saw this
    # release, not that this leg's separate `uv pip install` will: PyPI's
    # simple index is CDN-served and edges catch up at different times
    # (7.64.1, 7.65.0: "no version of conexus==X" here after legs 1-8 had
    # installed it). generation_install_probe.py therefore retries the real
    # installer on exactly that miss (bounded by the same
    # FRESH_MVV_PROPAGATION_* knobs as leg 1) and still fails on anything
    # else, or when the ceiling runs out. The two waits are independent, so
    # the combined worst case is leg 1's ceiling PLUS leg 9's (2 x 1800s by
    # default); the retry lines stream to the terminal (tee below) so that
    # wait never reads as a hang, and leg 9's seconds are folded into
    # PROPAGATION_WAIT_S in the final sentinel line.
    GEN_SOURCE="conexus==$EXPECTED_VERSION"
else
    GEN_SOURCE="$WHEEL"
fi
echo "  source: $GEN_SOURCE"
# nexus-2k66t.4.9 (Sam, 2026-10-23: install everything by default): the generation is built
# the way both one-line installers and the plugin's setup build it, with the `pdf` extra, so
# the probe's pdf branches (the opencv witness, the pdftext/pypdfium2 bound on the
# GENERATION, the receipt's extras) run in this gate. A slim leg follows (below) so the path
# a bare `uv tool install conexus`, the .mcpb bundle and `--slim` take stays covered.
GEN_EXTRAS="pdf"
# Streamed with tee, not redirected then cat'd at the end: a propagation wait
# here can run for up to the ceiling (nexus-qfeez) and a silent leg reads as a
# hang. `-u` keeps the probe's lines unbuffered through the pipe; pipefail
# (set above) carries the probe's own exit status past tee.
if ! "$PROBE_PYTHON" -u "$REPO_ROOT/tests/e2e/lib/generation_install_probe.py" \
        "$HOME_DIR" "$GEN_SOURCE" "$GEN_EXTRAS" 2>&1 | tee "$LOGS/generation-install.log"; then
    _fail "the generation install path failed on a virgin HOME — see the assertions above (nexus-utpuw.19)"
fi
if ! grep -q 'the generation.s PDF stack is pdf and the source spec asks for the pdf extra' "$LOGS/generation-install.log"; then
    _fail "the default generation leg did not prove a full install (the probe never reported a pdf stack) -- see $LOGS/generation-install.log (nexus-2k66t.4.9)"
fi
# Fold leg 9's propagation wait (if it waited at all) into the same datum leg
# 1 reports, so a release's wait distribution is not under-counted.
GEN_WAIT_S="$(sed -n 's/^generation install propagation wait: \([0-9][0-9]*\)s .*/\1/p' "$LOGS/generation-install.log")"
GEN_WAIT_S="${GEN_WAIT_S%%$'\n'*}"
if [ -n "$GEN_WAIT_S" ]; then
    PROPAGATION_WAIT_S=$(( ${PROPAGATION_WAIT_S:-0} + GEN_WAIT_S ))
fi

# ── leg 9b: the SLIM generation (nexus-2k66t.4.9) ──
# The default above installs everything; a bare `uv tool install conexus`, the .mcpb bundle
# and `--slim` arrive without the PDF stack and fetch it on the first PDF index. This builds
# that shape in its OWN virgin home (the probe flips `current` and writes shims, which must
# not disturb the home the journey used) and asserts the probe's slim branch: none of the
# five stack modules, no pdftext bound, the slim lock witnesses, a receipt without `pdf`.
# NX_MVV_SKIP_SLIM_LEG=1 skips it (a quick local rerun); the summary line just before the
# PASSED sentinel (which stays the last line) names the skip, so a skipped leg can never read
# as a covered one.
SLIM_LEG="ran"
if [ "${NX_MVV_SKIP_SLIM_LEG:-0}" = "1" ]; then
    SLIM_LEG="SKIPPED (NX_MVV_SKIP_SLIM_LEG=1)"
    echo "── 9b slim generation: SKIPPED (NX_MVV_SKIP_SLIM_LEG=1) ──"
else
    echo "── 9b slim generation (a bare install / --slim: no pdf extra) ──"
    SLIM_HOME="$WORK/slim-home"
    mkdir -p "$SLIM_HOME"
    GEN_EXTRAS=""
    if ! "$PROBE_PYTHON" -u "$REPO_ROOT/tests/e2e/lib/generation_install_probe.py" \
            "$SLIM_HOME" "$GEN_SOURCE" "$GEN_EXTRAS" 2>&1 | tee "$LOGS/generation-install-slim.log"; then
        _fail "the SLIM generation install path failed on a virgin HOME — see the assertions above (nexus-2k66t.4.9)"
    fi
    if ! grep -q 'the generation.s PDF stack is slim and the source spec does not ask for the pdf extra' "$LOGS/generation-install-slim.log"; then
        _fail "the slim generation leg did not prove a slim install (the probe never reported a slim stack) -- see $LOGS/generation-install-slim.log (nexus-2k66t.4.9)"
    fi
fi

echo "── 10/10 non-vacuity ──"
# The gate must never skip-pass: prove the substantive legs actually ran.
# nexus-1ktd5 item C: `test -s` alone only proves non-emptiness -- every
# log below already carries a real content assertion earlier in this
# script, so a bare `-s` check here was pure duplication that additionally
# let a log holding nothing but an uncaught traceback (a leg that exits 0
# despite a background-thread exception) read as fine. This calls
# _leg_log_is_substantive instead, which adds the one thing `-s` cannot: no
# unhandled Python traceback anywhere in the leg's own log.
LEGS_TO_CHECK="mcp-entrypoints.log init.log store.log store-reput.log search-reput.log index.log doctor.log resolver-bound.log generation-install.log"
[ "$SLIM_LEG" = "ran" ] && LEGS_TO_CHECK="$LEGS_TO_CHECK generation-install-slim.log"
if [ "$PUBLISHED_MODE" = 1 ]; then
    LEGS_TO_CHECK="install.log $LEGS_TO_CHECK"
else
    LEGS_TO_CHECK="build.log $LEGS_TO_CHECK"
fi
if [ "$FORMULA_PDF_CHECK_RAN" = 1 ]; then
    # mineru-doctor.log is deliberately NOT re-checked here: its real
    # assertion already ran and failed loud (_mineru_doctor_verdict, leg
    # 8c's formula-index block above) -- re-running it through
    # _leg_log_is_substantive's weaker non-empty/no-traceback test would
    # be pure duplication, exactly the shape nexus-1ktd5 item C already
    # replaced `test -s` for. index-formula-pdf.log is the one file that
    # ISN'T independently re-verified elsewhere (the chunk-id set-diff and
    # extractor-identity assertions read `nx store list`/`nx store get`
    # output directly, never this log), so it stays.
    LEGS_TO_CHECK="$LEGS_TO_CHECK index-formula-pdf.log"
fi
for f in $LEGS_TO_CHECK; do
    LEG_VERDICT="$(_leg_log_is_substantive "$LOGS/$f")"
    case "$LEG_VERDICT" in
        OK) : ;;
        FAIL\|*) _fail "leg log $f: ${LEG_VERDICT#FAIL|}" ;;
    esac
done

# nexus-0tqr7: measure the no-socket premise that lets $WORK sit under a long
# TMPDIR (macOS sun_path limit, see the comment at WORK's creation). The
# service is still up here, so a socket the journey opened would exist now.
NO_SOCKET_CENSUS="$(find "$WORK" -type s 2>/dev/null || true)"
if [ -n "$NO_SOCKET_CENSUS" ]; then
    _fail "the journey created a unix socket under \$WORK, breaking the no-socket premise that lets the work tree live under a long TMPDIR (macOS 104-byte sun_path limit): ${NO_SOCKET_CENSUS%%$'\n'*}"
fi

GATE_OK=1
# Pipe-free tail (nexus-i66g4/6zxfb/wbeyi class): take the first line via
# parameter expansion instead of `| head -1` -- under this script's
# `set -o pipefail`, a still-writing grep closed early by head risks its
# SIGPIPE being promoted over head's own (successful) exit status.
VERSION_ALL="$(_nx --version 2>/dev/null | grep -oE '[0-9]+\.[0-9]+\.[0-9]+')"
VERSION_STRING="${VERSION_ALL%%$'\n'*}"
# nexus-tt5vm review round 2 (Sam's data-point goal): on success this
# script's OWN $WORK (and every log under it, including
# propagation-probe.log's PROPAGATION_WAIT_S line) is deleted by the
# cleanup trap above -- the final sentinel line is the ONE thing every
# caller (a bare standalone run, or the release battery's own log
# capture) is guaranteed to still have. Append the data point there,
# never a new line, so the documented "literal sentinel on the last
# line" contract (this file's own header comment) still holds -- it is
# still that same line, with the datum folded in when the propagation
# branch fired, and omitted (not a fabricated "0s") when it never ran.
PROPAGATION_WAIT_SUFFIX=""
[ -n "$PROPAGATION_WAIT_S" ] && PROPAGATION_WAIT_SUFFIX=" [PROPAGATION_WAIT_S=$PROPAGATION_WAIT_S]"
[ "$FORMULA_PDF_CHECK_RAN" = 1 ] && FORMULA_PDF_STATUS="ran"
echo "FRESH-INSTALL MVV formula-PDF check (MinerU, $FORMULA_PDF_LAYER): $FORMULA_PDF_STATUS"
echo "FRESH-INSTALL MVV leg 9b (slim generation): $SLIM_LEG"
if [ "$PUBLISHED_MODE" = 1 ]; then
    echo "FRESH-INSTALL MVV PASSED — conexus $VERSION_STRING (PUBLISHED artifact, uv-tool resolution layer)$PROPAGATION_WAIT_SUFFIX$ENGINE_DRAFT_NOTE"
else
    echo "FRESH-INSTALL MVV PASSED — conexus $VERSION_STRING (LOCAL WHEEL, release-battery layer)$ENGINE_DRAFT_NOTE"
fi
