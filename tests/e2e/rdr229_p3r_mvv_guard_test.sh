#!/usr/bin/env bash
# tests/e2e/rdr229_p3r_mvv_guard_test.sh -- guard test for tests/e2e/rdr229-p3r-mvv.sh (RDR-229 P3.R, nexus-p2m1x.39).
#
# The gate needs a JDK and an engine build, so this test needs none of them. It asserts the properties that keep the gate
# from passing vacuously (the nexus-moht0 doctrine). What it cannot show, that each of the seven checks goes red when
# the property it judges is broken, the gate shows itself: its second pytest test mutates a renamed fixture and the
# report refuses a check the mutation did not turn red (section 5 here pins that refusal).
#
#   1. An absent dependency (uv, java, git) or an absent file the gate runs exits 2 naming it, BEFORE a scratch dir is
#      made or anything is built: run for real with a PATH of shims, the shim log stays empty. Positive control: with
#      all present the gate gets past preflight and reaches the jar build.
#   2. A jar build that fails exits 2, not 0.
#   3. The substrate tests must have run: two tests, none skipped, none errored, and the fixture, checks 1-7 and the
#      guard rows 1-7 must have recorded. A skipped test, a missing record, a missing guard row and an errored setup
#      each exit 2 (a fake `uv` stands in for pytest and writes what each case needs).
#   4. The script has no path that exits 0 other than the report's own status: no `exit 0`, no skip vocabulary, and its
#      last command is `exit "$REPORT_RC"`. It names no cloud host. Static, with positive controls that the detectors fire.
#   5. The report: seven PASS with seven RED guards exits 0; any FAIL, a check that did not run exits 1 and names the
#      Phase 3 step it waits on; a check that ERRORed, a guard row missing, and a guard the mutation did not turn red
#      for the reason it gives each exit 2.
#
# Run with: bash tests/e2e/rdr229_p3r_mvv_guard_test.sh
set -u -o pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$HERE/../.." && pwd)"
GATE="$REPO_ROOT/tests/e2e/rdr229-p3r-mvv.sh"
REPORT="$REPO_ROOT/tests/e2e/lib/rdr229_p3r_report.py"
CHECKS="$REPO_ROOT/tests/e2e/rdr229_p3r_mvv_checks.py"
WORKDIR="$(mktemp -d "${TMPDIR:-/tmp}/rdr229_p3r_mvv_guard_test.XXXXXX")"
trap 'rm -rf "$WORKDIR"' EXIT
PASS=0; FAIL=0
ok()  { echo "  [ok] $1"; PASS=$((PASS + 1)); }
bad() { echo "  [FAIL] $1"; FAIL=$((FAIL + 1)); }

fail_loud_and_exit() {
  bad "$1"
  echo
  echo "rdr229_p3r_mvv_guard_test.sh: $PASS passed, $FAIL failed"
  exit 1
}

[[ -f "$GATE" ]] || fail_loud_and_exit "tests/e2e/rdr229-p3r-mvv.sh does not exist"
[[ -f "$REPORT" ]] || fail_loud_and_exit "tests/e2e/lib/rdr229_p3r_report.py does not exist"
[[ -f "$CHECKS" ]] || fail_loud_and_exit "tests/e2e/rdr229_p3r_mvv_checks.py does not exist"
# shellcheck source=lib/python.sh disable=SC1091
source "$REPO_ROOT/tests/e2e/lib/python.sh"
e2e_python_resolve || fail_loud_and_exit "no Python 3.10+ for the harness (e2e_python_resolve, stderr above)"
PY="$E2E_PYTHON"

# -- A throwaway repo that holds a copy of the gate, so REPO_ROOT resolves into it ------------------------------------
make_repo() {  # <dir>
  local r="$1"
  mkdir -p "$r/tests/e2e/lib" "$r/scripts"
  cp "$GATE" "$r/tests/e2e/rdr229-p3r-mvv.sh"
  : > "$r/tests/e2e/rdr229_p3r_mvv_checks.py"
  : > "$r/tests/e2e/lib/rdr229_p3r_report.py"
  printf '#!/usr/bin/env bash\necho "build-gate-jar $*" >> "$SHIM_LOG"\nexit "${FAKE_BUILD_RC:-0}"\n' > "$r/scripts/build-gate-jar.sh"
  chmod +x "$r/tests/e2e/rdr229-p3r-mvv.sh" "$r/scripts/build-gate-jar.sh"
}

