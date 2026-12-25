#!/usr/bin/env bash
# Behavioural test of cloud-client-path-gate.sh's leg B3 compare logic
# (nexus-20onx, round 3). The gate itself needs a cloud-mode box; the compare
# function does not. This extracts _ownerless_mode_verdict from the REAL script
# (never a copy), feeds it canned /v1/status bodies and checks the return code
# and the line it prints. It also checks the final-sentinel wiring: an
# unasserted mode must reach the PASSED line, and a violation must not.
#
# Prints "cloud_client_path_gate_b3_test.sh: N passed, M failed";
# tests/scripts/test_shell_suite_wiring.py holds the floor.
set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# The gate fragments this suite extracts call "$E2E_PYTHON", which the real gate sets by sourcing
# lib/python.sh at start; the extraction has no such preamble (nexus-u67ow).
# shellcheck source=lib/python.sh disable=SC1091
source "$HERE/lib/python.sh"
e2e_python_resolve || exit 2
GATE="$HERE/cloud-client-path-gate.sh"
NAME="cloud_client_path_gate_b3_test.sh"
PASS=0
FAIL=0

TMP="$(mktemp -d "${TMPDIR:-/tmp}/ccpg-b3-test.XXXXXX")"
trap 'rm -rf "$TMP"' EXIT

sed -n '/^_ownerless_mode_verdict() {/,/^}/p' "$GATE" > "$TMP/fn.sh"
# Anchored on the function's own shape, not a line count: it opens on its name line and the extraction
# must end on the closing brace (a function whose body moved or lost its end would fail here).
if [ "$(head -n 1 "$TMP/fn.sh")" != '_ownerless_mode_verdict() {' ] || [ "$(tail -n 1 "$TMP/fn.sh")" != '}' ]; then
  echo "[FAIL] _ownerless_mode_verdict not found or not closed in $GATE (extracted $(wc -l < "$TMP/fn.sh") lines)"
  echo "$NAME: 0 passed, 1 failed"
  exit 1
fi

# case <label> <want-rc> <want-text> <status-body> <expected-mode>
run_case() {
  local label="$1" want_rc="$2" want_text="$3" body="$4" expected="$5" out rc
  # shellcheck disable=SC1091
  out="$(source "$TMP/fn.sh"; _ownerless_mode_verdict "$body" "$expected")"
  rc=$?
  if [ "$rc" = "$want_rc" ] && [[ "$out" == *"$want_text"* ]]; then
    PASS=$((PASS + 1)); echo "[ok]   $label"
  else
    FAIL=$((FAIL + 1)); echo "[FAIL] $label: want rc=$want_rc text='$want_text', got rc=$rc"
    printf '%s\n' "$out" | sed 's/^/         /'
  fi
}

# A served /v1/status always carries embedding_mode; an engine before RDR-223 P3.2 has no mode field.
LOG='{"embedding_mode":"voyage","ownerless_write_mode":"log-only"}'
ENF='{"embedding_mode":"voyage","ownerless_write_mode":"enforce"}'
OLD='{"embedding_mode":"voyage"}'

run_case "expected log-only, engine log-only -> ok (0)" 0 "ok [B3]" "$LOG" log-only
run_case "expected enforce, engine enforce -> ok (0)" 0 "ok [B3]" "$ENF" enforce
run_case "expected log-only, engine enforce -> violation (1): the dangerous mis-wire" \
  1 "reports ownerless_write_mode='enforce', expected 'log-only'" "$ENF" log-only
run_case "expected enforce, engine log-only -> violation (1)" \
  1 "reports ownerless_write_mode='log-only', expected 'enforce'" "$LOG" enforce
run_case "expected set, engine reports no mode -> violation (1)" \
  1 "(absent)" "$OLD" log-only
run_case "expected set, status body unreadable -> violation (1)" \
  1 "no readable status body" "" enforce
run_case "expected set, status body is not JSON -> violation (1)" \
  1 "no readable status body" "<html>502</html>" log-only
# The skip-pass hole (critic H1): a live mode with no assertion must not pass.
run_case "expected UNSET, engine reports log-only -> violation (1), names the knob" \
  1 "NX_EXPECTED_OWNERLESS_WRITE_MODE is unset" "$LOG" ""
run_case "expected UNSET, engine reports enforce -> violation (1)" \
  1 "NX_EXPECTED_OWNERLESS_WRITE_MODE is unset" "$ENF" ""
run_case "expected UNSET, engine reports no mode -> not run (3)" \
  3 "NOT RUN [B3]" "$OLD" ""
# The unreadable-body hole (critic S4): with the variable unset, an edge failure must not read as "an
# engine with no mode" and let the gate print PASSED.
run_case "expected UNSET, status body empty (curl failed) -> violation (1), never not-run" \
  1 "no readable status body" "" ""
run_case "expected UNSET, edge 401 JSON error body -> violation (1)" \
  1 "no readable status body" '{"error":"unauthorized"}' ""
run_case "expected UNSET, edge 502 HTML page -> violation (1)" \
  1 "no readable status body" "<html>502 Bad Gateway</html>" ""
run_case "expected UNSET, JSON that is not an object -> violation (1)" \
  1 "no readable status body" '["embedding_mode"]' ""

# Leg J's compare logic (nexus-wbfpw.50): the reaper liveness verdict, extracted from the real script and
# fed canned /v1/status bodies with a fixed clock (13:00:00Z; limit = 3 x 3600 + 600 = 11400 s).
sed -n '/^_reaper_status_verdict() {/,/^}/p' "$GATE" > "$TMP/jfn.sh"
# Anchored on the closing PY heredoc line (the python body ends there, then the function's brace), so a
# truncated extraction cannot pass by being long enough.
if [ "$(head -n 1 "$TMP/jfn.sh")" != '_reaper_status_verdict() {' ] \
   || [ "$(sed -n 'x;$p' "$TMP/jfn.sh")" != 'PY' ] || [ "$(tail -n 1 "$TMP/jfn.sh")" != '}' ]; then
  echo "[FAIL] _reaper_status_verdict not found or not closed on its PY heredoc in $GATE (extracted $(wc -l < "$TMP/jfn.sh") lines)"
  echo "$NAME: $PASS passed, $((FAIL + 1)) failed"
  exit 1
fi
NOW="$("$E2E_PYTHON" -c "from datetime import datetime, timezone; print(int(datetime(2026, 10, 4, 13, 0, 0, tzinfo=timezone.utc).timestamp()))")"

# case <label> <want-rc> <want-text> <status-body>
run_j() {
  local label="$1" want_rc="$2" want_text="$3" body="$4" out rc
  # shellcheck disable=SC1091
  out="$(source "$TMP/jfn.sh"; _reaper_status_verdict "$body" "$NOW")"
  rc=$?
  if [ "$rc" = "$want_rc" ] && [[ "$out" == *"$want_text"* ]]; then
    PASS=$((PASS + 1)); echo "[ok]   $label"
  else
    FAIL=$((FAIL + 1)); echo "[FAIL] $label: want rc=$want_rc text='$want_text', got rc=$rc"
    printf '%s\n' "$out" | sed 's/^/         /'
  fi
}
# reaper_body <enabled> <interval> <budget> <last-json> <failed-json> [<last_pass-json>]
reaper_body() {
  local lp='{"tenants_visited":3,"tenants_errored":0,"tenants_refused":0,"tenants_empty":1}'
  [ "$#" -ge 6 ] && lp="$6"
  printf '{"embedding_mode":"voyage","reaper":{"enabled":%s,"interval_seconds":%s,"wall_clock_budget_seconds":%s,"last_completed_pass_at":%s,"failed_passes_total":%s,"last_pass":%s}}' \
    "$1" "$2" "$3" "$4" "$5" "$lp"
}

run_j "J: enabled, fresh pass, no failures -> ok (0)" 0 "ok [J]" \
  "$(reaper_body true 3600 600 '"2026-10-04T12:30:00Z"' 0)"
run_j "J: a pass exactly at the limit (three intervals plus the budget) -> ok (0)" 0 "ok [J]" \
  "$(reaper_body true 3600 600 '"2026-10-04T09:50:00Z"' 0)"
run_j "J: a pass one second past the limit -> violation (1)" 1 "more than 3 intervals" \
  "$(reaper_body true 3600 600 '"2026-10-04T09:49:59Z"' 0)"
run_j "J: a stale pass (12 h) -> violation (1)" 1 "the reaper may be dead" \
  "$(reaper_body true 3600 600 '"2026-10-04T01:00:00Z"' 0)"
run_j "J: the limit reads interval and budget from the object (900 s + 0 budget, pass 4 intervals ago) -> violation (1)" \
  1 "more than 3 intervals of 900s" "$(reaper_body true 900 0 '"2026-10-04T12:00:00Z"' 0)"
run_j "J: no completed pass yet (null) -> violation (1)" 1 "has made no completed pass" \
  "$(reaper_body true 3600 600 null 0)"
run_j "J: an unparseable pass time -> violation (1)" 1 "not an ISO-8601 instant" \
  "$(reaper_body true 3600 600 '"yesterday"' 0)"
run_j "J: failed_passes_total 2 -> violation (1)" 1 "failed_passes_total is 2" \
  "$(reaper_body true 3600 600 '"2026-10-04T12:30:00Z"' 2)"
run_j "J: a nonzero failed_passes_total is called a since-boot counter, not a live outage" 1 "since-boot counter" \
  "$(reaper_body true 3600 600 '"2026-10-04T12:30:00Z"' 1)"
run_j "J: last_pass.tenants_errored 2 -> violation (1)" 1 "last_pass.tenants_errored is 2" \
  "$(reaper_body true 3600 600 '"2026-10-04T12:30:00Z"' 0 '{"tenants_visited":3,"tenants_errored":2,"tenants_refused":0,"tenants_empty":1}')"
run_j "J: last_pass.tenants_errored absent -> violation (1)" 1 "last_pass.tenants_errored is None" \
  "$(reaper_body true 3600 600 '"2026-10-04T12:30:00Z"' 0 '{"tenants_visited":3}')"
run_j "J: last_pass null despite a completed pass -> violation (1)" 1 "reaper.last_pass is None" \
  "$(reaper_body true 3600 600 '"2026-10-04T12:30:00Z"' 0 null)"
run_j "J: the ok line prints the last_pass counts" 0 "last_pass visited=3 errored=0 refused=0 empty=1" \
  "$(reaper_body true 3600 600 '"2026-10-04T12:30:00Z"' 0)"
