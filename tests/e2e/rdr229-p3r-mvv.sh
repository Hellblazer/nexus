#!/usr/bin/env bash
# This gate self-provisions a THROWAWAY PG + service (the pytest engine substrate: a hermetic PG and the stamped
# service jar of THIS checkout, a minted tenant per run) and writes only there, with a scratch NEXUS_CONFIG_DIR.
# The nexus-a2qhz production-write guard needs a reason-bearing opt-in for a dev checkout's subprocess writes; it is
# given to the substrate pytest run alone (NX_ALLOW_PROD_WRITE below, on that one command). Never production, never
# the cloud: no api.conexus-nexus.com address is read or written, and the engine binds a loopback port.
# RDR-229 P3.R (nexus-p2m1x.39): the Minimum Viable Validation, post-Phase 3 half, as a self-provisioning gate.
#
# The RDR's text (Minimum Viable Validation, last sentence): "After Phase 3, the same fixture is renamed and searched:
# the rename touches one registry row, its chunks and per-collection index are unchanged, and `store_put` to a new
# subject registers a collection with a minted label that `nx search --corpus <subject>` finds." Scope Verification:
# the validation "runs in the local-service gate during Phase 2 and again after Phase 3, and is not deferred".
#
# Seven checks, one per clause, each reported PASS, FAIL or ERROR with its evidence:
#   1. the fixture is renamed (nx collection rename): the registry row keeps its collection_id under the new label
#   2. nx search --corpus finds the renamed fixture's chunks (and the old label finds none)
#   3. the rename touches one registry row
#   4. its chunks and manifest rows are unchanged
#   5. its per-collection index is unchanged (the engine's own pci_ index on the collection's id: same oid, same file,
#      same predicate, and the predicate names the collection's current registry id)
#   6. store_put to a new subject registers a collection with a minted label (c<id>)
#   7. nx search --corpus <subject> finds it (typed as knowledge__<subject>; a bare subject is recorded, not asserted)
# The checks are tests/e2e/rdr229_p3r_mvv_checks.py on the engine substrate; the report is
# tests/e2e/lib/rdr229_p3r_report.py. The same run proves the gate can fail: a second test builds a fixture, runs each
# check green, breaks the one property each check judges (a registry row touched, chunk rows rewritten, the index
# rebuilt, an expectation moved) and demands that check go red for that reason. A check the guard could not turn red
# is a GATE ERROR. A FAIL is the finding: no check is weakened to be green, and the exit is 1 for any FAIL. A check that
# records ERROR (its own fixture or a dependency is wrong) exits 2: that says nothing about the code.
#
# FAILS LOUDLY, NEVER SKIP-PASSES: an absent dependency (uv, java, git, the service jar build) exits 2 naming it; the
# substrate run must report its two tests, none skipped and none errored; the fixture and each check must have
# recorded a result and examined at least one item; the guard must have recorded each of the seven.
#
# Usage:   tests/e2e/rdr229-p3r-mvv.sh
# Heavy (an engine build, a PG boot, an embedding model): from the laptop, run it as a background
#   lab-remote -c lab-m -- tests/e2e/rdr229-p3r-mvv.sh
# NX_GATE_BUILD_LAB_CLASS=<class> passes --lab-run <class> to the jar build, the form for a pool host when this script
# is NOT already inside a lab-run grant (scripts/build-gate-jar.sh).
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"

die() { echo "[p3r-mvv] GATE ERROR: $*" >&2; exit 2; }

# -- Preflight: every dependency, before any scratch dir or build ---------------------------------------------------
for tool in uv java git; do
  command -v "$tool" >/dev/null 2>&1 || die "$tool is not on PATH; this gate needs it and does not skip without it"
done
[ -f "$REPO_ROOT/scripts/build-gate-jar.sh" ] || die "scripts/build-gate-jar.sh is missing"
[ -f "$REPO_ROOT/tests/e2e/rdr229_p3r_mvv_checks.py" ] || die "tests/e2e/rdr229_p3r_mvv_checks.py is missing"
[ -f "$REPO_ROOT/tests/e2e/lib/rdr229_p3r_report.py" ] || die "tests/e2e/lib/rdr229_p3r_report.py is missing"

cd "$REPO_ROOT"
SCRATCH="$(mktemp -d "${TMPDIR:-/tmp}/nx-rdr229-p3r-mvv.XXXXXX")"
trap 'rm -rf "$SCRATCH"' EXIT
TREE="$(git rev-parse --short HEAD 2>/dev/null || echo nogit)"
DIRTY="$(git status --porcelain 2>/dev/null)" || DIRTY=""
[ -z "$DIRTY" ] || TREE="$TREE+uncommitted"
echo "[p3r-mvv] scratch: $SCRATCH (tree $TREE)"