# Shim dir: java and git always; uv optionally. The fake uv logs every call, runs `uv run python` for real, and
# fakes `uv run pytest` by FAKE_MODE (writes the junit file and the results the gate then judges).
make_shims() {  # <dir> <with_uv: 1|0> <with_java: 1|0> <with_git: 1|0>
  local d="$1"
  mkdir -p "$d"
  if [[ "$3" == 1 ]]; then printf '#!/usr/bin/env bash\necho "java $*" >> "$SHIM_LOG"\n' > "$d/java"; chmod +x "$d/java"; fi
  if [[ "$4" == 1 ]]; then printf '#!/usr/bin/env bash\necho "git $*" >> "$SHIM_LOG"\n[ "$1" = status ] || echo abc1234\n' > "$d/git"; chmod +x "$d/git"; fi
  if [[ "$2" == 1 ]]; then
    cat > "$d/uv" <<SHIM
#!/usr/bin/env bash
echo "uv \$*" >> "\$SHIM_LOG"
[ "\$1" = run ] || exit 0
shift
case "\$1" in
  python) shift; exec "$PY" "\$@" ;;
  pytest)
    junit=""; for a in "\$@"; do case "\$a" in --junitxml=*) junit="\${a#--junitxml=}";; esac; done
    all_results='{"n": 0}\n{"n": 1}\n{"n": 2}\n{"n": 3}\n{"n": 4}\n{"n": 5}\n{"n": 6}\n{"n": 7}\n'
    all_guard='{"n": 1}\n{"n": 2}\n{"n": 3}\n{"n": 4}\n{"n": 5}\n{"n": 6}\n{"n": 7}\n'
    case "\${FAKE_MODE:-}" in
      skipped)  printf '<testsuites><testsuite tests="2" skipped="1" errors="0" failures="0"/></testsuites>' > "\$junit"; exit 0 ;;
      errored)  printf '<testsuites><testsuite tests="2" skipped="0" errors="1" failures="0"/></testsuites>' > "\$junit"; exit 1 ;;
      missing)  printf '<testsuites><testsuite tests="2" skipped="0" errors="0" failures="1"/></testsuites>' > "\$junit"
                printf '{"n": 0}\n{"n": 1}\n{"n": 2}\n' >> "\$P3R_RESULTS"; printf "\$all_guard" >> "\$P3R_GUARD_RESULTS"; exit 1 ;;
      no7)      printf '<testsuites><testsuite tests="2" skipped="0" errors="0" failures="1"/></testsuites>' > "\$junit"
                printf '{"n": 0}\n{"n": 1}\n{"n": 2}\n{"n": 3}\n{"n": 4}\n{"n": 5}\n{"n": 6}\n' >> "\$P3R_RESULTS"
                printf "\$all_guard" >> "\$P3R_GUARD_RESULTS"; exit 1 ;;
      noguard)  printf '<testsuites><testsuite tests="2" skipped="0" errors="0" failures="1"/></testsuites>' > "\$junit"
                printf "\$all_results" >> "\$P3R_RESULTS"; printf '{"n": 1}\n{"n": 2}\n{"n": 3}\n' >> "\$P3R_GUARD_RESULTS"; exit 1 ;;
      onetest)  printf '<testsuites><testsuite tests="1" skipped="0" errors="0" failures="0"/></testsuites>' > "\$junit"
                printf "\$all_results" >> "\$P3R_RESULTS"; printf "\$all_guard" >> "\$P3R_GUARD_RESULTS"; exit 0 ;;
      *)        printf '<testsuites><testsuite tests="2" skipped="0" errors="0" failures="0"/></testsuites>' > "\$junit"
                printf "\$all_results" >> "\$P3R_RESULTS"; printf "\$all_guard" >> "\$P3R_GUARD_RESULTS"; exit 0 ;;
    esac ;;
esac
exit 0
SHIM
    chmod +x "$d/uv"
  fi
}