run_j "J: failed_passes_total absent -> violation (1)" 1 "failed_passes_total is None" \
  '{"embedding_mode":"voyage","reaper":{"enabled":true,"interval_seconds":3600,"wall_clock_budget_seconds":600,"last_completed_pass_at":"2026-10-04T12:30:00Z"}}'
run_j "J: reaper disabled -> violation (1), never not-applicable" 1 "reaper.enabled is False" \
  "$(reaper_body false 3600 600 '"2026-10-04T12:30:00Z"' 0)"
run_j "J: {\"enabled\":false} alone -> violation (1)" 1 "reaper.enabled is False" \
  '{"embedding_mode":"voyage","reaper":{"enabled":false}}'
run_j "J: reaper key absent (an engine before it, or an edge that strips it) -> violation (1)" \
  1 "no \`reaper\` object" "$OLD"
run_j "J: reaper is not an object -> violation (1)" 1 "no \`reaper\` object" \
  '{"embedding_mode":"voyage","reaper":"enabled"}'
run_j "J: a boolean interval is not an integer -> violation (1)" 1 "interval_seconds is True" \
  "$(reaper_body true true 600 '"2026-10-04T12:30:00Z"' 0)"
run_j "J: status body unreadable (curl failed) -> violation (1)" 1 "no readable status body" ""
run_j "J: status body is an edge HTML page -> violation (1)" 1 "no readable status body" "<html>502 Bad Gateway</html>"
run_j "J: an edge 401 JSON error body -> violation (1)" 1 "no readable status body" '{"error":"unauthorized"}'

# Leg K's judge, _edge_expect, extracted from the real script: a status code first, then the engine's OWN
# words. An edge or WAF can answer a 400 with a JSON {"error": ...} of its own, so a 400 probe passes only
# when the error string carries the fragment the engine's handler writes (nexus-wbfpw.50 review, I2).
sed -n '/^_edge_expect() {/,/^}/p' "$GATE" > "$TMP/efn.sh"
if [ "$(head -n 1 "$TMP/efn.sh")" != '_edge_expect() {' ] \
   || [ "$(sed -n 'x;$p' "$TMP/efn.sh")" != 'PY' ] || [ "$(tail -n 1 "$TMP/efn.sh")" != '}' ]; then
  echo "[FAIL] _edge_expect not found or not closed on its PY heredoc in $GATE (extracted $(wc -l < "$TMP/efn.sh") lines)"
  echo "$NAME: $PASS passed, $((FAIL + 1)) failed"
  exit 1
fi
# run_e <label> <want-rc> <want-text> <code> <body> <expect-args...>
run_e() {
  local label="$1" want_rc="$2" want_text="$3" code="$4" body="$5" out rc
  shift 5
  # shellcheck disable=SC1091,SC2034
  out="$(K_COLLECTION="knowledge__ccpg-unregistered-1-2__voyage-context-3__v1"; EDGE_CODE="$code"; EDGE_BODY="$body"
         source "$TMP/efn.sh"; _edge_expect "$@" 2>&1)"
  rc=$?
  if [ "$rc" = "$want_rc" ] && [[ "$out" == *"$want_text"* ]]; then
    PASS=$((PASS + 1)); echo "[ok]   $label"
  else
    FAIL=$((FAIL + 1)); echo "[FAIL] $label: want rc=$want_rc text='$want_text', got rc=$rc"
    printf '%s\n' "$out" | sed 's/^/         /'
  fi
}
run_e "E: 400 carrying the engine's message fragment -> ok" 0 "ok [K5]" 400 \
  '{"error":"missing required field: collection"}' K5 400 error "missing required field: collection"
run_e "E: 400 with an edge's own JSON error -> violation (the request may never have reached the engine)" 1 "expected it to contain the engine's" \
  400 '{"error":"Request blocked by security policy"}' K5 400 error "missing required field: collection"
run_e "E: 400 with an edge HTML page -> violation" 1 "not a JSON object" 400 '<html>400 Bad Request</html>' \
  K5 400 error "missing required field: collection"
run_e "E: the wrong status (403 from a WAF) -> violation" 1 "HTTP 403, expected 400" 403 \
  '{"error":"missing required field: collection"}' K5 400 error "missing required field: collection"
run_e "E: an error probe that names no fragment -> violation, never a pass on any error string" 1 "must name the engine message fragment" \
  400 '{"error":"anything"}' K5 400 error
run_e "E: the engine's exact 404 body -> ok" 0 "ok [K1]" 404 '{"error":"not found"}' K1 404 notfound
run_e "E: an edge's own 404 JSON -> violation" 1 "expected exactly the engine's" 404 '{"error":"Not Found","message":"no route"}' \
  K1 404 notfound
run_e "E: 422 with reason unregistered_collection -> ok" 0 "ok [K2]" 422 \
  '{"error":"collection is not registered","reason":"unregistered_collection"}' K2 422 unregistered
run_e "E: 422 without the reason key -> violation" 1 "reason is None" 422 '{"error":"unprocessable"}' K2 422 unregistered
run_e "E: 200 empty reapable page in the engine's shape -> ok" 0 "ok [K8]" 200 \
  '{"collection":"knowledge__ccpg-unregistered-1-2__voyage-context-3__v1","grace_seconds":null,"returned":0,"next_after":null,"chunks":[]}' \
  K8 200 reapable_empty

# Leg L's judge, _route_probe_verdict, extracted from the real script (nexus-tu8wp.3): the per-collection search
# route read through the edge. A route-serving engine answers a refused request with 400 and its own JSON error;
# an older engine answers with its generic 404 JSON; everything else is named for what the client does with it.
sed -n '/^_route_probe_verdict() {/,/^}/p' "$GATE" > "$TMP/lfn.sh"
if [ "$(head -n 1 "$TMP/lfn.sh")" != '_route_probe_verdict() {' ] \
   || [ "$(sed -n 'x;$p' "$TMP/lfn.sh")" != 'PY' ] || [ "$(tail -n 1 "$TMP/lfn.sh")" != '}' ]; then
  echo "[FAIL] _route_probe_verdict not found or not closed on its PY heredoc in $GATE (extracted $(wc -l < "$TMP/lfn.sh") lines)"
  echo "$NAME: $PASS passed, $((FAIL + 1)) failed"
  exit 1
fi
# run_l <label> <want-rc> <want-text> <code> <body> <fragment> [<expected>]
run_l() {
  local label="$1" want_rc="$2" want_text="$3" code="$4" body="$5" fragment="$6" expected="${7:-}" out rc
  # shellcheck disable=SC1091
  out="$(source "$TMP/lfn.sh"; _route_probe_verdict L1 "$code" "$body" "$fragment" "$expected")"
  rc=$?
  if [ "$rc" = "$want_rc" ] && [[ "$out" == *"$want_text"* ]]; then
    PASS=$((PASS + 1)); echo "[ok]   $label"
  else
    FAIL=$((FAIL + 1)); echo "[FAIL] $label: want rc=$want_rc text='$want_text', got rc=$rc"
    printf '%s\n' "$out" | sed 's/^/         /'
  fi
}
FRAG_K="per_collection_k must be in 1.."
FRAG_LIM="limit must be in 1.."
BAD_K='{"error":"per_collection_k must be in 1..300, got 0"}'
NOTFOUND='{"error":"not found"}'
run_l "L: a route-serving engine's 400 carrying its message -> served (0)" 0 "ok [L1]: route served" 400 "$BAD_K" "$FRAG_K"
run_l "L: the limit probe's 400 -> served (0)" 0 "route served" 400 '{"error":"limit must be in 1..1200, got 1201"}' "$FRAG_LIM"
run_l "L: the engine's own 404 JSON, nothing asserted -> NOT SERVED (3), says what the client does" 3 "NOT SERVED [L1]" 404 "$NOTFOUND" "$FRAG_K"
run_l "L: ... and it names the fall back to the batched path" 3 "falls back to the batched path" 404 "$NOTFOUND" "$FRAG_K"
run_l "L: the engine's 404 with served expected -> violation (1)" 1 "predates engine-service-v0.1.147" 404 "$NOTFOUND" "$FRAG_K" served
run_l "L: the engine's 404 with absent expected -> asserted absent (4)" 4 "route absent as expected" 404 "$NOTFOUND" "$FRAG_K" absent
run_l "L: a served route with absent expected -> violation (1)" 1 "NX_EXPECTED_SEARCH_PER_COLLECTION_ROUTE=absent" 400 "$BAD_K" "$FRAG_K" absent
run_l "L: a served route with served expected -> served (0)" 0 "route served" 400 "$BAD_K" "$FRAG_K" served
run_l "L: an edge's own 404 JSON -> violation (1), not taken for the engine's" 1 "expected exactly the engine's" 404 \
  '{"message":"Not Found"}' "$FRAG_K"
run_l "L: an edge 404 HTML page -> violation (1)" 1 "expected exactly the engine's" 404 '<html>404</html>' "$FRAG_K"
run_l "L: a 400 with an edge's own JSON error -> violation (1): the request may never have reached the engine" 1 \
  "expected it to contain the engine's" 400 '{"error":"Request blocked by security policy"}' "$FRAG_K"
run_l "L: a 400 HTML page -> violation (1)" 1 "not a JSON object" 400 '<html>400</html>' "$FRAG_K"
run_l "L: 403 (a WAF or edge refusal) -> violation (1), names the silent 10-minute fall back" 1 "silently inert" 403 \
  '{"message":"Forbidden"}' "$FRAG_K"
run_l "L: 405 -> violation (1), same class" 1 "route-absent and runs the batched path for 10 minutes" 405 '' "$FRAG_K"
run_l "L: 501 -> violation (1), same class" 1 "route-absent and runs the batched path for 10 minutes" 501 '' "$FRAG_K"
run_l "L: 500 -> violation (1), names the 60 s fall back" 1 "falls back to the batched path for 60 s" 500 '{"error":"internal"}' "$FRAG_K"
run_l "L: 502 -> violation (1), a failed model group" 1 "reports the whole model group as failed" 502 '<html>Bad Gateway</html>' "$FRAG_K"
run_l "L: 503 -> violation (1)" 1 "reports the whole model group as failed" 503 '{"error":"busy"}' "$FRAG_K"
run_l "L: a refused request answered 200 -> violation (1)" 1 "was not answered like one" 200 '{"results":[]}' "$FRAG_K"
run_l "L: curl failure (000) -> violation (1)" 1 "was not answered like one" 000 '' "$FRAG_K"
run_l "L: a probe that names no fragment -> violation (1), never a pass on any 400" 1 "must name the engine message fragment" \
  400 "$BAD_K" ""