# A scratch config dir, no ambient service endpoint, no Voyage key: the substrate is the local bge-768 engine.
export NEXUS_CONFIG_DIR="$SCRATCH/config"
mkdir -p "$NEXUS_CONFIG_DIR"
export NX_NO_TELEMETRY=1
unset NX_SERVICE_URL NX_SERVICE_TOKEN NX_SERVICE_HOST NX_SERVICE_PORT NEXUS_SERVICE_BIN NEXUS_SERVICE_JAR
unset VOYAGE_API_KEY NX_VOYAGE_API_KEY
unset NX_TEST_EXTERNAL_ENGINE_URL NX_TEST_EXTERNAL_TENANT_TOKEN
# The rename waits on the engine's name-key drop move, which its data-move worker runs: the substrate PG gets the
# product's own dml_utils bootstrap (pg_background, the library roles) before the engine migrates. Opt-in, read by
# tests/_engine_substrate.py only.
export NX_TEST_SUBSTRATE_DATA_MOVES=1
# Check 5 judges the engine's own per-collection index, so the engine boots as develop does (the tenant pool off: it is
# what turns the builder off, tests/_engine_substrate.py) with the builder on and a fixture's few chunks over its
# threshold. The builder sweeps every 60 s (its lowest setting); the checks wait for the index it makes.
export NX_TEST_TENANT_POOL=0
export NX_SEARCH_PCI=1
export NX_SEARCH_PCI_BUILD_MIN_ROWS=1
export NX_SEARCH_PCI_SWEEP_SECONDS=60

LAB_ARGS=()
[ -z "${NX_GATE_BUILD_LAB_CLASS:-}" ] || LAB_ARGS=(--lab-run "$NX_GATE_BUILD_LAB_CLASS")

# -- The service jar of this checkout, stamped (scripts/build-gate-jar.sh; cached on the build inputs) ---------------
echo "[p3r-mvv] building the stamped service jar"
"$REPO_ROOT/scripts/build-gate-jar.sh" ${LAB_ARGS[@]+"${LAB_ARGS[@]}"} >"$SCRATCH/build-jar.out" 2>&1 \
  || { tail -n 30 "$SCRATCH/build-jar.out" >&2; die "scripts/build-gate-jar.sh failed (output above)"; }
tail -n 3 "$SCRATCH/build-jar.out"

# -- Checks 1-7 and the guard: one fixture tenant on the engine substrate -----------------------------------------------
RESULTS="$SCRATCH/results.jsonl"
GUARD="$SCRATCH/guard.jsonl"
JUNIT="$SCRATCH/mvv-junit.xml"
: > "$RESULTS"
: > "$GUARD"
echo "[p3r-mvv] checks 1-7 and the guard on the engine substrate"
set +e
NX_ALLOW_PROD_WRITE="rdr229-p3r-mvv: self-provisioned throwaway engine substrate, minted tenant, scratch config (nexus-a2qhz)" \
  P3R_TREE="$TREE" P3R_RESULTS="$RESULTS" P3R_GUARD_RESULTS="$GUARD" \
  uv run pytest tests/e2e/rdr229_p3r_mvv_checks.py -p no:cacheprovider -q -rs --color=no \
  --junitxml="$JUNIT" 2>&1 | tee "$SCRATCH/mvv-pytest.out"
PYTEST_RC=${PIPESTATUS[0]}
set -e

# The substrate tests must have run: two tests, none skipped, none errored (an error is a setup failure, an
# infrastructure fault, not a FAIL of a check), and the fixture, the seven checks and the seven guard rows recorded.
JUNIT_FACTS="$(uv run python -I - "$JUNIT" "$RESULTS" "$GUARD" <<'PY'
import json, sys, xml.etree.ElementTree as ET
junit, results, guard = sys.argv[1:4]
try:
    root = ET.parse(junit).getroot()
except Exception as exc:  # noqa: BLE001
    print(f"ERROR no readable junit file ({exc})"); sys.exit(0)
suite = root if root.tag == "testsuite" else root.find("testsuite")
tests, skipped, errors = (int(suite.get(k, 0)) for k in ("tests", "skipped", "errors"))
seen = sorted({json.loads(l)["n"] for l in open(results) if l.strip()})
guarded = sorted({json.loads(l)["n"] for l in open(guard) if l.strip()})
if tests != 2 or skipped or errors or seen != [0, 1, 2, 3, 4, 5, 6, 7] or guarded != [1, 2, 3, 4, 5, 6, 7]:
    print(f"ERROR tests={tests} skipped={skipped} errors={errors} recorded={seen} guarded={guarded} (want 2 tests, 0 skipped, "
          "0 errors, records for the fixture and checks 1-7, guard rows for checks 1-7)")
else:
    print("OK")
PY
)"
[ "$JUNIT_FACTS" = "OK" ] || die "the engine-substrate tests did not run to the end: ${JUNIT_FACTS#ERROR } (pytest rc=$PYTEST_RC; output above)"

# -- The report; its exit status is the gate's ---------------------------------------------------------------------
set +e
uv run python -I "$REPO_ROOT/tests/e2e/lib/rdr229_p3r_report.py" report "$RESULTS" "$GUARD"
REPORT_RC=$?
set -e
exit "$REPORT_RC"