run_gate() {  # <repo> <shim dir> [env assignments...]; stdout+stderr to $WORKDIR/out, status echoed
  local repo="$1" shims="$2"; shift 2
  : > "$WORKDIR/shim.log"
  env -i HOME="$WORKDIR/home" TMPDIR="$WORKDIR/tmp" PATH="$shims:$WORKDIR/sysbin" SHIM_LOG="$WORKDIR/shim.log" "$@" \
    /bin/bash "$repo/tests/e2e/rdr229-p3r-mvv.sh" > "$WORKDIR/out" 2>&1
  echo $?
}
mkdir -p "$WORKDIR/home" "$WORKDIR/tmp" "$WORKDIR/sysbin"
# The only system tools the gate calls, linked into a PATH of their own: the host's own java and VCS tool (macOS
# ships stubs of both under /usr/bin) must not satisfy a "missing" case.
for tool in bash env dirname rm mkdir tee tail cat head grep ls; do
  src="$(command -v "$tool")" || fail_loud_and_exit "the test host has no $tool"
  ln -s "$src" "$WORKDIR/sysbin/$tool"
done
# mktemp logs its call to the shim log before it runs: the gate's EXIT trap deletes its scratch dir, so a dir left behind
# proves nothing about whether it was made, but a logged mktemp call does. Section 2's positive control shows the log fires.
real_mktemp="$(command -v mktemp)" || fail_loud_and_exit "the test host has no mktemp"
printf '#!/bin/sh\necho "mktemp $*" >> "$SHIM_LOG"\nexec %s "$@"\n' "$real_mktemp" > "$WORKDIR/sysbin/mktemp"
chmod +x "$WORKDIR/sysbin/mktemp"

echo "== 1. an absent dependency or file exits 2 before anything runs"
for missing in uv java git; do
  repo="$WORKDIR/repo-no-$missing"; make_repo "$repo"
  shims="$WORKDIR/shims-no-$missing"
  make_shims "$shims" "$([[ $missing == uv ]] && echo 0 || echo 1)" "$([[ $missing == java ]] && echo 0 || echo 1)" \
    "$([[ $missing == git ]] && echo 0 || echo 1)"
  rc="$(run_gate "$repo" "$shims")"
  if [[ "$rc" == 2 ]] && grep -q "GATE ERROR: $missing is not on PATH" "$WORKDIR/out" && [[ ! -s "$WORKDIR/shim.log" ]]; then
    ok "no $missing: exit 2 naming it, no shim called, no mktemp called (no scratch dir made)"
  else
    bad "no $missing: rc=$rc; out: $(head -3 "$WORKDIR/out" | tr '\n' ' '); shim log: $(cat "$WORKDIR/shim.log" 2>/dev/null | tr '\n' ' ')"
  fi
done
# the three files the preflight names: a repo without one exits 2 naming it
shims_all="$WORKDIR/shims-all"; make_shims "$shims_all" 1 1 1
for gone in scripts/build-gate-jar.sh tests/e2e/rdr229_p3r_mvv_checks.py tests/e2e/lib/rdr229_p3r_report.py; do
  repo="$WORKDIR/repo-gone-$(basename "$gone")"; make_repo "$repo"
  rm -f "${repo:?}/${gone:?}"
  rc="$(run_gate "$repo" "$shims_all")"
  if [[ "$rc" == 2 ]] && grep -q "GATE ERROR: .*$(basename "$gone") is missing" "$WORKDIR/out" && [[ ! -s "$WORKDIR/shim.log" ]]; then
    ok "$(basename "$gone") missing: exit 2 naming it, nothing run"
  else
    bad "$gone missing: rc=$rc; out: $(head -3 "$WORKDIR/out" | tr '\n' ' ')"
  fi
done

echo "== 2. positive control and the build failure"
repo="$WORKDIR/repo-ctl"; make_repo "$repo"; shims="$WORKDIR/shims-ctl"; make_shims "$shims" 1 1 1
rc="$(run_gate "$repo" "$shims" FAKE_BUILD_RC=1)"
if [[ "$rc" == 2 ]] && grep -q "build-gate-jar.sh failed" "$WORKDIR/out" && grep -q '^build-gate-jar' "$WORKDIR/shim.log" \
   && grep -q '^mktemp ' "$WORKDIR/shim.log"; then
  ok "all present: preflight passes, mktemp is called (the section 1 probe fires), the jar build runs, its failure exits 2 (not 0)"
else
  bad "build failure: rc=$rc; out: $(tail -3 "$WORKDIR/out" | tr '\n' ' ')"
fi