# Leg M's judges (nexus-tjyzn, nexus-mz9jv, nexus-92q1p), extracted from the real script: the mode decides whether
# "not served" is a violation, so these pin the non-vacuity rule: from the engine release that carries the surfaces,
# a leg that observed nothing cannot pass.
: > "$TMP/mfn.sh"
for fn in _surfaces_mode _surface_verdict _embeddings_verdict; do
  sed -n "/^${fn}() {/,/^}/p" "$GATE" > "$TMP/one.sh"
  if [ "$(head -n 1 "$TMP/one.sh")" != "${fn}() {" ] || [ "$(tail -n 1 "$TMP/one.sh")" != '}' ]; then
    echo "[FAIL] $fn not found or not closed in $GATE (extracted $(wc -l < "$TMP/one.sh") lines)"
    echo "$NAME: $PASS passed, $((FAIL + 1)) failed"
    exit 1
  fi
  cat "$TMP/one.sh" >> "$TMP/mfn.sh"
done
run_m() {  # <label> <want-rc> <want-text> <command...>
  local label="$1" want_rc="$2" want_text="$3" out rc
  shift 3
  # shellcheck disable=SC1091
  out="$(source "$TMP/mfn.sh"; "$@")"
  rc=$?
  if [ "$rc" = "$want_rc" ] && [[ "$out" == *"$want_text"* ]]; then
    PASS=$((PASS + 1)); echo "[ok]   $label"
  else
    FAIL=$((FAIL + 1)); echo "[FAIL] $label: want rc=$want_rc text='$want_text', got rc=$rc"
    printf '%s\n' "$out" | sed 's/^/         /'
  fi
}
run_m "M mode: engine below the minimum, nothing asserted -> auto-old" 0 "auto-old" _surfaces_mode '{"release_version":"0.1.151"}' "" 0.1.152
run_m "M mode: engine at the minimum -> strict" 0 "strict" _surfaces_mode '{"release_version":"0.1.152"}' "" 0.1.152
run_m "M mode: engine above the minimum -> strict" 0 "strict" _surfaces_mode '{"release_version":"0.1.160"}' "" 0.1.152
run_m "M mode: 0.1.99 sorts below 0.1.152 numerically, not as text" 0 "auto-old" _surfaces_mode '{"release_version":"0.1.99"}' "" 0.1.152
run_m "M mode: an unparseable release_version is strict, never given the old-engine allowance" 0 "strict" _surfaces_mode '{"release_version":"dev"}' "" 0.1.152
run_m "M mode: a body that is not JSON is strict" 0 "strict" _surfaces_mode '<html>' "" 0.1.152
run_m "M mode: served asserted on an old engine -> strict" 0 "strict" _surfaces_mode '{"release_version":"0.1.151"}' served 0.1.152
run_m "M mode: absent asserted on a new engine -> absent" 0 "absent" _surfaces_mode '{"release_version":"0.1.160"}' absent 0.1.152

# Fixtures for M1/M2: a routing listing of 40 rows (well over 1 KiB), gzipped; an old engine's full rows.
"$E2E_PYTHON" - "$TMP" <<'PY'
import gzip, json, sys
d = sys.argv[1]
routing = [{"name": "code__own%02d__bge-base-en-v15-768__v1" % i, "content_type": "code", "owner_id": "own%02d" % i,
            "embedding_model": "bge-base-en-v15-768", "lifecycle_state": "live"} for i in range(40)]
full = [dict(r, dim=768, count=10 + i, stored_count=12 + i) for i, r in enumerate(routing)]
small = routing[:2]
for name, doc in (("routing", routing), ("full", full), ("small", small)):
    raw = json.dumps(doc).encode()
    open("%s/%s.json" % (d, name), "wb").write(raw)
    open("%s/%s.gz" % (d, name), "wb").write(gzip.compress(raw))
open(d + "/hdr.gzip", "w").write("HTTP/2 200\r\ncontent-type: application/json\r\ncontent-encoding: gzip\r\n\r\n")
open(d + "/hdr.plain", "w").write("HTTP/2 200\r\ncontent-type: application/json\r\n\r\n")
open(d + "/hdr.cf", "w").write("HTTP/2 200\r\ncontent-type: application/json\r\nx-cache: Miss from cloudfront\r\nvia: 1.1 abc.cloudfront.net (CloudFront)\r\nx-amz-cf-id: Zm9v\r\n\r\n")
open(d + "/hdr.cfvia", "w").write("HTTP/2 200\r\ncontent-type: application/json\r\nvia: 1.1 abc.cloudfront.net (CloudFront)\r\n\r\n")
open(d + "/hdr.cfgzip", "w").write("HTTP/2 200\r\ncontent-type: application/json\r\ncontent-encoding: gzip\r\nx-amz-cf-id: Zm9v\r\n\r\n")
open(d + "/other.gz", "wb").write(gzip.compress(json.dumps(routing[:5]).encode()))
open(d + "/bad.gz", "wb").write(b"not gzip at all")
open(d + "/page.html", "w").write("<html>403</html>")
PY
R="$TMP/routing.json"; G="$TMP/routing.gz"
run_m "M1: gzip served, decodes to the identity listing -> ok (0)" 0 "ok [M1]" _surface_verdict gzip "$R" "$G" "$TMP/hdr.gzip" strict
run_m "M1: ... also in auto-old mode (a new engine on an old floor)" 0 "ok [M1]" _surface_verdict gzip "$R" "$G" "$TMP/hdr.gzip" auto-old
run_m "M1: strict, the response has no Content-Encoding -> violation (1): the engine must compress" 1 "must serve this" _surface_verdict gzip "$R" "$R" "$TMP/hdr.plain" strict
run_m "M1: auto-old, no Content-Encoding -> NOT SERVED (3)" 3 "NOT SERVED [M1]" _surface_verdict gzip "$R" "$R" "$TMP/hdr.plain" auto-old
run_m "M1: strict, uncompressed through CloudFront (x-amz-cf-id) -> KNOWN-EDGE (4), not a violation (nexus-qbszl)" 4 "KNOWN-EDGE [M1]" _surface_verdict gzip "$R" "$R" "$TMP/hdr.cf" strict
run_m "M1: strict, uncompressed through CloudFront (via only) -> KNOWN-EDGE (4)" 4 "KNOWN-EDGE [M1]" _surface_verdict gzip "$R" "$R" "$TMP/hdr.cfvia" strict
run_m "M1: auto-old, uncompressed through CloudFront -> KNOWN-EDGE (4)" 4 "KNOWN-EDGE [M1]" _surface_verdict gzip "$R" "$R" "$TMP/hdr.cf" auto-old
run_m "M1: absent asserted, uncompressed through CloudFront -> NOT SERVED (3), the old-engine assertion holds" 3 "NOT SERVED [M1]" _surface_verdict gzip "$R" "$R" "$TMP/hdr.cf" absent
run_m "M1: strict, gzip served through CloudFront -> ok (0), the known-edge branch never masks a pass" 0 "ok [M1]" _surface_verdict gzip "$R" "$G" "$TMP/hdr.cfgzip" strict
run_m "M1: strict, CloudFront gzip over a body that does not gunzip -> violation (1)" 1 "does not gunzip" _surface_verdict gzip "$R" "$TMP/bad.gz" "$TMP/hdr.cfgzip" strict
run_m "M1: strict, a body below 1 KiB cannot exercise gzip -> violation (1), never a skip" 1 "no read-only route" _surface_verdict gzip "$TMP/small.json" "$TMP/small.gz" "$TMP/hdr.gzip" strict
run_m "M1: strict, Content-Encoding gzip over a body that does not gunzip -> violation (1)" 1 "does not gunzip" _surface_verdict gzip "$R" "$TMP/bad.gz" "$TMP/hdr.gzip" strict
run_m "M1: strict, the gzip response decodes to a different listing -> violation (1)" 1 "different listing" _surface_verdict gzip "$R" "$TMP/other.gz" "$TMP/hdr.gzip" strict
run_m "M1: absent asserted but gzip served -> violation (1)" 1 "NX_EXPECTED_ENGINE_SURFACES=absent" _surface_verdict gzip "$R" "$G" "$TMP/hdr.gzip" absent
run_m "M1: absent asserted, not served -> NOT SERVED (3)" 3 "NOT SERVED [M1]" _surface_verdict gzip "$R" "$R" "$TMP/hdr.plain" absent
run_m "M1: an edge HTML page as the identity body -> violation (1)" 1 "did not answer a non-empty JSON list" _surface_verdict gzip "$TMP/page.html" "$G" "$TMP/hdr.gzip" strict
run_m "M2: routing rows, no counts -> ok (0)" 0 "ok [M2]" _surface_verdict routing "$R" "$G" "$TMP/hdr.gzip" strict
run_m "M2: strict, an engine that ignored fields=routing (full rows) -> violation (1)" 1 "ignored fields=routing" _surface_verdict routing "$TMP/full.json" "$TMP/full.gz" "$TMP/hdr.plain" strict
run_m "M2: auto-old, full rows -> NOT SERVED (3)" 3 "NOT SERVED [M2]" _surface_verdict routing "$TMP/full.json" "$TMP/full.gz" "$TMP/hdr.plain" auto-old
run_m "M2: an empty listing -> violation (1), never a pass on nothing" 1 "non-empty JSON list" _surface_verdict routing <(printf '[]') "$G" "$TMP/hdr.gzip" strict
EMB_OK='{"collection":"c","rows":2,"embedding_dim":768,"vector_lens":[3072,3072]}'
run_m "M3: every row carries a dim*4 vector -> ok (0)" 0 "ok [M3]" _embeddings_verdict "$EMB_OK" strict
run_m "M3: strict, rows without vectors or echo -> violation (1)" 1 "must serve include_embeddings" _embeddings_verdict '{"collection":"c","rows":2,"embedding_dim":null,"vector_lens":[null,null]}' strict
run_m "M3: auto-old, rows without vectors or echo -> NOT SERVED (3)" 3 "NOT SERVED [M3]" _embeddings_verdict '{"collection":"c","rows":2,"embedding_dim":null,"vector_lens":[null,null]}' auto-old
run_m "M3: strict, one row missing its vector -> violation (1)" 1 "1 of 2 rows carry a vector" _embeddings_verdict '{"collection":"c","rows":2,"embedding_dim":768,"vector_lens":[3072,null]}' strict
run_m "M3: strict, a vector of the wrong width -> violation (1)" 1 "expected embedding_dim * 4" _embeddings_verdict '{"collection":"c","rows":1,"embedding_dim":768,"vector_lens":[1024]}' strict
run_m "M3: no rows at all -> violation (1), a live collection must return rows" 1 "nothing to carry a vector" _embeddings_verdict '{"collection":"c","rows":0,"embedding_dim":768,"vector_lens":[]}' strict
run_m "M3: absent asserted but served -> violation (1)" 1 "NX_EXPECTED_ENGINE_SURFACES=absent" _embeddings_verdict "$EMB_OK" absent