echo "== 3. the substrate tests must have run to the end"
for mode in skipped errored missing no7 noguard onetest; do
  repo="$WORKDIR/repo-$mode"; make_repo "$repo"
  rc="$(run_gate "$repo" "$shims" FAKE_MODE=$mode)"
  if [[ "$rc" == 2 ]] && grep -q "did not run to the end" "$WORKDIR/out" && ! grep -q 'rdr229_p3r_report.py' "$WORKDIR/shim.log"; then
    ok "$mode: exit 2, and the report was never reached"
  else
    bad "$mode: rc=$rc; out: $(tail -3 "$WORKDIR/out" | tr '\n' ' ')"
  fi
done
repo="$WORKDIR/repo-complete"; make_repo "$repo"
printf 'import sys\nopen(sys.argv[0] + ".args", "w").write(" ".join(sys.argv[1:]))\nsys.exit(7)\n' > "$repo/tests/e2e/lib/rdr229_p3r_report.py"
rc="$(run_gate "$repo" "$shims" FAKE_MODE=complete)"
if [[ "$rc" == 7 ]] && grep -q 'report .*results.jsonl .*guard.jsonl' "$repo/tests/e2e/lib/rdr229_p3r_report.py.args"; then
  ok "a complete substrate run reaches the report with the results and the guard files, and the gate's status is the report's (a stub that exits 7)"
else
  bad "complete run did not end in the report's status: rc=$rc; shim log: $(cat "$WORKDIR/shim.log" | tr '\n' ' ')"
fi
if grep -q 'tests/e2e/rdr229_p3r_mvv_checks.py' "$WORKDIR/shim.log" && grep -q 'NX_TEST_SUBSTRATE_DATA_MOVES=1' "$GATE"; then
  ok "the substrate run is of the checks module, with the data-move worker the rename waits on"
else
  bad "the pytest call is not of the checks module"
fi
# Check 5 judges the engine's own pci_ index: the engine must boot with the tenant pool off (the pool turns the builder
# off) and the builder on, over a one-row threshold, on its fastest sweep.
posture_ok=1
for want in 'NX_TEST_TENANT_POOL=0' 'NX_SEARCH_PCI=1' 'NX_SEARCH_PCI_BUILD_MIN_ROWS=1' 'NX_SEARCH_PCI_SWEEP_SECONDS=60'; do
  grep -qE "^export $want\$" "$GATE" || { posture_ok=0; echo "    missing: export $want"; }
done
if [[ "$posture_ok" == 1 ]]; then ok "the gate boots the engine with the per-collection index builder on (pool off, PCI on, threshold 1, 60 s sweep)"
else bad "the gate does not give check 5 an engine that builds a per-collection index"; fi

echo "== 4. no exit path but the report's, and no cloud"
code_lines() { grep -vE '^\s*#' "$1"; }
detect_bad_exit() { code_lines "$1" | grep -nE '(^|[;&|[:space:]])exit[[:space:]]+0\b|skip[-_ ]?pass|\|\|[[:space:]]*true|SKIP' ; }
if [[ -z "$(detect_bad_exit "$GATE")" ]]; then ok "the gate has no 'exit 0', no skip vocabulary, no '|| true'"; else bad "a skip path: $(detect_bad_exit "$GATE")"; fi
printf 'x\nexit 0\n' > "$WORKDIR/ctl1.sh"; printf 'y || true\n' > "$WORKDIR/ctl2.sh"; printf 'echo skip-pass\n' > "$WORKDIR/ctl3.sh"
if [[ -n "$(detect_bad_exit "$WORKDIR/ctl1.sh")" && -n "$(detect_bad_exit "$WORKDIR/ctl2.sh")" && -n "$(detect_bad_exit "$WORKDIR/ctl3.sh")" ]]; then
  ok "positive control: the detector fires on exit 0, '|| true' and skip-pass"
else
  bad "the skip-path detector is blind to one of its own controls"