# Wiring: the not-run state reaches the final sentinel, a violation is a leg
# failure, and the function is called with the bearer-resolved status body.
# Leg O's compare logic (nexus-kyvfj): reranker_available on the status body.
sed -n '/^_reranker_status_verdict() {/,/^}/p' "$GATE" > "$TMP/ofn.sh"
if [ "$(head -n 1 "$TMP/ofn.sh")" != '_reranker_status_verdict() {' ] \
   || [ "$(sed -n 'x;$p' "$TMP/ofn.sh")" != 'PY' ] || [ "$(tail -n 1 "$TMP/ofn.sh")" != '}' ]; then
  echo "[FAIL] _reranker_status_verdict not found or not closed on its PY heredoc in $GATE"
  echo "$NAME: $PASS passed, $((FAIL + 1)) failed"
  exit 1
fi
run_o() {
  local label="$1" want_rc="$2" want_text="$3" body="$4" out rc
  # shellcheck disable=SC1091
  out="$(source "$TMP/ofn.sh"; _reranker_status_verdict "$body")"
  rc=$?
  if [ "$rc" = "$want_rc" ] && [[ "$out" == *"$want_text"* ]]; then
    PASS=$((PASS + 1)); echo "[ok]   $label"
  else
    FAIL=$((FAIL + 1)); echo "[FAIL] $label: want rc=$want_rc text='$want_text', got rc=$rc"
    printf '%s\n' "$out" | sed 's/^/         /'
  fi
}
run_o "O: reranker_available true -> ok (0)" 0 "ok [O]" \
  '{"embedding_mode":"voyage","reranker":"voyage-rerank-2.5","reranker_available":true}'
run_o "O: reranker_available false -> violation (1)" 1 "expected true" \
  '{"embedding_mode":"voyage","reranker":"voyage-rerank-2.5","reranker_available":false}'
run_o "O: key absent (an edge strips it) -> violation (1)" 1 "carries no \`reranker_available\`" \
  '{"embedding_mode":"voyage","reranker":"voyage-rerank-2.5"}'
run_o "O: a string 'true' is not true -> violation (1)" 1 "expected true" \
  '{"embedding_mode":"voyage","reranker_available":"true"}'
run_o "O: edge 502 page -> violation (1)" 1 "no readable status body" "<html>502 Bad Gateway</html>"

check_wiring() {
  local label="$1" pattern="$2"
  if grep -Eq -- "$pattern" "$GATE"; then
    PASS=$((PASS + 1)); echo "[ok]   $label"
  else
    FAIL=$((FAIL + 1)); echo "[FAIL] $label: /$pattern/ not found in $GATE"
  fi
}
check_wiring "B3 return 3 sets B3_NOT_RUN" '3\) echo "  \$B3_LINE"; B3_NOT_RUN=1'
check_wiring "B3 violation is a leg failure" '\*\) _leg_fail "\$B3_LINE"'
check_wiring "B3b return 3 sets B3B_NOT_RUN" '3\) echo "  \$B3B_LINE"; B3B_NOT_RUN=1'
check_wiring "B3b violation is a leg failure" '\*\) _leg_fail "\$B3B_LINE"'
check_wiring "B3b is judged on the status body leg B fetched" 'B3B_LINE="\$\(_chunk_key_mode_verdict "\$STATUS_BODY" "\$NX_EXPECTED_CHUNK_KEY_CHECK_MODE"\)"'
check_wiring "the PASSED line carries the unasserted chunk-key mode note" 'PASS_NOTE="\$\{PASS_NOTE:\+\$PASS_NOTE; \}chunk-key check mode NOT asserted: B3b not run"'
# Leg B3b (RDR-236 Phase 4 Step 2c, nexus-6pfgb.66): the chunk-key allow-list's mode, the twin of B3.
sed -n '/^_chunk_key_mode_verdict() {/,/^}/p' "$GATE" > "$TMP/ckfn.sh"
if [ "$(head -n 1 "$TMP/ckfn.sh")" != '_chunk_key_mode_verdict() {' ] || [ "$(tail -n 1 "$TMP/ckfn.sh")" != '}' ]; then
  echo "[FAIL] _chunk_key_mode_verdict not found or not closed in $GATE (extracted $(wc -l < "$TMP/ckfn.sh") lines)"
  echo "$NAME: $PASS passed, $((FAIL + 1)) failed"
  exit 1
fi
run_ck() {
  local label="$1" want_rc="$2" want_text="$3" body="$4" expected="$5" out rc
  # shellcheck disable=SC1091
  out="$(source "$TMP/ckfn.sh"; _chunk_key_mode_verdict "$body" "$expected")"
  rc=$?
  if [ "$rc" = "$want_rc" ] && [[ "$out" == *"$want_text"* ]]; then
    PASS=$((PASS + 1)); echo "[ok]   $label"
  else
    FAIL=$((FAIL + 1)); echo "[FAIL] $label: want rc=$want_rc text='$want_text', got rc=$rc"
    printf '%s\n' "$out" | sed 's/^/         /'
  fi
}
CK_LOG='{"embedding_mode":"voyage","chunk_key_check_mode":"log-only"}'
CK_ENF='{"embedding_mode":"voyage","chunk_key_check_mode":"enforce"}'
CK_OLD='{"embedding_mode":"voyage","ownerless_write_mode":"enforce"}'
run_ck "B3b: expected log-only, engine log-only -> ok (0)" 0 "ok [B3b]" "$CK_LOG" log-only
run_ck "B3b: expected enforce, engine enforce -> ok (0)" 0 "ok [B3b]" "$CK_ENF" enforce
run_ck "B3b: expected log-only, engine enforce -> violation (1): the dangerous mis-wire" \
  1 "reports chunk_key_check_mode='enforce', expected 'log-only'" "$CK_ENF" log-only
run_ck "B3b: expected enforce, engine log-only -> violation (1)" \
  1 "reports chunk_key_check_mode='log-only', expected 'enforce'" "$CK_LOG" enforce
run_ck "B3b: expected set, engine reports no chunk-key mode -> violation (1)" 1 "(absent)" "$CK_OLD" enforce
run_ck "B3b: expected set, status body unreadable -> violation (1)" 1 "no readable status body" "" enforce
run_ck "B3b: expected UNSET, engine reports a mode -> violation (1), names the knob" \
  1 "NX_EXPECTED_CHUNK_KEY_CHECK_MODE is unset" "$CK_LOG" ""
run_ck "B3b: expected UNSET, engine reports no chunk-key mode -> not run (3)" 3 "NOT RUN [B3b]" "$CK_OLD" ""
run_ck "B3b: expected UNSET, status body empty (curl failed) -> violation (1), never not-run" \
  1 "no readable status body" "" ""

check_wiring "J is judged on the status body leg B fetched" 'J_LINE="\$\(_reaper_status_verdict "\$STATUS_BODY"\)"'
check_wiring "O is judged on the status body leg B fetched" 'O_LINE="\$\(_reranker_status_verdict "\$STATUS_BODY"\)"'
check_wiring "J violation is a leg failure" '_leg_fail "\$J_LINE"'
check_wiring "the leg battery expects 13 legs (A B C+D E F H I J K L M N O)" '^EXPECTED_LEGS=13$'
check_wiring "L runs each probe through _route_probe, which judges with the real _route_probe_verdict and the expectation env" \
  'line="\$\(_route_probe_verdict "\$label" "\$EDGE_CODE" "\$EDGE_BODY" "\$fragment" "\$NX_EXPECTED_SEARCH_PER_COLLECTION_ROUTE"\)" \|\| rc=\$\?'
check_wiring "L: an unasserted old-engine 404 (exit 3) sets the not-served flag" '3\) echo "  \$line"; L_ABSENT=\$\(\(L_ABSENT \+ 1\)\); L_ROUTE_NOT_SERVED=1 ;;'
check_wiring "L: an asserted absent route (exit 4) does NOT set the not-served flag" '4\) echo "  \$line"; L_ABSENT=\$\(\(L_ABSENT \+ 1\)\) ;;'
check_wiring "L: a violation is a leg failure" '_leg_fail "L: the per-collection route through the edge did not answer as the engine does'
check_wiring "L: probes that disagree are a violation" 'the two probes disagree'
check_wiring "the expectation env accepts only unset, served, absent" '""\|served\|absent\) ;;'
check_wiring "the not-served note reaches the PASSED line" 'PASS_NOTE="\$\{PASS_NOTE:\+\$PASS_NOTE; \}per-collection route NOT served: L saw the old engine'"'"'s JSON 404"'

# Leg K runs against the LIVE engine, so its read-only property is pinned here rather than left to a comment,
# and pinned STRUCTURALLY: the audit below holds an allowlist of what the gate may send, not a per-probe
# trust in the status each probe says it expects (a probe that declares 400 or 404 proves nothing about what
# the engine would do with a full body). It asserts:
#   - the only request paths are /v1/vectors/gc/this-route-does-not-exist-*, the gc routes quarantine-restore,
#     quarantine-orphans, restore-rereferenced and expire-quarantine, /v1/vectors/reapable and
#     /v1/vectors/manifest-less-census;
#   - the three non-restore gc routes and the missing route carry the body '{}' exactly, and expect 400 / 404;
#   - quarantine-restore carries origin_collection=$K_COLLECTION and dry_run:true, and expects 400 or 422;
#   - reapable and manifest-less-census name $K_COLLECTION (200 or 400) or $K_QUARANTINE (400) and nothing else;
#   - K_COLLECTION, K_QUARANTINE and K_STAMP are each assigned exactly once, to the unregistered-name shape;
#   - _edge_post appears only inside leg K, and no curl with a write flag (-X, -d, --data, --json, -F, -T,
#     --upload-file, --request) exists anywhere but the one `-X POST` inside _edge_post;
#   - no client write call (.put/.delete/.post/.patch/.out/.ack/.renew/.nack/store_put/tuple_out) appears in
#     any leg but the two that already wrote before leg K existed: E (T2 probe row) and H (tuple-space
#     renew and ack-with-reply).
# The audit is falsified below: it must REJECT mutated copies of the gate, one per bypass.
cat > "$TMP/k_audit.py" <<'PY'
import re
import sys

text = open(sys.argv[1]).read()
errs = []
WRITE_LEGS_BEFORE_K = {"E", "H"}

# Leg segments, by the _leg_enter lines (the definition `_leg_enter() {` has no leg name).
legs = {"pre": []}
cur = "pre"
for ln in text.split("\n"):
    m = re.match(r"_leg_enter\s+(\S+)\s", ln)
    if m:
        cur = m.group(1)
        legs.setdefault(cur, [])
    legs[cur].append(ln)


def code(lines):
    return [ln for ln in lines if not ln.lstrip().startswith("#")]


def logical(lines):
    out, acc = [], ""
    for ln in lines:
        acc += ln
        if ln.rstrip().endswith("\\"):
            acc = acc.rstrip()[:-1] + " "
            continue
        out.append(acc)
        acc = ""
    if acc:
        out.append(acc)
    return out


all_code = "\n".join(code(text.split("\n")))
if "K" not in legs:
    print("no leg K found")
    sys.exit(0)
k_code = "\n".join(code(legs["K"]))

# 1. _edge_post only inside leg K.
for name, lines in legs.items():
    if name not in ("K", "L", "N") and re.search(r"\b_edge_post\b", "\n".join(code(lines))):
        errs.append("_edge_post used outside legs K, L and N (in %s)" % name)

# 2. The leg-K names are assigned exactly once, to the unregistered shape, and never rebound another way.
want_assign = {
    "K_COLLECTION": 'K_COLLECTION="knowledge__ccpg-unregistered-${K_STAMP}__voyage-context-3__v1"',
    "K_QUARANTINE": 'K_QUARANTINE="quarantine-${K_COLLECTION}"',
    "K_STAMP": 'K_STAMP="$(date +%s)-$RANDOM"',
}
for var, line in want_assign.items():
    assigns = re.findall(r"(?<![\w$])%s\+?=[^\n]*" % var, all_code)
    if len(assigns) != 1:
        errs.append("%s is assigned %d times, expected exactly once" % (var, len(assigns)))
    elif assigns[0].strip() != line:
        errs.append("%s is assigned %r, expected %r" % (var, assigns[0].strip(), line))
    if re.search(r"\b(read|printf\s+-v|declare|typeset|local|unset|eval|mapfile|readarray)\b[^\n]*\b%s\b" % var, all_code):
        errs.append("%s is rebound or unset by a builtin" % var)

# 3. curl: a write flag is allowed only on the one POST inside _edge_post.
WRITE_FLAG = re.compile(r"(?<=\s)(--request|--data[\w-]*|--json|--form[\w-]*|--upload-file|-[A-Za-z]*[XdFT][A-Za-z]*)(?![\w-])")
write_curls = {}
for name, lines in legs.items():
    for ll in logical(code(lines)):
        for m in re.finditer(r"(?<![\w-])curl\s+-", ll):
            tail = ll[m.start():]
            if WRITE_FLAG.search(tail):
                write_curls.setdefault(name, []).append(tail)
for name, items in write_curls.items():
    if name != "K":
        errs.append("a curl with a write flag in leg %s: %s" % (name, items[0][:80]))
k_writes = write_curls.get("K", [])
fn = re.search(r"^_edge_post\(\) \{\n(.*?)^\}", k_code, re.M | re.S)
if len(k_writes) != 1:
    errs.append("leg K has %d write curls, expected exactly the one in _edge_post" % len(k_writes))
elif fn is None or " ".join(k_writes[0].split()) not in " ".join(fn.group(1).replace("\\\n", " ").split()):
    errs.append("leg K's write curl is not inside _edge_post")
else:
    methods = re.findall(r"(?<=\s)-X\s+(\S+)", k_writes[0])
    if methods != ["POST"]:
        errs.append("_edge_post's curl uses methods %r, expected exactly ['POST']" % (methods,))

# 4. No client write outside the legs that already wrote.
CLIENT_WRITE = re.compile(r"\.(put|post|delete|patch|out|ack|renew|nack|stor[e]_put|upsert\w*)\(|\btuple_out\b")
for name, lines in legs.items():
    if name not in WRITE_LEGS_BEFORE_K | {"K"} and CLIENT_WRITE.search("\n".join(code(lines))):
        errs.append("a client write call in leg %s, which has none today" % name)

# 5. Every probe: allowlisted path, body and status; every _edge_post paired with an _edge_expect.
CALL = re.compile(
    r'^[ \t]*_edge_post\s+"([^"]+)"\s*(?:\\\n\s*)?(\'[^\']*\'|"(?:[^"\\]|\\.)*")[ \t]*\n'
    r"[ \t]*_edge_expect\s+(K\d+)\s+(\d+)\s+(\w+)(?:\s+(\"[^\"]*\"))?\s*\|\|\s*K_BAD=1[ \t]*$",
    re.M,
)
calls = CALL.findall(k_code)
posted = len(re.findall(r"^[ \t]*_edge_post\s", k_code, re.M))
expects = len(re.findall(r"^[ \t]*_edge_expect\s", k_code, re.M))
if not (len(calls) == posted == expects) or posted < 12:
    errs.append("expected every one of >= 12 _edge_post calls to pair with one _edge_expect, got %d paired, %d posted, %d expected"
                % (len(calls), posted, expects))
labels = [c[2] for c in calls]
if len(set(labels)) != len(labels):
    errs.append("duplicate probe labels")
GC_EMPTY = ("quarantine-orphans", "restore-rereferenced", "expire-quarantine")
for path, body, label, code_s, kind, fragment in calls:
    b = body.replace('\\"', '"')
    if re.fullmatch(r"/v1/vectors/gc/this-route-does-not-exist-\$\{K_STAMP\}", path):
        if body != "'{}'" or code_s != "404" or kind != "notfound":
            errs.append("%s: the missing-route probe must post '{}' and expect 404 notfound" % label)
    elif path in ["/v1/vectors/gc/" + r for r in GC_EMPTY]:
        if body != "'{}'":
            errs.append("%s: %s must post the body '{}' exactly, got %s" % (label, path, body))
        if code_s != "400":
            errs.append("%s: %s must expect 400, got %s" % (label, path, code_s))
    elif path == "/v1/vectors/gc/quarantine-restore":
        if '"origin_collection":"$K_COLLECTION"' not in b:
            errs.append("%s: a quarantine-restore probe that does not name origin_collection=$K_COLLECTION" % label)
        if '"dry_run":true' not in b or '"dry_run":false' in b:
            errs.append("%s: a quarantine-restore probe without dry_run:true" % label)
        if code_s not in ("400", "422"):
            errs.append("%s: quarantine-restore must expect 400 or 422, got %s" % (label, code_s))
    elif path in ("/v1/vectors/reapable", "/v1/vectors/manifest-less-census"):
        names = re.findall(r'"collection":"([^"]*)"', b)
        if len(names) != 1 or len(re.findall(r'"collection"', b)) != 1 or names[0] not in ("$K_COLLECTION", "$K_QUARANTINE"):
            errs.append("%s: %s must name exactly $K_COLLECTION or $K_QUARANTINE, got %r" % (label, path, names))
        elif names[0] == "$K_QUARANTINE" and code_s != "400":
            errs.append("%s: a read naming the quarantine collection must expect 400, got %s" % (label, code_s))
        elif code_s not in ("200", "400"):
            errs.append("%s: %s must expect 200 or 400, got %s" % (label, path, code_s))
    else:
        errs.append("%s: path %s is not in the allowlist" % (label, path))
    if code_s == "400" and kind == "error" and not fragment:
        errs.append("%s: a 400 probe must name the engine message fragment it expects" % label)

# 6. Leg L (the per-collection search route, nexus-tu8wp.3): exactly two probes, each a request the engine refuses
# by validation before it resolves a collection, embeds or opens a transaction, on the one allowlisted path with
# one allowlisted body and the engine's own message fragment, each paired with a _route_probe judge.
if "L" not in legs:
    errs.append("no leg L found")
else:
    l_code = "\n".join(code(legs["L"]))
    L_ALLOWED = {
        "L1": ('{"query":"ccpg route probe","collections":["$K_COLLECTION"],"per_collection_k":0,"limit":1}',
               "per_collection_k must be in 1.."),
        "L2": ('{"query":"ccpg route probe","collections":["$K_COLLECTION"],"per_collection_k":1,"limit":1201}',
               "limit must be in 1.."),
    }
    L_CALL = re.compile(
        r'^[ \t]*_edge_post\s+"([^"]+)"\s+("(?:[^"\\]|\\.)*")[ \t]*\n'
        r'[ \t]*_route_probe\s+(L\d+)\s+"([^"]*)"\s*\|\|\s*L_BAD=1[ \t]*$',
        re.M,
    )
    l_calls = L_CALL.findall(l_code)
    l_posted = len(re.findall(r"^[ \t]*_edge_post\s", l_code, re.M))
    l_judged = len(re.findall(r"^[ \t]*_route_probe\s", l_code, re.M))
    if not (len(l_calls) == l_posted == l_judged == len(L_ALLOWED)):
        errs.append("leg L must hold exactly %d _edge_post calls, each paired with one _route_probe, got %d paired, %d posted, %d judged"
                    % (len(L_ALLOWED), len(l_calls), l_posted, l_judged))
    if sorted(c[2] for c in l_calls) != sorted(L_ALLOWED):
        errs.append("leg L probe labels are %r, expected %r" % (sorted(c[2] for c in l_calls), sorted(L_ALLOWED)))
    for path, body, label, fragment in l_calls:
        if path != "/v1/vectors/search-per-collection":
            errs.append("%s: path %s is not in the allowlist (leg L may probe only /v1/vectors/search-per-collection)" % (label, path))
        want = L_ALLOWED.get(label)
        if want is None:
            continue
        b = body[1:-1].replace('\\"', '"')
        if b != want[0]:
            errs.append("%s: leg L body %r is not the allowlisted refused request %r" % (label, b, want[0]))
        if fragment != want[1]:
            errs.append("%s: leg L must expect the engine message fragment %r, got %r" % (label, want[1], fragment))