fi
if grep -qE '^export NX_ALLOW_PROD_WRITE' "$GATE"; then bad "NX_ALLOW_PROD_WRITE is exported for the whole gate"
else ok "NX_ALLOW_PROD_WRITE is given to the substrate pytest run only, never exported"; fi
last="$(code_lines "$GATE" | grep -v '^\s*$' | tail -1)"
[[ "$last" == 'exit "$REPORT_RC"' ]] && ok "the last command is exit \"\$REPORT_RC\"" || bad "the last command is: $last"
if grep -q 'uv run python -I "\$REPO_ROOT/tests/e2e/lib/rdr229_p3r_report.py" report' "$GATE"; then ok "REPORT_RC comes from the report subcommand"
else bad "REPORT_RC is not the report's status"; fi
# the pattern is built from parts so this file does not name the host it forbids
cloud_pat="conexus-nexus"'|'"api\\.conexus"
if [[ -z "$(code_lines "$GATE" | grep -E "$cloud_pat")$(code_lines "$CHECKS" | grep -E "$cloud_pat")" ]]; then ok "neither the gate nor its checks name a cloud host"
else bad "a cloud host is named"; fi
printf 'curl https://%s/v1\n' "api.conexus-nexus.com" > "$WORKDIR/ctl4.sh"
[[ -n "$(code_lines "$WORKDIR/ctl4.sh" | grep -E "$cloud_pat")" ]] && ok "positive control: the cloud-host detector fires" || bad "the cloud-host detector is blind"
for v in NX_SERVICE_URL NX_SERVICE_TOKEN VOYAGE_API_KEY; do
  if grep -qE "^unset .*\b$v\b" "$GATE"; then ok "$v is unset before the substrate runs"; else bad "$v is not unset by the gate"; fi
done

echo "== 5. the report"
mkdir -p "$WORKDIR/rep"
mk_results() {  # <results file> <guard file> <status of check 3> [guard status of check 3] [green_before of check 3]
  "$PY" - "$1" "$2" "$3" "${4:-RED}" "${5:-true}" <<'PYEOF'
import json, sys
results, guard, three, guard_three, green_three = sys.argv[1:6]
rows = [{"n": 0, "name": "fixture", "status": "PASS", "error": "", "evidence": {
    "name": "c", "new": "d", "collection_id": 1, "chunks": 2, "manifest": 2, "tree": "abc1234",
    "row": {"owner_id": "o", "embedding_model": "m"}, "name_owner": "n", "name_model": "v"}}]
for n in range(1, 8):
    st = three if n == 3 else "PASS"
    ev = {"examined": 2}
    if n == 7:
        ev.update(bare_subject_search="s", bare_subject_hits=0, bare_subject_exit=0)
    rows.append({"n": n, "name": f"check {n}", "status": st, "error": "boom\nline" if st != "PASS" else "", "evidence": ev})
open(results, "w").write("\n".join(json.dumps(r) for r in rows) + "\n")
g = []
for n in range(1, 8):
    if n == 3:
        g.append({"n": 3, "mutation": "a registry row touched", "expected_failure": "registry rows changed", "status": guard_three,
                  "green_before": green_three == "true", "mutated_status": "FAIL" if guard_three == "RED" else "PASS", "mutated_error": "x", "green_error": ""})
    else:
        g.append({"n": n, "mutation": f"mutation {n}", "expected_failure": "x", "status": "RED", "green_before": True,
                  "mutated_status": "FAIL", "mutated_error": "x", "green_error": ""})
open(guard, "w").write("\n".join(json.dumps(r) for r in g) + "\n")
PYEOF
}
report() { "$PY" "$REPORT" report "$@" > "$WORKDIR/rep/out" 2>&1; echo $?; }
mk_results "$WORKDIR/rep/all-pass.jsonl" "$WORKDIR/rep/guard-ok.jsonl" PASS
rc="$(report "$WORKDIR/rep/all-pass.jsonl" "$WORKDIR/rep/guard-ok.jsonl")"
[[ "$rc" == 0 ]] && grep -q "RESULT: PASS" "$WORKDIR/rep/out" && ok "seven PASS and seven RED guards: exit 0" || bad "all pass gave rc=$rc"
[[ "$(grep -c 'guard: RED as required' "$WORKDIR/rep/out")" == 7 ]] && ok "each of the seven checks prints the mutation that turned it red" || bad "the guard lines are not seven"
grep -q "NOTE (check 7)" "$WORKDIR/rep/out" && ok "a bare subject that finds nothing is printed as a NOTE, not hidden" || bad "no NOTE for the bare subject"
grep -q "NOTE (check 1).*force-prefix-change" "$WORKDIR/rep/out" && ok "the plain-label rename the gate does not run is named in a NOTE" || bad "no NOTE for the omitted --force-prefix-change rename"
# a check may carry several mutations, one guard row each: the check is proved only when every one is RED
{ cat "$WORKDIR/rep/guard-ok.jsonl"
  printf '%s\n' '{"n": 5, "mutation": "second mutation", "expected_failure": "x", "status": "NOT_RED", "green_before": true, "mutated_status": "PASS", "mutated_error": "", "green_error": ""}'
} > "$WORKDIR/rep/guard-two-rows.jsonl"
rc="$(report "$WORKDIR/rep/all-pass.jsonl" "$WORKDIR/rep/guard-two-rows.jsonl")"
[[ "$rc" == 2 ]] && grep -q "guard: NOT RED" "$WORKDIR/rep/out" && ok "a check with two mutations, one not red: exit 2" || bad "a second NOT_RED mutation gave rc=$rc"
mk_results "$WORKDIR/rep/one-fail.jsonl" "$WORKDIR/rep/guard-ok.jsonl" FAIL
rc="$(report "$WORKDIR/rep/one-fail.jsonl" "$WORKDIR/rep/guard-ok.jsonl")"
[[ "$rc" == 1 ]] && grep -q "check 3  FAIL" "$WORKDIR/rep/out" && grep -q "P3.7" "$WORKDIR/rep/out" && grep -q "RESULT: FAIL" "$WORKDIR/rep/out" \
  && ok "a FAIL: exit 1, named, with the Phase 3 step it waits on (P3.7)" || bad "one fail gave rc=$rc"