# 7. Leg N (nexus-0bl77, authenticated by nexus-69be4): exactly one probe, of the one test-only path, with the body {}
# and the default header file (the leg-B bearer, as K, L and M send it: the edge refuses an unauthenticated /v1
# request with 403, so an unauthenticated probe would be a false red). Safe to send because {} names no tenant, so a
# registered route refuses it before it evicts anything. The probe takes no third argument: nothing may redirect it
# to another header file or smuggle a tenant into the body.
n_probes = 0
if "N" not in legs:
    errs.append("no leg N found")
else:
    n_code = "\n".join(code(legs["N"]))
    N_CALL = re.compile(r"^[ \t]*_edge_post\s+\"/v1/_test/tenant-reset\"\s+'\{\}'[ \t]*$", re.M)
    n_posted = len(re.findall(r"^[ \t]*_edge_post\s", n_code, re.M))
    n_probes = len(N_CALL.findall(n_code))
    if not (n_probes == n_posted == 1):
        errs.append("leg N must hold exactly 1 _edge_post call, the tenant-reset probe with the body '{}' and no "
                    "header-file argument (the leg-B bearer), got %d matching, %d posted" % (n_probes, n_posted))
    if not re.search(r'^if \[ ! -s "\$BEARER_FILE" \]; then\n\s*_leg_fail "N: no bearer', n_code, re.M):
        errs.append("leg N must fail closed when leg B resolved no bearer (the K, L and M guard)")
print("; ".join(errs) if errs else "OK %d" % (len(calls) + len(l_calls) + n_probes))
PY
K_AUDIT="$("$E2E_PYTHON" "$TMP/k_audit.py" "$GATE")"
if [[ "$K_AUDIT" == OK\ * ]]; then
  PASS=$((PASS + 1)); echo "[ok]   K probes are read-only by construction (${K_AUDIT#OK } probes audited against the allowlist)"
else
  FAIL=$((FAIL + 1)); echo "[FAIL] K probes are read-only by construction: $K_AUDIT"
fi

# Falsify the audit: each case rewrites ONE spot of a copy of the real gate into a bypass the audit must refuse,
# and requires the refusal to name the right cause. A case whose rewrite does not apply (the gate text moved)
# fails loudly, never passes vacuously.
# neg_case <label> <want-text> <old> <new>   (old must occur exactly once in the gate)
neg_case() {
  local label="$1" want="$2" old="$3" new="$4" out
  if ! "$E2E_PYTHON" - "$GATE" "$TMP/mut.sh" "$old" "$new" <<'PY'
import sys

src, dst, old, new = sys.argv[1:5]
t = open(src).read()
if t.count(old) != 1:
    sys.exit(3)
open(dst, "w").write(t.replace(old, new))
PY
  then
    FAIL=$((FAIL + 1)); echo "[FAIL] audit negative: $label: the rewrite did not apply (the gate text moved), so the case is vacuous"
    return
  fi
  out="$("$E2E_PYTHON" "$TMP/k_audit.py" "$TMP/mut.sh")"
  if [[ "$out" != OK\ * && "$out" == *"$want"* ]]; then
    PASS=$((PASS + 1)); echo "[ok]   audit negative: $label"
  else
    FAIL=$((FAIL + 1)); echo "[FAIL] audit negative: $label: want a refusal naming '$want', got: $out"
  fi
}
FULL_ORPHANS='"{\"collection\":\"$K_COLLECTION\",\"quarantine_collection\":\"$K_QUARANTINE\",\"quarantined_at\":\"2026-01-01T00:00:00Z\"}"'
neg_case "a full-body quarantine-orphans probe that expects 400" "quarantine-orphans must post the body '{}'" \
  '_edge_post "/v1/vectors/gc/quarantine-orphans" '"'{}'" '_edge_post "/v1/vectors/gc/quarantine-orphans" '"$FULL_ORPHANS"
neg_case "a store-delete probe that expects 404" "is not in the allowlist" \
  '    _edge_expect K12 400 error "is a quarantine collection" || K_BAD=1
' '    _edge_expect K12 400 error "is a quarantine collection" || K_BAD=1
    _edge_post "/v1/vectors/store-delete" '"'{}'"'
    _edge_expect K13 404 error "not found" || K_BAD=1
'
neg_case "K_COLLECTION reassigned to a real name before the probes" "K_COLLECTION is assigned 2 times" \
  'K_QUARANTINE="quarantine-${K_COLLECTION}"' 'K_COLLECTION="knowledge__real__voyage-context-3__v1"
K_QUARANTINE="quarantine-${K_COLLECTION}"'
neg_case "K_COLLECTION reassigned inside the probe block" "K_COLLECTION is assigned 2 times" \
  '    K_BAD=0
' '    K_BAD=0
    K_COLLECTION="knowledge__real__voyage-context-3__v1"
'
neg_case "K_COLLECTION rebound by read" "K_COLLECTION is rebound or unset by a builtin" \
  '    K_BAD=0
' '    K_BAD=0
    read -r K_COLLECTION <<< "knowledge__real__voyage-context-3__v1"
'
neg_case "a raw curl -X POST inside leg K" "leg K has 2 write curls" \
  '    K_BAD=0
' '    K_BAD=0
    curl -sS -X POST -H @"$BEARER_FILE" --data '"'{}'"' "$SERVICE_URL/v1/vectors/gc/quarantine-orphans" >/dev/null
'
neg_case "a raw curl -X DELETE inside leg J" "a curl with a write flag in leg J" \
  'J_RC=0
' 'J_RC=0
curl -sS -X DELETE -H @"$BEARER_FILE" "$SERVICE_URL/v1/vectors/store-delete" >/dev/null
'
neg_case "a curl -d inside leg A" "a curl with a write flag in leg A" \
  'VERSION_BODY="$(curl -sS -m 20 "$SERVICE_URL/version")"' 'VERSION_BODY="$(curl -sS -m 20 -d x "$SERVICE_URL/version")"'
neg_case "a curl with a clustered -sSX write flag outside leg K" "a curl with a write flag in leg B" \
  'NOAUTH_STATUS="$(curl -sS -m 20 -o /dev/null' 'NOAUTH_STATUS="$(curl -sSX POST -m 20 -o /dev/null'
neg_case "the helper's method changed to DELETE" "methods ['DELETE']" \
  'curl -sS -m 30 -X POST' 'curl -sS -m 30 -X DELETE'
neg_case "_edge_post called from leg J" "_edge_post used outside legs K, L and N (in J)" \
  'J_RC=0
' 'J_RC=0
_edge_post "/v1/vectors/reapable" '"'{}'"'
'
neg_case "a client write call added to leg J" "a client write call in leg J" \
  'J_RC=0
' 'J_RC=0
uv run python -c '"'store.put(1)'"'
'
neg_case "a quarantine-restore probe without dry_run" "without dry_run:true" \
  '\"chashes\":[\"$K_CHASH\"],\"dry_run\":true}"
    _edge_expect K2' '\"chashes\":[\"$K_CHASH\"]}"
    _edge_expect K2'
neg_case "a quarantine-restore probe with dry_run:false" "without dry_run:true" \
  '\"dry_run\":true}"
    _edge_expect K3' '\"dry_run\":false}"
    _edge_expect K3'
neg_case "a quarantine-restore probe naming a real origin" "does not name origin_collection=\$K_COLLECTION" \
  '{\"origin_collection\":\"$K_COLLECTION\",\"chashes\":[\"$K_CHASH\"],\"dry_run\":true}"' \
  '{\"origin_collection\":\"knowledge__real__voyage-context-3__v1\",\"chashes\":[\"$K_CHASH\"],\"dry_run\":true}"'