mk_results "$WORKDIR/rep/fail-noguard.jsonl" "$WORKDIR/rep/guard-notgreen.jsonl" FAIL NOT_RED false
rc="$(report "$WORKDIR/rep/fail-noguard.jsonl" "$WORKDIR/rep/guard-notgreen.jsonl")"
[[ "$rc" == 1 ]] && ok "a FAIL whose guard fixture was red too is still a FAIL (exit 1): the finding outranks the proof" || bad "fail with a red guard fixture gave rc=$rc"
mk_results "$WORKDIR/rep/error.jsonl" "$WORKDIR/rep/guard-ok.jsonl" ERROR
rc="$(report "$WORKDIR/rep/error.jsonl" "$WORKDIR/rep/guard-ok.jsonl")"
[[ "$rc" == 2 ]] && grep -q "GATE ERROR" "$WORKDIR/rep/out" && ok "a check that ERRORed (a gate fault): exit 2, not a FAIL" || bad "error gave rc=$rc"
mk_results "$WORKDIR/rep/not-red.jsonl" "$WORKDIR/rep/guard-not-red.jsonl" PASS NOT_RED true
rc="$(report "$WORKDIR/rep/not-red.jsonl" "$WORKDIR/rep/guard-not-red.jsonl")"
[[ "$rc" == 2 ]] && grep -q "guard: NOT RED" "$WORKDIR/rep/out" \
  && ok "a check the mutation did not turn red, though it passed green: exit 2 (a gate that cannot fail there)" || bad "not-red guard gave rc=$rc"
grep -v '"n": 5' "$WORKDIR/rep/guard-ok.jsonl" > "$WORKDIR/rep/guard-short.jsonl"
rc="$(report "$WORKDIR/rep/all-pass.jsonl" "$WORKDIR/rep/guard-short.jsonl")"
[[ "$rc" == 2 ]] && grep -q "guard: NOT RECORDED" "$WORKDIR/rep/out" && ok "a guard row missing: exit 2" || bad "missing guard row gave rc=$rc"
head -n 3 "$WORKDIR/rep/all-pass.jsonl" > "$WORKDIR/rep/short.jsonl"
rc="$(report "$WORKDIR/rep/short.jsonl" "$WORKDIR/rep/guard-ok.jsonl")"
[[ "$rc" == 1 ]] && grep -q "check 3  NOT RUN" "$WORKDIR/rep/out" && ok "a check that never ran: exit 1" || bad "missing check gave rc=$rc"
"$PY" "$REPORT" report "$WORKDIR/rep/does-not-exist.jsonl" "$WORKDIR/rep/guard-ok.jsonl" > /dev/null 2>&1
[[ "$?" == 2 ]] && ok "an uncaught exception in the report exits 2" || bad "the report's crash did not exit 2"
"$PY" "$REPORT" > /dev/null 2>&1
[[ "$?" == 2 ]] && ok "no arguments: usage, exit 2" || bad "the report's usage did not exit 2"

echo
echo "rdr229_p3r_mvv_guard_test.sh: $PASS passed, $FAIL failed"
[[ "$FAIL" -eq 0 ]]