neg_case "a 200 read of a real collection" "must name exactly \$K_COLLECTION or \$K_QUARANTINE" \
  '{\"collection\":\"$K_COLLECTION\",\"limit\":1}"
    _edge_expect K8' '{\"collection\":\"knowledge__real__voyage-context-3__v1\",\"limit\":1}"
    _edge_expect K8'
neg_case "a read of the quarantine collection that expects 200" "must expect 400" \
  '_edge_expect K9 400 error "is a quarantine collection"' '_edge_expect K9 200 reapable_empty'
neg_case "a gc route probe that expects 200" "must expect 400" \
  '_edge_expect K5 400 error "missing required field: collection"' '_edge_expect K5 200 error "x"'
neg_case "a probe body from a variable" "must post the body '{}' exactly" \
  '"/v1/vectors/gc/expire-quarantine" '"'{}'" '"/v1/vectors/gc/expire-quarantine" "$K_BODY"'
neg_case "a probe path from a variable" "is not in the allowlist" \
  '_edge_post "/v1/vectors/reapable" "{\"collection\":\"$K_QUARANTINE\"}"' '_edge_post "$K_PATH" "{\"collection\":\"$K_QUARANTINE\"}"'
neg_case "a 400 probe with no engine message fragment" "must name the engine message fragment" \
  '_edge_expect K7 400 error "missing required field: quarantine_collection"' '_edge_expect K7 400 error'
neg_case "an unpaired _edge_post" "to pair with one _edge_expect" \
  '    _edge_expect K11 200 census_empty || K_BAD=1
' '    _edge_expect K11 200 census_empty || K_BAD=1
    _edge_post "/v1/vectors/reapable" "{\"collection\":\"$K_COLLECTION\"}"
'
check_wiring "the PASSED line carries the unasserted-mode note" 'PASS_NOTE="ownerless-write mode NOT asserted: B3 not run"'
check_wiring "the PASSED line prints the notes" 'violations=0 \(\$PASS_NOTE\)'

# Leg L's read-only property, falsified like leg K's: each case rewrites ONE spot of a copy of the real gate.
neg_case "a leg-L probe to another path" "is not in the allowlist" \
  '_edge_post "/v1/vectors/search-per-collection" "{\"query\":\"ccpg route probe\",\"collections\":[\"$K_COLLECTION\"],\"per_collection_k\":0,\"limit\":1}"' \
  '_edge_post "/v1/vectors/search" "{\"query\":\"ccpg route probe\",\"collections\":[\"$K_COLLECTION\"],\"per_collection_k\":0,\"limit\":1}"'
neg_case "a leg-L probe that would be a valid search (per_collection_k 1)" "is not the allowlisted refused request" \
  '\"per_collection_k\":0,\"limit\":1}"
    _route_probe L1' '\"per_collection_k\":1,\"limit\":1}"
    _route_probe L1'
neg_case "a leg-L probe that adds rerank" "is not the allowlisted refused request" \
  '\"per_collection_k\":1,\"limit\":1201}"' '\"per_collection_k\":1,\"limit\":1201,\"rerank\":true}"'
neg_case "a leg-L probe that names a real collection" "is not the allowlisted refused request" \
  '{\"query\":\"ccpg route probe\",\"collections\":[\"$K_COLLECTION\"],\"per_collection_k\":1,\"limit\":1201}' \
  '{\"query\":\"ccpg route probe\",\"collections\":[\"knowledge__real__voyage-context-3__v1\"],\"per_collection_k\":1,\"limit\":1201}'
neg_case "a leg-L probe body from a variable" "is not the allowlisted refused request" \
  '_edge_post "/v1/vectors/search-per-collection" "{\"query\":\"ccpg route probe\",\"collections\":[\"$K_COLLECTION\"],\"per_collection_k\":1,\"limit\":1201}"' \
  '_edge_post "/v1/vectors/search-per-collection" "$L_BODY"'
neg_case "a leg-L probe judged with a different fragment" "must expect the engine message fragment" \
  '_route_probe L2 "limit must be in 1.."' '_route_probe L2 "error"'
neg_case "a third leg-L probe" "leg L must hold exactly 2 _edge_post calls" \
  '    if [ "$L_SERVED" -gt 0 ] && [ "$L_ABSENT" -gt 0 ]; then' '    _edge_post "/v1/vectors/search-per-collection" "{}"
    _route_probe L3 "x" || L_BAD=1
    if [ "$L_SERVED" -gt 0 ] && [ "$L_ABSENT" -gt 0 ]; then'
neg_case "an unjudged leg-L probe" "leg L must hold exactly 2 _edge_post calls" \
  '    if [ "$L_SERVED" -gt 0 ] && [ "$L_ABSENT" -gt 0 ]; then' '    _edge_post "/v1/vectors/search-per-collection" "{}"
    if [ "$L_SERVED" -gt 0 ] && [ "$L_ABSENT" -gt 0 ]; then'
neg_case "a raw curl -X POST inside leg L" "a curl with a write flag in leg L" \
  '    L_BAD=0
' '    L_BAD=0
    curl -sS -X POST -H @"$BEARER_FILE" --data '"'{}'"' "$SERVICE_URL/v1/vectors/search-per-collection" >/dev/null
'
neg_case "a client write call added to leg L" "a client write call in leg L" \
  'L_ROUTE_NOT_SERVED=0
' 'L_ROUTE_NOT_SERVED=0
uv run python -c '"'store.put(1)'"'
'
neg_case "_edge_post called from leg I" "_edge_post used outside legs K, L and N (in I)" \
  'store = HttpTupleStore()
addr = f"ccpg-desc-' 'store = HttpTupleStore()
_edge_post "/v1/vectors/search-per-collection" "{}"
addr = f"ccpg-desc-'

check_wiring "M judges its probes through _surface_judge, and a violation is a leg failure" '_leg_fail "M: the engine surfaces through the edge did not answer as the engine does'
check_wiring "the not-served note reaches the PASSED line (leg M)" 'new engine surfaces NOT served: M saw an engine without'
check_wiring "the leg M expectation env accepts only unset, served, absent" 'NX_EXPECTED_ENGINE_SURFACES" in'
neg_case "_edge_post called from leg M" "_edge_post used outside legs K, L and N (in M)" \
  '    M_BAD=0
' '    M_BAD=0
    _edge_post "/v1/vectors/search-per-collection" "{}"
'
neg_case "a raw curl -X POST inside leg M" "a curl with a write flag in leg M" \
  '    M_BAD=0
' '    M_BAD=0
    curl -sS -X POST -H @"$BEARER_FILE" --data '"'{}'"' "$SERVICE_URL/v1/vectors/search-per-collection" >/dev/null
'
neg_case "a client write call added to leg M" "a client write call in leg M" \
  'M_NOT_SERVED=0
' 'M_NOT_SERVED=0
uv run python -c '"'store.put(1)'"'
'

# ── Leg N: the test-only tenant-reset route is absent (nexus-0bl77) ───────────────────────────────────────
# The two judges, extracted from the real script. The leg FAILS CLOSED: only a 404 from the bearer-authenticated POST
# passes N2, and N1 passes only a readable status body that does not report the route registered.
extract_fn() {   # <function-name> <outfile>: the function from the real gate, anchored like the others
  sed -n "/^$1() {/,/^}/p" "$GATE" > "$2"
  if [ "$(head -n 1 "$2")" != "$1() {" ] || [ "$(sed -n 'x;$p' "$2")" != 'PY' ] || [ "$(tail -n 1 "$2")" != '}' ]; then
    echo "[FAIL] $1 not found or not closed on its PY heredoc in $GATE (extracted $(wc -l < "$2") lines)"
    echo "$NAME: $PASS passed, $((FAIL + 1)) failed"
    exit 1
  fi
}
extract_fn _tenant_reset_status_verdict "$TMP/n1fn.sh"
extract_fn _tenant_reset_probe_verdict "$TMP/n2fn.sh"
# run_n <label> <want-rc> <want-text> <fn-file> <fn-name> <args...>
run_n() {
  local label="$1" want_rc="$2" want_text="$3" file="$4" fn="$5" out rc
  shift 5
  # shellcheck disable=SC1090
  out="$(source "$file"; "$fn" "$@")"
  rc=$?
  if [ "$rc" = "$want_rc" ] && [[ "$out" == *"$want_text"* ]]; then
    PASS=$((PASS + 1)); echo "[ok]   $label"
  else
    FAIL=$((FAIL + 1)); echo "[FAIL] $label: want rc=$want_rc text='$want_text', got rc=$rc"
    printf '%s\n' "$out" | sed 's/^/         /'
  fi
}
ST_OLD='{"embedding_mode":"voyage"}'
ST_FALSE='{"embedding_mode":"voyage","test_tenant_reset_route":false}'
ST_TRUE='{"embedding_mode":"voyage","test_tenant_reset_route":true}'
run_n "N1: the flag false -> ok" 0 "ok [N1]: /v1/status reports test_tenant_reset_route=false" "$TMP/n1fn.sh" _tenant_reset_status_verdict "$ST_FALSE"
run_n "N1: the key omitted (an engine before the route) -> ok, says what it proves" 0 "carries no test_tenant_reset_route" \
  "$TMP/n1fn.sh" _tenant_reset_status_verdict "$ST_OLD"
run_n "N1: the flag true -> violation, names the knob that must never be set" 1 "NX_TEST_TENANT_RESET_ROUTE must never be set" \
  "$TMP/n1fn.sh" _tenant_reset_status_verdict "$ST_TRUE"
run_n "N1: the flag is the string \"true\" -> violation (not a boolean)" 1 "which is not a boolean" \
  "$TMP/n1fn.sh" _tenant_reset_status_verdict '{"embedding_mode":"voyage","test_tenant_reset_route":"true"}'
run_n "N1: the flag is null -> violation (not a boolean)" 1 "which is not a boolean" \
  "$TMP/n1fn.sh" _tenant_reset_status_verdict '{"embedding_mode":"voyage","test_tenant_reset_route":null}'
run_n "N1: an empty status body -> violation, never a pass on a body that could not be read" 1 "no readable status body" \
  "$TMP/n1fn.sh" _tenant_reset_status_verdict ""
run_n "N1: an edge HTML page -> violation" 1 "no readable status body" "$TMP/n1fn.sh" _tenant_reset_status_verdict "<html>502</html>"
run_n "N1: JSON that is not a status body (no embedding_mode) -> violation" 1 "no readable status body" \
  "$TMP/n1fn.sh" _tenant_reset_status_verdict '{"test_tenant_reset_route":false}'
run_n "N2: an authenticated POST answering 404 -> ok (the route is absent)" 0 "ok [N2]" "$TMP/n2fn.sh" _tenant_reset_probe_verdict 404 \
  "<h1>404 Not Found</h1>No context found for request"
run_n "N2: the 404 ok line prints the body head, so the first live run records the real 404 body" 0 \
  "body: '<h1>404 Not Found</h1>No context found for request'" "$TMP/n2fn.sh" _tenant_reset_probe_verdict 404 \
  "<h1>404 Not Found</h1>No context found for request"
run_n "N2: the 404 body head is cut at 80 chars and kept on one line" 0 "body: 'No context found for request $(printf 'a%.0s' $(seq 1 50)) '" \
  "$TMP/n2fn.sh" _tenant_reset_probe_verdict 404 "No context found for request $(printf 'a%.0s' $(seq 1 50))
$(printf 'b%.0s' $(seq 1 40))"
run_n "N2: a 404 with an edge-shaped body -> INCONCLUSIVE, fails closed" 1 "INCONCLUSIVE" "$TMP/n2fn.sh" _tenant_reset_probe_verdict 404 \
  "<html><body>404 Not Found</body></html>"
run_n "N2: a 404 with an empty body -> INCONCLUSIVE, fails closed" 1 "lacks the engine's own not-found text" \
  "$TMP/n2fn.sh" _tenant_reset_probe_verdict 404 ""
# run_nx <label> <want-rc> <want-text> <forbidden-text> <args...>: like run_n against the probe judge, and the output
# must NOT contain the forbidden text (an edge-shaped body must never print the REGISTERED verdict).
run_nx() {
  local label="$1" want_rc="$2" want_text="$3" forbid="$4" out rc
  shift 4
  # shellcheck disable=SC1090
  out="$(source "$TMP/n2fn.sh"; _tenant_reset_probe_verdict "$@")"
  rc=$?
  if [ "$rc" = "$want_rc" ] && [[ "$out" == *"$want_text"* ]] && [[ "$out" != *"$forbid"* ]]; then
    PASS=$((PASS + 1)); echo "[ok]   $label"
  else
    FAIL=$((FAIL + 1)); echo "[FAIL] $label: want rc=$want_rc text='$want_text' without '$forbid', got rc=$rc"
    printf '%s\n' "$out" | sed 's/^/         /'
  fi
}
run_n "N2: 403 with the engine's operator refusal -> REGISTERED, names the operator-only refusal" 1 "route is REGISTERED" \
  "$TMP/n2fn.sh" _tenant_reset_probe_verdict 403 '{"error":"operator privilege required: this operation needs the root token"}'
run_n "N2: 403 engine body names the operator refusal" 1 "operator-only refusal" \
  "$TMP/n2fn.sh" _tenant_reset_probe_verdict 403 '{"error":"operator privilege required: this operation needs the root token"}'
run_n "N2: 400 with the engine's missing-tenant body -> REGISTERED, names the missing-tenant refusal" 1 "route is REGISTERED" \
  "$TMP/n2fn.sh" _tenant_reset_probe_verdict 400 '{"error":"missing required string field: tenant"}'
run_n "N2: 400 engine body names the missing-tenant refusal" 1 "missing-tenant refusal" \
  "$TMP/n2fn.sh" _tenant_reset_probe_verdict 400 '{"error":"missing required string field: tenant"}'
run_n "N2: 503 with the engine's PCI body -> REGISTERED, names the NX_SEARCH_PCI=1 refusal" 1 "route is REGISTERED" \
  "$TMP/n2fn.sh" _tenant_reset_probe_verdict 503 '{"error":"tenant reset refused: NX_SEARCH_PCI=1 builds per-collection indexes, which are DDL a data reset does not drop"}'
run_n "N2: 503 engine body names the NX_SEARCH_PCI=1 refusal" 1 "NX_SEARCH_PCI=1 refusal" \
  "$TMP/n2fn.sh" _tenant_reset_probe_verdict 503 '{"error":"tenant reset refused: NX_SEARCH_PCI=1 builds per-collection indexes, which are DDL a data reset does not drop"}'
run_nx "N2: 403 with an edge-shaped body -> INCONCLUSIVE, never REGISTERED" 1 "INCONCLUSIVE" "REGISTERED" 403 '{"message":"Forbidden"}'
run_nx "N2: 400 with an edge-shaped body -> INCONCLUSIVE, never REGISTERED" 1 "INCONCLUSIVE" "REGISTERED" 400 '{"message":"Bad Request"}'
run_nx "N2: 503 with an edge-shaped body -> INCONCLUSIVE, never REGISTERED" 1 "INCONCLUSIVE" "REGISTERED" 503 '{"message":"Service Unavailable"}'
run_nx "N2: 403 with an empty body -> INCONCLUSIVE, never REGISTERED" 1 "INCONCLUSIVE" "REGISTERED" 403 ''
run_nx "N2: a 400 body carrying the 403 fragment is not a match (each code has its own fragment)" 1 "INCONCLUSIVE" "REGISTERED" \
  400 '{"error":"operator privilege required"}'
run_n "N2: an inconclusive code without an N1 line points at the N1 line above" 1 "read the N1 line above" \
  "$TMP/n2fn.sh" _tenant_reset_probe_verdict 403 '{"message":"Forbidden"}'
run_n "N2: an inconclusive code with N1 ok says the refusal is the edge's" 1 "N1 reported the flag absent or false: the refusal is the edge's" \
  "$TMP/n2fn.sh" _tenant_reset_probe_verdict 403 '{"message":"Forbidden"}' "ok [N1]: /v1/status reports test_tenant_reset_route=false"
run_n "N2: an inconclusive code with N1 ok (key omitted) says the refusal is the edge's" 1 "the refusal is the edge's" \
  "$TMP/n2fn.sh" _tenant_reset_probe_verdict 400 '{"message":"Bad Request"}' "ok [N1]: /v1/status carries no test_tenant_reset_route (an engine that predates the route; N2 judges the route itself)"
run_n "N2: an inconclusive code with N1 failed points at the N1 line" 1 "N1 did not pass: read the N1 line above" \
  "$TMP/n2fn.sh" _tenant_reset_probe_verdict 503 '{"message":"Service Unavailable"}' "N1: /v1/status reports test_tenant_reset_route=true: x"
run_n "N2: 401 -> violation, absence is not shown (fails closed), not read as registered" 1 "the leg fails closed" \
  "$TMP/n2fn.sh" _tenant_reset_probe_verdict 401 '{"error":"missing or invalid bearer"}'
run_n "N2: 200 -> violation" 1 "answers HTTP 200" "$TMP/n2fn.sh" _tenant_reset_probe_verdict 200 '{"tenant":"x","evicted":{}}'
run_n "N2: 405 -> violation" 1 "answers HTTP 405" "$TMP/n2fn.sh" _tenant_reset_probe_verdict 405 ''
run_n "N2: 502 -> violation" 1 "answers HTTP 502" "$TMP/n2fn.sh" _tenant_reset_probe_verdict 502 '<html>Bad Gateway</html>'
run_n "N2: a curl failure (000) -> violation" 1 "answers HTTP 000" "$TMP/n2fn.sh" _tenant_reset_probe_verdict 000 ''
run_n "N2: an empty status code -> violation" 1 "the leg fails closed" "$TMP/n2fn.sh" _tenant_reset_probe_verdict "" ''

check_wiring "N judges the /v1/status body leg B fetched" 'N1_LINE="\$\(_tenant_reset_status_verdict "\$STATUS_BODY"\)"'
check_wiring "N judges the probe by its code, body and the N1 line" 'N2_LINE="\$\(_tenant_reset_probe_verdict "\$EDGE_CODE" "\$EDGE_BODY" "\$N1_LINE"\)"'
check_wiring "N: a violation is a leg failure" '_leg_fail "N: the test-only tenant-reset route is not shown absent from the engine'
check_wiring "N fails closed when leg B resolved no bearer" '_leg_fail "N: no bearer \(leg B could not resolve one\)'
neg_case "a second leg-N probe" "leg N must hold exactly 1 _edge_post call" \
  '    N2_LINE="$(_tenant_reset_probe_verdict' '    _edge_post "/v1/_test/tenant-reset" '"'{}'"'
    N2_LINE="$(_tenant_reset_probe_verdict'
neg_case "a leg-N probe to another path" "leg N must hold exactly 1 _edge_post call" \
  '_edge_post "/v1/_test/tenant-reset" '"'{}'" '_edge_post "/v1/tenants/create" '"'{}'"
neg_case "a leg-N probe with a body" "leg N must hold exactly 1 _edge_post call" \
  '_edge_post "/v1/_test/tenant-reset" '"'{}'" '_edge_post "/v1/_test/tenant-reset" '"'{\"tenant\":\"x\"}'"
neg_case "a leg-N probe redirected to another header file" "leg N must hold exactly 1 _edge_post call" \
  '_edge_post "/v1/_test/tenant-reset" '"'{}'" '_edge_post "/v1/_test/tenant-reset" '"'{}' \"\$N_NOAUTH\""
neg_case "leg N without the no-bearer guard" "leg N must fail closed when leg B resolved no bearer" \
  '_leg_fail "N: no bearer' '_leg_fail "N: gone'
neg_case "a raw curl -X POST inside leg N" "a curl with a write flag in leg N" \
  'N_BAD=0
' 'N_BAD=0
curl -sS -X POST -H @"$BEARER_FILE" --data '"'{}'"' "$SERVICE_URL/v1/_test/tenant-reset" >/dev/null
'
neg_case "a client write call added to leg N" "a client write call in leg N" \
  'N_BAD=0
' 'N_BAD=0
uv run python -c '"'store.put(1)'"'
'

# ── Leg A's /version contract (nexus-uwggq.2.8): the four RDR-241 route flags must read true through the edge ──
sed -n '/^_version_contract_verdict() {/,/^}/p' "$GATE" > "$TMP/vfn.sh"
if [ "$(head -n 1 "$TMP/vfn.sh")" = '_version_contract_verdict() {' ] && [ "$(tail -n 1 "$TMP/vfn.sh")" = '}' ]; then
  PASS=$((PASS+1))
else
  echo "[FAIL] _version_contract_verdict not found or not closed in $GATE"; FAIL=$((FAIL+1))
fi
if grep -q '^_version_contract_verdict "\$VERSION_BODY" || _leg_fail "A: ' "$GATE"; then
  PASS=$((PASS+1))
else
  echo "[FAIL] leg A does not call _version_contract_verdict"; FAIL=$((FAIL+1))
fi
# The canned engine serves exactly the pin, read from the tree the verdict reads it from, so a pin bump moves both.
PIN="$(cd "$HERE/../.." && uv run --quiet python -c 'from nexus.engine_version import REQUIRED_ENGINE_VERSION as v; print(".".join(map(str, v)))')"
_vbody() {  # <python dict updates>
  "$E2E_PYTHON" -c 'import json,sys
b={"release_version":sys.argv[2],"embedding_mode":"voyage","embedding_models":["voyage-context-3"],
   "nx_answer_steps_supported":True,"catalog_docs_by_author_supported":True,
   "catalog_docs_by_meta_supported":True,"catalog_sensitive_locators_supported":True,
   "catalog_docs_by_scheme_supported":True}
exec(sys.argv[1]); print(json.dumps(b))' "$1" "$PIN"
}
vcase() {  # <label> <want-rc> <want-text> <python update>
  local out rc
  # shellcheck disable=SC1091
  out="$(cd "$HERE/../.." && source "$TMP/vfn.sh" && _version_contract_verdict "$(_vbody "$4")" 2>&1)"; rc=$?
  if [ "$rc" = "$2" ] && [[ "$out" == *"$3"* ]]; then
    PASS=$((PASS+1))
  else
    echo "[FAIL] version contract: $1 (rc $rc, want $2 with '$3'): $out"; FAIL=$((FAIL+1))
  fi
}
vcase "all flags true" 0 "catalog_sensitive_locators_supported=True catalog_docs_by_scheme_supported=True" "pass"
vcase "an engine above the pin" 0 "catalog_docs_by_scheme_supported=True" "b['release_version']='999.0.0'"
vcase "an engine below the pin" 1 "VIOLATION: release_version (0, 0, 1) below floor" "b['release_version']='0.0.1'"
for f in catalog_docs_by_author_supported catalog_docs_by_meta_supported catalog_sensitive_locators_supported \
         catalog_docs_by_scheme_supported; do
  vcase "$f absent" 1 "VIOLATION: $f missing/false" "del b['$f']"
  vcase "$f false" 1 "VIOLATION: $f missing/false" "b['$f']=False"
  vcase "$f the string true" 1 "VIOLATION: $f missing/false" "b['$f']='true'"
done
vcase "the older nx_answer_steps check still holds" 1 "VIOLATION: nx_answer_steps_supported" "del b['nx_answer_steps_supported']"

echo "$NAME: $PASS passed, $FAIL failed"
[ "$FAIL" -eq 0 ]
