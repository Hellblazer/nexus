#!/usr/bin/env bash
# nexus-lp2qo: native-image smoke test. Boots the native binary against a
# pgvector Postgres and asserts the full runtime path works: liquibase migration
# applies, and jOOQ INSERT / SELECT / Postgres-FTS-search all return 200 with
# real rows. Exits non-zero on any failure — used as the CI native gate and for
# local verification.
#
# Env (optional):
#   NX_DB_URL / NX_DB_USER / NX_DB_PASS  — point at an existing Postgres.
#       When unset, a throwaway pinned pgvector container is started.
#   BIN  — path to the native binary (default: target/nexus-service)
#   NATIVE_SMOKE_ONLY=completion  — stop after the boot, the migration check and the RDR-229
#       completion check (ci.yml's PR trip-wire, nexus-clfse.4), booted in the cloud shape (dummy
#       Voyage key unless NX_VOYAGE_API_KEY is set, empty model dir, dead-port proxy). Unset runs everything.
#   NATIVE_SMOKE_COMPLETION_WAIT_S  — seconds the completion poll waits (default 60).
#   NATIVE_SMOKE_BOOT_FLOOR_WAIT_S  — seconds the boot-floor poll waits for /v1/status boot_floor.held (default 240,
#       nexus-p2m1x.34); the wait fails at once if the engine exits, and each poll is bounded at 5 s.
#
# The two "real Python client" probes below (T1, then memory/plans/taxonomy/
# chash) live in service/smoke-probes/*.py, not inline here (nexus-cm5km) --
# tests/test_native_smoke_client_probes.py runs the IDENTICAL files against
# a self-provisioned engine substrate, so a regression in either probe is
# caught by the unit suite, not only by a native-image release build.
set -uo pipefail
cd "$(dirname "$0")"
BIN="${BIN:-target/nexus-service}"
[ -x "$BIN" ] || { echo "FAIL: native binary not found/executable at $BIN"; exit 2; }
# nexus-clfse.4: any value but the one stage is a typo that would otherwise run the whole smoke, so refuse it.
case "${NATIVE_SMOKE_ONLY:-}" in ""|completion) ;; *) echo "FAIL: NATIVE_SMOKE_ONLY='$NATIVE_SMOKE_ONLY' is not a stage (the only one is: completion)"; exit 2 ;; esac

# nexus-eex5m: every scratch file (service logs, curl bodies, SIGTERM-probe exit
# codes) lives in ONE per-run private dir. Fixed /tmp names broke a shared box:
# /tmp is sticky, so whichever user ran last (ghrunner release job vs a human's
# validation run) owned the files and the next user's redirects failed with
# "Permission denied", surfacing as bogus service-startup / ort_run_cancelled
# FAILs against a healthy binary. mktemp -d is mode 0700 and unique per run.
# Template form (no -t) works on both GNU and BSD mktemp.
SMOKE_TMP=$(mktemp -d "${TMPDIR:-/tmp}/native-smoke.XXXXXX") \
  || { echo "FAIL: cannot create scratch dir under ${TMPDIR:-/tmp}"; exit 2; }
export SMOKE_TMP

# nexus-ub4ge: bounded docker and psql calls. GNU timeout on Linux runners; gtimeout from
# Homebrew coreutils on a Mac; neither on a vanilla Mac, where the call runs unbounded as before.
# --foreground keeps the command in the shell's process group, so a terminal's Ctrl-C reaches it (nexus-rc4pz).
# The command runs in the background and the shell waits for it: bash holds a trap until a foreground
# command returns, so a SIGINT that reached the shell alone (just before the command forked, or sent to
# the shell only) waited out the command, up to 600 s. `wait` returns at once on a trapped signal.
# A background command of a non-interactive bash starts with SIGINT and SIGQUIT ignored, and bash 3.2
# (a Mac's /bin/bash) cannot undo that with trap, so perl restores them before the exec; without perl
# the command runs in the foreground, as before. The INT trap stops the command (the timeout forwards
# the signal), then re-raises on the script: uutils timeout (coreutils 0.8.0 on chas) exits 2 on SIGINT
# where GNU re-raises it, and bash goes on unless its child died by the signal, so the script dies by
# SIGINT and a bash caller stops too. It is set at top level because bash resets traps inside $(...).
# Until perl has reset it (a few ms, more on a loaded host) the child ignores SIGINT, so for a call under
# 2 s old, _bounded_stop repeats INT every 50 ms while the child lives (an older call gets the one INT, as a
# terminal sends it). Two seconds on it sends TERM, which the child never ignores, and two more KILL, to the
# child and every process under it: timeout does not pass KILL on, so killing it alone would leave a command
# that ignores INT and TERM running. Then it waits. A SIGINT between the fork and the pid being stored is
# held in _BOUNDED_INT and acted on once it is.
# Still deferred, as before: a Ctrl-C while a call runs inside $(...) (no trap is set there) is held until
# the substitution ends.
_bounded_tree() {
  ps -A -o pid= -o ppid= | awk -v r="$1" '{ a[NR] = $1; p[$1] = $2 } END { s[r] = 1; do { c = 0; for (i = 1; i <= NR; i++) if (!(a[i] in s) && (p[a[i]] in s)) { s[a[i]] = 1; c = 1 } } while (c); for (k in s) print k }'
}
_bounded_stop() {
  local i=0 young=""
  [ $((SECONDS - ${_BOUNDED_T0:-0})) -lt 2 ] && young=1
  kill -INT "$1" 2>/dev/null
  while [ "$i" -lt 40 ]; do
    sleep 0.05
    kill -0 "$1" 2>/dev/null || break
    [ -z "$young" ] || kill -INT "$1" 2>/dev/null
    i=$((i + 1))
  done
  if kill -0 "$1" 2>/dev/null; then
    kill -TERM "$1" 2>/dev/null
    i=0
    while [ "$i" -lt 40 ] && kill -0 "$1" 2>/dev/null; do sleep 0.05; i=$((i + 1)); done
  fi
  # shellcheck disable=SC2046
  if kill -0 "$1" 2>/dev/null; then kill -KILL "$1" $(_bounded_tree "$1") 2>/dev/null; fi
  wait "$1" 2>/dev/null
  return 0
}
_bounded_int() {
  if [ -n "${_BOUNDED_LAUNCH:-}" ]; then _BOUNDED_INT=1; return 0; fi
  trap - INT
  [ -z "${_BOUNDED_PID:-}" ] || _bounded_stop "$_BOUNDED_PID"
  kill -INT $$
}
_bounded() {
  local secs="$1"; shift
  if command -v timeout >/dev/null 2>&1; then set -- timeout --foreground "$secs" "$@"
  elif command -v gtimeout >/dev/null 2>&1; then set -- gtimeout --foreground "$secs" "$@"; fi
  command -v perl >/dev/null 2>&1 || { "$@"; return; }
  _BOUNDED_INT=""
  _BOUNDED_T0=$SECONDS
  _BOUNDED_LAUNCH=1
  PERL_BADLANG=0 perl -e '$SIG{INT} = $SIG{QUIT} = "DEFAULT"; exec {$ARGV[0]} @ARGV; print STDERR "$ARGV[0]: $!\n"; exit 127' -- "$@" <&0 &
  _BOUNDED_PID=$!
  _BOUNDED_LAUNCH=""
  [ -z "$_BOUNDED_INT" ] || _bounded_int
  wait "$_BOUNDED_PID"
  local rc=$?
  _BOUNDED_PID=""
  return "$rc"
}
trap '_bounded_int' INT

# nexus-rc4pz: every port here comes from a probe that binds port 0 and closes the socket, so another
# process can take the port before the engine or docker binds it. names_a_taken_port <file>: the file
# names that failure: the JDK's BindException and docker's proxy say "Address already in use", Windows
# says "Only one usage of each socket address", docker says "port is already allocated". Such a start
# gets one retry on a fresh port; every other failure is final.
names_a_taken_port() {
  grep -qiF -e 'Address already in use' -e 'only one usage of each socket address' -e 'port is already allocated' "$1"
}

OWN_PG=0
if [ -z "${NX_DB_URL:-}" ]; then
  OWN_PG=1
  # nexus-ub4ge: a per-run container name, so this run's `docker rm -f` can never remove a
  # concurrent smoke's database (the fixed name lp2qo-smoke-pg could), published on loopback
  # only (its password is nexus:nexus).
  PGNAME="nx-smoke-pg-$$-${RANDOM}"
  PGPORT=$(python3 -c "import socket;s=socket.socket();s.bind(('',0));print(s.getsockname()[1]);s.close()")
  start_pg() {
    _bounded 600 docker run -d --name "$PGNAME" -e POSTGRES_DB=nexus -e POSTGRES_USER=nexus \
      -e POSTGRES_PASSWORD=nexus -p "127.0.0.1:${PGPORT}:5432" pgvector/pgvector@sha256:b513c48566e4777cd3370451400000c78eda6a08131d68f4c31d4a76f27bd8fd >/dev/null 2>"$SMOKE_TMP/pg-run.err"
    local rc=$?
    cat "$SMOKE_TMP/pg-run.err" >&2
    return "$rc"
  }
  if ! start_pg; then
    names_a_taken_port "$SMOKE_TMP/pg-run.err" \
      || { echo "FAIL: could not start the throwaway pgvector container $PGNAME"; exit 2; }
    echo "  retry  pgvector host port $PGPORT was taken before the container could bind it (port is already allocated); one more start on a fresh port"
    _bounded 60 docker rm -f "$PGNAME" >/dev/null 2>&1
    PGPORT=$(python3 -c "import socket;s=socket.socket();s.bind(('',0));print(s.getsockname()[1]);s.close()")
    start_pg || { echo "FAIL: could not start the throwaway pgvector container $PGNAME"; exit 2; }
  fi
  PG_UP=0
  for _ in $(seq 1 90); do
    _bounded 10 docker exec "$PGNAME" pg_isready -U nexus >/dev/null 2>&1 && { PG_UP=1; break; }
    sleep 1
  done
  [ "$PG_UP" = "1" ] || { echo "FAIL: throwaway pgvector $PGNAME not ready after 90 s"; _bounded 60 docker rm -f "$PGNAME" >/dev/null 2>&1; exit 2; }
  sleep 2
  export NX_DB_URL="jdbc:postgresql://localhost:${PGPORT}/nexus"
  export NX_DB_USER=nexus NX_DB_PASS=nexus
fi

SVCPORT=$(python3 -c "import socket;s=socket.socket();s.bind(('',0));print(s.getsockname()[1]);s.close()")
export NX_SERVICE_PORT=$SVCPORT NX_SERVICE_TOKEN=smoketoken NX_EMBED_MODE=onnx
# RDR-223 P3.2 (nexus-z0o2p.24): an unset NX_OWNERLESS_WRITE_MODE is log-only on the engine; the smoke
# runs the posture the local launch ships (enforce) unless the caller asks for the log-only census.
export NX_OWNERLESS_WRITE_MODE="${NX_OWNERLESS_WRITE_MODE:-enforce}"
# RDR-236 P4 Step 2c (nexus-6pfgb.66): the same for NX_CHUNK_KEY_CHECK_MODE (an unset value is log-only on the
# engine): the smoke runs the posture the local launch ships (enforce) unless the caller asks for log-only.
export NX_CHUNK_KEY_CHECK_MODE="${NX_CHUNK_KEY_CHECK_MODE:-enforce}"
# The real-client probes below run `uv run python` from THIS checkout, which the
# nexus-a2qhz production-write guard classifies as a dev checkout: every HTTP
# write it makes needs the reason-bearing opt-in or it is refused (burned
# engine-service-v0.1.101: all three native legs FAILed the smoke this way while
# --shakeout, which drives this script from an installed wheel, stayed green).
# The target is the throwaway pgvector this script provisioned, never production.
export NX_ALLOW_PROD_WRITE="native-smoke: throwaway pgvector provisioned by this script (nexus-a2qhz)"

# nexus-rxqqd review follow-up (substantive-critic): when OWN_PG=1 (default),
# the whole throwaway docker container is torn down at exit, so the rows the
# curl assertions / real-Python-client blocks below write are irrelevant.
# When pointed at an EXTERNAL NX_DB_URL, though, those SAME rows have no
# cleanup path today and accumulate in whatever real Postgres was passed in.
# The real-Python-client blocks (which already have delete/close primitives
# on hand) best-effort clean up their own rows when this is set; the
# curl-only assertions near the top of this file are lower-priority (no
# convenient single-call delete without adding new curl plumbing) and are
# left as a smaller, separately-trackable residual if this ever bites --
# tracked as nexus-hnh20.
NATIVE_SMOKE_CLEANUP_ROWS=0
[ "$OWN_PG" != "1" ] && NATIVE_SMOKE_CLEANUP_ROWS=1

cleanup() {
  local rc=$?
  [ -n "${SVCPID:-}" ] && kill "$SVCPID" 2>/dev/null
  [ "$OWN_PG" = "1" ] && _bounded 60 docker rm -f "$PGNAME" >/dev/null 2>&1
  # nexus-rxqqd review follow-up (code-review-expert): the real-Python-client
  # blocks below create their own mktemp -d NEXUS_CONFIG_DIR isolation dirs
  # and rm -rf them on their own normal-path exit, but a Ctrl-C (or any other
  # signal) mid-`uv run` skipped straight past that rm -rf and leaked the
  # tmpdir on disk. Covering both here too so the EXIT trap is the actual
  # backstop, not just the happy path.
  [ -n "${T1_PY_TMPDIR:-}" ] && rm -rf "$T1_PY_TMPDIR"
  [ -n "${T2_PY_TMPDIR:-}" ] && rm -rf "$T2_PY_TMPDIR"
  [ -n "${TUPLES_PY_TMPDIR:-}" ] && rm -rf "$TUPLES_PY_TMPDIR"
  # nexus-eex5m: drop the scratch dir on success; on failure keep it (logs are
  # the only post-mortem for a native crash) and say where it is.
  if [ "$rc" = "0" ]; then
    rm -rf "$SMOKE_TMP"
  else
    echo "native-smoke: FAILED (exit $rc); logs kept in $SMOKE_TMP" >&2
  fi
  return "$rc"
}
trap cleanup EXIT

# nexus-8ool4: the engine extracts ONNX Runtime's native libraries once into
# NX_ORT_NATIVE_DIR and loads them from there; onnxruntime-java still makes an
# (empty) onnxruntime-java<random> directory under java.io.tmpdir. Point both at
# the per-run scratch dir so the checks below read what THIS native binary did,
# not the machine's real cache or /tmp.
export NX_ORT_NATIVE_DIR="$SMOKE_TMP/ort_native"
mkdir -p "$SMOKE_TMP/jtmp"

# nexus-9gaj7: -Duser.timezone=UTC defense-in-depth alongside Main.main's
# in-process TimeZone.setDefault(UTC) pin (asserted at boot, fails loud).
# nexus-clfse.4: the completion stage runs where nothing is provisioned (ci.yml's trip-wire job has no primed bge model and no
# Voyage key), and an engine with neither family built exits at boot with event=no_embedder_available. So that stage boots the
# cloud shape the voyage-mode phase below uses: a dummy key, an EMPTY model directory (a box with the real models in ~/.cache
# stays Voyage-only), and an HTTPS_PROXY on a dead port so nothing leaves the box. The completion sample does not depend on the
# embedder, so what it asserts is the same. Scoped to the engine's own environment (env), never exported: the script's curls
# and the probes below read the process environment. Other runs keep the local onnx shape.
SVC_ENV=()
if [ "${NATIVE_SMOKE_ONLY:-}" = "completion" ]; then
  mkdir -p "$SMOKE_TMP/no-onnx-models"
  CW_DEADPORT=$(python3 -c "import socket;s=socket.socket();s.bind(('',0));print(s.getsockname()[1]);s.close()")
  SVC_ENV=("NX_ONNX_MODEL_DIR=$SMOKE_TMP/no-onnx-models" "NX_VOYAGE_API_KEY=${NX_VOYAGE_API_KEY:-dummy-smoke-key}" "HTTPS_PROXY=http://127.0.0.1:${CW_DEADPORT}")
fi
start_service() {
  env ${SVC_ENV[@]+"${SVC_ENV[@]}"} "$BIN" -Duser.timezone=UTC -Djava.io.tmpdir="$SMOKE_TMP/jtmp" > "$SMOKE_TMP/svc.log" 2>&1 &
  SVCPID=$!
  U="http://localhost:${SVCPORT}"
}
# wait_healthy: 0 healthy, 1 the engine exited, 2 not healthy after 60 polls. A 200 from /health
# counts only once OUR engine has logged that it serves SVCPORT: a process that took the port can
# answer /health while our engine dies at its bind (nexus-rc4pz).
wait_healthy() {
  local _
  for _ in $(seq 1 60); do
    kill -0 "$SVCPID" 2>/dev/null || return 1
    curl -fsS "$U/health" >/dev/null 2>&1 \
      && grep -qF "event=service_started port=$SVCPORT" "$SMOKE_TMP/svc.log" && return 0
    sleep 1
  done
  return 2
}

start_service
wait_healthy; HEALTH=$?
# nexus-rc4pz: SVCPORT comes from the probe above, so the engine can die at its bind with the JDK's
# uncaught BindException. That boot gets one retry on a fresh port (the first log is kept as
# svc.port-taken.log); any other failure is final, as before.
if [ "$HEALTH" = "1" ] && names_a_taken_port "$SMOKE_TMP/svc.log"; then
  echo "  retry  port $SVCPORT was taken before the engine bound it (Address already in use); one more boot on a fresh port"
  wait "$SVCPID" 2>/dev/null
  mv "$SMOKE_TMP/svc.log" "$SMOKE_TMP/svc.port-taken.log"
  SVCPORT=$(python3 -c "import socket;s=socket.socket();s.bind(('',0));print(s.getsockname()[1]);s.close()")
  export NX_SERVICE_PORT=$SVCPORT
  start_service
  wait_healthy; HEALTH=$?
fi
[ "$HEALTH" = "1" ] && { echo "FAIL: service exited during startup"; tail -40 "$SMOKE_TMP/svc.log"; exit 1; }
[ "$HEALTH" = "0" ] || { echo "FAIL: service never became healthy"; tail -40 "$SMOKE_TMP/svc.log"; exit 1; }

# RDR-218 Gap 2 (nexus-ijue9.7): the SOCKET FAMILY of the listener.
#
# Ipv4StackFeature bakes java.net.preferIPv4Stack=true into the native image,
# because binding 127.0.0.1 on Linux otherwise opens a dual-stack AF_INET6
# socket on ::ffff:127.0.0.1 that WSL2's localhost relay will not forward --
# a service that is demonstrably listening and unreachable from Windows.
#
# THIS CHECK EXISTS BECAUSE THE ORIGINAL VERIFICATION WAS A ONE-OFF. The
# mechanism was proven by a manual native build plus a /proc read; nothing
# then watched it, so a pom.xml edit dropping the --features= buildArg, or a
# GraalVM upgrade changing RuntimeSystemProperties, would regress it silently
# and the only symptom would be on a platform this suite never runs on.
#
# NOT ASSERTED ON NON-LINUX: /proc/net/tcp* is the only honest observation of
# the family (java.net reports Inet4Address for BOTH families, so the Java API
# cannot see this at all), and it does not exist on macOS. Skipping is stated
# rather than silent, so a run that could not check says so.
#
# COUNTED THE WAY THE JAVA TEST COUNTS: the LOCAL address column, in the
# LISTEN state, not "the port appears somewhere on the line". A bare grep
# for the port is wrong in both directions here, and this script creates
# both cases itself. It probes the service over HTTP, so /proc/net/tcp
# carries ESTABLISHED rows whose local port IS the service port: those
# inflate the IPv4 count, so the "at least one IPv4 row" assert can pass
# without any listener at all, and if a probe connects over v6 they put a
# row in the IPv6 table, failing the "no IPv6 row" assert on a correctly
# IPv4-only listener. st=0A is TCP_LISTEN; $2 is local_address.
if [ -r /proc/net/tcp ] && [ -r /proc/net/tcp6 ]; then
  HEXPORT=$(printf "%04X" "$SVCPORT")
  count_listeners() {
    awk -v port=":$1" 'NR>1 && $4=="0A" && index($2, port) == length($2)-length(port)+1 { n++ } END { print n+0 }' "$2"
  }
  V4=$(count_listeners "$HEXPORT" /proc/net/tcp)
  V6=$(count_listeners "$HEXPORT" /proc/net/tcp6)
  echo "socket family: ipv4_table=$V4 ipv6_table=$V6 (port $SVCPORT / 0x$HEXPORT, LISTEN rows only)"
  if [ "${V4:-0}" -lt 1 ]; then
    echo "FAIL: listener is not in the IPv4 socket table."
    echo "      Ipv4StackFeature did not take. Check that pom.xml's -Pnative"
    echo "      buildArgs still carry --features=dev.nexus.service.Ipv4StackFeature,"
    echo "      and that RuntimeSystemProperties.register still runs in"
    echo "      beforeAnalysis (afterRegistration fails: the support singleton"
    echo "      is not registered that early)."
    fail_family=1
  fi
  if [ "${V6:-0}" -ne 0 ]; then
    echo "FAIL: listener is ALSO in the IPv6 table; the socket is dual-stack."
    fail_family=1
  fi
  [ "${fail_family:-0}" = "1" ] && { tail -40 "$SMOKE_TMP/svc.log"; exit 1; }
  echo "socket family: OK (IPv4-only, forwardable by the WSL2 relay)"
else
  echo "socket family: SKIPPED (no /proc/net/tcp*; not Linux). The family is"
  echo "               unverified on this host by construction, not by passing."
fi

# Migration must have applied (changeset_count > 0).
VER=$(curl -fsS -H "Authorization: Bearer smoketoken" "$U/version")
echo "version: $VER"
echo "$VER" | grep -qE '"schema_changeset_count":[1-9]' || { echo "FAIL: migration did not apply"; tail -40 "$SMOKE_TMP/svc.log"; exit 1; }

fail=0
assert() { # name expected_code curl-args...
  local name="$1" exp="$2"; shift 2
  local code; code=$(curl -s -o "$SMOKE_TMP/ns.out" -w "%{http_code}" "$@")
  if [ "$code" = "$exp" ]; then echo "  ok   $name -> $code"; else echo "  FAIL $name -> $code (want $exp): $(head -c160 "$SMOKE_TMP/ns.out")"; fail=1; fi
}
A=(-H "Authorization: Bearer smoketoken"); J=(-H "Content-Type: application/json")

# nexus-p2m1x: RDR-229's boot-time completion work must START in the native image. JVM tests load db/rdr229/* from the
# classpath, so a resource missing from resource-config.json never failed them; in the binary FkTwins threw "is not on the
# classpath" from a static holder (ExceptionInInitializerError out of CompletionBootWork.atBoot, logged as
# event=rdr229_completion_not_started) and the work never ran (v0.1.200 to v0.1.202). Its first sample is taken at start(), so
# GET /v1/status carries "rdr229_completion":{"gate1":... once it runs; the field is absent until then. Bounded poll, no skip.
echo "RDR-229 completion work (nexus-p2m1x):"
# NATIVE_SMOKE_COMPLETION_WAIT_S bounds the poll (default 60); a test of the failing engine sets it low.
CW_WAIT="${NATIVE_SMOKE_COMPLETION_WAIT_S:-60}"
case "$CW_WAIT" in ''|*[!0-9]*) echo "FAIL: NATIVE_SMOKE_COMPLETION_WAIT_S='$CW_WAIT' is not a whole number of seconds"; exit 2 ;; esac
cw_deadline=$(( $(date +%s) + CW_WAIT ))
cw_seen=0
while [ "$(date +%s)" -lt "$cw_deadline" ]; do
  cw_status=$(curl -fsS "${A[@]}" "$U/v1/status" 2>/dev/null || true)
  if [[ "$cw_status" == *'"rdr229_completion":{"gate1":'* ]]; then cw_seen=1; break; fi
  sleep 1
done
cw_bad=$(grep -c -E -- 'ExceptionInInitializerError|is not on the classpath|event=rdr229_completion_not_started|event=leaf_index_pass_not_started' "$SMOKE_TMP/svc.log" || true)
if [ "$cw_bad" != "0" ]; then
  echo "  FAIL svc.log has $cw_bad RDR-229 completion start failure line(s):"
  grep -m 6 -E -- 'ExceptionInInitializerError|is not on the classpath|event=rdr229_completion_not_started|event=leaf_index_pass_not_started' "$SMOKE_TMP/svc.log" || true; fail=1
else
  echo "  ok   svc.log has no ExceptionInInitializerError, 'is not on the classpath' or rdr229_completion_not_started line"
fi
if [ "$cw_seen" = "1" ]; then
  echo "  ok   /v1/status reports rdr229_completion (the completion check ran its first sample)"
else
  echo "  FAIL /v1/status has no rdr229_completion field after ${CW_WAIT} s; the completion work did not start:"
  cw_status=$(curl -s "${A[@]}" "$U/v1/status" 2>/dev/null || true)
  echo "${cw_status:0:600}"; fail=1
fi

# nexus-clfse.4: NATIVE_SMOKE_ONLY=completion stops here. ci.yml's PR trip-wire runs this much against the quick-build
# binary it has just built (the boot, the migration check and the completion check above), so a native binary that cannot
# start RDR-229's completion work fails on the stack tip and not at the release. The rest of the script (the real-client
# probes, the voyage and boot-shape boots) stays a release gate: it needs uv, the ONNX models and minutes more.
if [ "${NATIVE_SMOKE_ONLY:-}" = "completion" ]; then
  if [ "$fail" != "0" ]; then echo "native-smoke (completion only): FAILED"; exit 1; fi
  echo "native-smoke (completion only): ok, stopped before the jOOQ runtime path"
  exit 0
fi

# nexus-p2m1x.34 (RDR-229 P4.0): a fresh engine answers /health and serves migration-only until gate 3 latches and the
# name-key drop move completes, refusing every collection-scoped route (taxonomy, chash, catalog, ...) with 503 boot_floor.
# Poll /v1/status once a second until boot_floor.held is true, bounded like the Windows smoke (scripts/engine_windows_smoke.py
# wait_boot_floor, 3f95915198); a floor that never lifts fails here naming what it waits for, not as a wall of 503s below.
echo "RDR-229 boot floor (nexus-p2m1x.34):"
BF_WAIT="${NATIVE_SMOKE_BOOT_FLOOR_WAIT_S:-240}"
case "$BF_WAIT" in ''|*[!0-9]*) echo "FAIL: NATIVE_SMOKE_BOOT_FLOOR_WAIT_S='$BF_WAIT' is not a whole number of seconds"; exit 2 ;; esac
bf_floor() { # prints the boot_floor block of /v1/status as JSON, or nothing when the body has none
  python3 -c 'import json,sys
try:
    b=json.load(sys.stdin).get("boot_floor")
except Exception:
    b=None
print(json.dumps(b) if isinstance(b,dict) else "")'
}
bf_waited=0
while :; do
  # -m 5: a connection that hangs must not outlast the bound; the status is read before it is parsed so a curl failure
  # (unreachable) is told apart from a body with no boot_floor block.
  bf_body=$(curl -fsS -m 5 "${A[@]}" "$U/v1/status" 2>/dev/null); bf_rc=$?
  bf_block=$(printf '%s' "$bf_body" | bf_floor)
  if [[ "$bf_block" == *'"held": true'* ]]; then break; fi
  if ! kill -0 "$SVCPID" 2>/dev/null; then
    echo "  FAIL the engine exited during the boot-floor wait (after ${bf_waited} s); the end of its log:"
    tail -40 "$SMOKE_TMP/svc.log"; exit 1
  fi
  if [ "$bf_waited" -ge "$BF_WAIT" ]; then
    if [ "$bf_rc" != "0" ]; then bf_seen="/v1/status unreachable (curl exit $bf_rc)"
    elif [ -z "$bf_block" ]; then bf_seen="/v1/status has no boot_floor field"
    else bf_seen="boot_floor: $bf_block"; fi
    echo "  FAIL the engine's boot floor did not lift within ${BF_WAIT} s on a fresh store ($bf_seen)"
    tail -40 "$SMOKE_TMP/svc.log"; exit 1
  fi
  sleep 1; bf_waited=$((bf_waited + 1))
done
echo "  ok   boot floor held after ${bf_waited} s (boot_floor: $bf_block)"

echo "jOOQ runtime path:"
assert "memory/put (INSERT)"   200 "${A[@]}" "${J[@]}" -X POST -d '{"project":"smoke","title":"a","content":"native ok","tags":"t","ttl":30}' "$U/v1/memory/put"
assert "memory/get (SELECT)"   200 "${A[@]}" "$U/v1/memory/get?project=smoke&title=a"
assert "memory/search (FTS)"   200 "${A[@]}" "${J[@]}" -X POST -d '{"query":"native","project":"smoke"}' "$U/v1/memory/search"
assert "memory/list"           200 "${A[@]}" "$U/v1/memory/list?project=smoke"
assert "plans/search"          200 "${A[@]}" "${J[@]}" -X POST -d '{"query":"q","project":"smoke"}' "$U/v1/plans/search"
assert "taxonomy/topics"       200 "${A[@]}" "$U/v1/taxonomy/topics?collection=knowledge__x"
assert "chash/distinct"        200 "${A[@]}" "$U/v1/chash/distinct_collections"

# nexus-onjvy read routes. Added WITH the routes, not after the tag: this script
# is the only place the NATIVE binary's routing is exercised, and a route that
# works under the JVM can still 404 or 500 in the native image (GraalVM
# reflection config). Discovering that post-tag is what burned v0.1.53 -> .54.
# Empty-result 200s are the assertion — these run against a fresh DB, so the
# point is that the route EXISTS and serves, not that it finds rows.
assert "telemetry/hook_failures/list" 200 "${A[@]}" "$U/v1/telemetry/hook_failures/list?days=1&limit=5"
# doc_id must be a full 64-hex chash since RDR-194 P3c (bytea doc_id; the
# handler 400s any other width). sha256("native-smoke-doc") — a valid,
# deterministically-absent id: the probe asserts the read path, not data.
assert "taxonomy/assignments/details" 200 "${A[@]}" "${J[@]}" -X POST -d '{"doc_ids":["5dfa67d7a291e17721dd5e656b9d2459dad589592cff1dc27ff083ca252c7138"]}' "$U/v1/taxonomy/assignments/details"
assert "taxonomy/hubs (staleness)"    200 "${A[@]}" "$U/v1/taxonomy/hubs?min_collections=2"

# nexus-tjyzn: gzip in the NATIVE image (java.util.zip needs zlib linked in). A body of
# 1 KiB or more to a client sending Accept-Encoding: gzip must come back compressed and
# decode to the identity body; a fresh DB serves only small bodies, so store one 3 KB note.
echo "gzip response path:"
BIGNOTE=$(python3 -c "print('native gzip smoke ' * 170)")
assert "memory/put (3 KB note)" 200 "${A[@]}" "${J[@]}" -X POST \
  -d "{\"project\":\"smoke\",\"title\":\"gzip\",\"content\":\"$BIGNOTE\",\"tags\":\"t\",\"ttl\":30}" "$U/v1/memory/put"
# memory/get counts reads, so two reads differ (access count, last access): the check
# decodes ONE gzip response and compares the stored note, not two bodies.
curl -s -D "$SMOKE_TMP/gz.hdr" -o "$SMOKE_TMP/gz.raw" -H "Accept-Encoding: gzip" "${A[@]}" "$U/v1/memory/get?project=smoke&title=gzip"
if grep -qi '^content-encoding: *gzip' "$SMOKE_TMP/gz.hdr" \
   && python3 -c "
import gzip, json, sys
raw = open(sys.argv[1], 'rb').read()
body = gzip.decompress(raw)
sys.exit(0 if json.loads(body).get('content', '').strip() == sys.argv[2].strip() and len(raw) < len(body) else 1)
" "$SMOKE_TMP/gz.raw" "$BIGNOTE"; then
  echo "  ok   gzip: $(wc -c < "$SMOKE_TMP/gz.raw" | tr -d ' ') compressed bytes decode to the stored 3 KB note"
else
  echo "  FAIL gzip: no Content-Encoding: gzip, or the body does not decode to the stored note"; head -12 "$SMOKE_TMP/gz.hdr"; fail=1
fi
if grep -q 'gzip_response_unavailable' "$SMOKE_TMP/svc.log"; then
  echo "  FAIL gzip fell back to identity in the native image:"; grep -m 3 gzip_response_unavailable "$SMOKE_TMP/svc.log"; fail=1
fi

# RDR-167 (nexus-dngtz.1.9): the correlation id and the request_failed line in the NATIVE
# image. The engine is built with --initialize-at-build-time=org.slf4j,ch.qos.logback and
# Logback's reflection entries are listed by hand, so "%X needs no reflection entry" is a
# source read and a JVM run until this runs on the binary. /version is NOT used: it is
# registered without AuthFilter, so a bad bearer gets 200 and no echo. /v1/_whoami is behind
# AuthFilter. The log lines are read after a short bounded poll (the appender writes per line,
# but the reader is another process).
echo "correlation id / MDC (RDR-167):"
_log_line() { # pattern... : first svc.log line matching every pattern, polled for up to 2 s
  local i l pat
  for i in 1 2 3 4 5 6 7 8 9 10; do
    l=$(cat "$SMOKE_TMP/svc.log")
    for pat in "$@"; do l=$(printf '%s\n' "$l" | grep -E -- "$pat"); done
    [ -n "$l" ] && { printf '%s\n' "${l%%$'\n'*}"; return 0; }
    sleep 0.2
  done
  return 1
}
code=$(curl -s -D "$SMOKE_TMP/cid1.hdr" -o "$SMOKE_TMP/cid1.out" -w '%{http_code}' \
  -H 'Authorization: Bearer not-the-token' -H 'X-Correlation-ID: native-smoke-cid-1' "$U/v1/_whoami")
# The headers are read into a variable first (no pipe into an early-exit consumer under pipefail),
# lower-cased because header names are case-insensitive, then matched as one whole line.
cid1_hdr=$(tr -d '\r' < "$SMOKE_TMP/cid1.hdr" | tr '[:upper:]' '[:lower:]')
cid1_re=$'(^|\n)x-correlation-id: *native-smoke-cid-1(\n|$)'
if [ "$code" = "401" ] && [[ $cid1_hdr =~ $cid1_re ]]; then
  echo "  ok   bad bearer on /v1/_whoami -> 401 and X-Correlation-ID echoed"
else
  echo "  FAIL bad bearer on /v1/_whoami -> $code (want 401) with X-Correlation-ID native-smoke-cid-1 echoed:"; cat "$SMOKE_TMP/cid1.hdr"; fail=1
fi
if line=$(_log_line 'cid=native-smoke-cid-1' 'event=request_failed' 'status=401'); then
  echo "  ok   svc.log: $line"
else
  echo "  FAIL svc.log has no line with cid=native-smoke-cid-1, event=request_failed and status=401:"
  grep -m 3 'native-smoke-cid-1' "$SMOKE_TMP/svc.log" || tail -20 "$SMOKE_TMP/svc.log"; fail=1
fi
# A malformed document tumbler on the catalog register route is answered 400 by CatalogHandler
# after the token resolved, so the request_failed line carries a real tenant, not "-".
assert "catalog/register bad tumbler (cid-2)" 400 "${A[@]}" "${J[@]}" -H 'X-Correlation-ID: native-smoke-cid-2' \
  -X POST -d '{"tumbler":"not-a-tumbler"}' "$U/v1/catalog/register"
if line=$(_log_line 'cid=native-smoke-cid-2' 'event=request_failed' 'status=400' 'tenant=[A-Za-z0-9]'); then
  echo "  ok   svc.log: $line"
else
  echo "  FAIL svc.log has no event=request_failed line with cid=native-smoke-cid-2, status=400 and a resolved tenant=:"
  grep -m 3 'native-smoke-cid-2' "$SMOKE_TMP/svc.log" || tail -20 "$SMOKE_TMP/svc.log"; fail=1
fi

# nexus-dngtz.1.11: the log sink in the NATIVE image. The sink escapes control characters through three converters logback
# makes by name from logback.xml (%msgSafe, %exSafe, %threadSafe); the native build lists them by hand in reflect-config.json
# and initializes them at build time, so a missing entry shows up here as a %PARSER_ERROR in every line. Two probes:
#  1. a %0A in the request path: AuthFilter's request_failed line escapes the path at the call site (LogText.escapeControl),
#     so this proves that call-site escape survives natively. It does NOT prove the sink: with the sink removed it still passes.
#  2. a "\n" in a collection name sent to /v1/vectors/search: the engine's unregistered-collection warning prints that name
#     RAW (no call-site escape, PgVectorRepository search_skipped and HttpUtil's unregistered-collection line), so only the
#     sink turns the newline into \x0a. This is the probe that fails when %msgSafe is %msg. It is a 422 on a collection that
#     does not exist: no row is read or written.
echo "log sink escapes (nexus-dngtz.1.11):"
code=$(curl -s -o "$SMOKE_TMP/sink1.out" -w '%{http_code}' -H 'Authorization: Bearer not-the-token' \
  "$U/v1/_whoami%0Aforged-sink-probe=1")
sink_re='event=request_failed .*path=/v1/_whoami\\x0aforged-sink-probe=1 '
if sink_line=$(_log_line 'forged-sink-probe' 'event=request_failed'); then
  # the line is read into a variable and matched in bash (no pipe into an early-exit consumer under pipefail)
  forged_n=$(grep -c -E -- '^forged-sink-probe=1' "$SMOKE_TMP/svc.log" || true)
  probe_n=$(grep -c -E -- 'event=request_failed.*forged-sink-probe' "$SMOKE_TMP/svc.log" || true)
  if [ "$code" = "401" ] && [[ $sink_line =~ $sink_re ]] && [ "$forged_n" = "0" ] && [ "$probe_n" = "1" ]; then
    echo "  ok   a %0A in the request path is one escaped svc.log line (the call-site escape): $sink_line"
  else
    echo "  FAIL %0A in the request path: status $code (want 401), $probe_n request_failed line(s) (want 1) matching" \
      "path=/v1/_whoami\\x0aforged-sink-probe=1, $forged_n line(s) starting with forged-sink-probe=1 (want 0):"
    grep -m 4 'forged-sink-probe' "$SMOKE_TMP/svc.log" || true; fail=1
  fi
else
  echo "  FAIL svc.log has no event=request_failed line for the %0A path probe (status $code):"
  tail -20 "$SMOKE_TMP/svc.log"; fail=1
fi
# Probe 2: a value no call site escapes. The newline is a JSON "\n" in the collection name, so the handler holds a real
# newline and the logger prints it raw; the escaped \x0a form on the log line is the sink's work. The "forged-sink-raw-probe"
# token is hyphenated on purpose (not an event name: a log-event rot lint would flag a snake_case one).
raw_code=$(curl -s -o "$SMOKE_TMP/sink2.out" -w '%{http_code}' "${A[@]}" "${J[@]}" -X POST \
  -d '{"collections":["x\nforged-sink-raw-probe=1"],"query":"q","limit":1}' "$U/v1/vectors/search")
if raw_line=$(_log_line 'WARN' 'collection=x\\x0aforged-sink-raw-probe=1$'); then
  raw_forged=$(grep -c -E -- '^forged-sink-raw-probe=1' "$SMOKE_TMP/svc.log" || true)
  raw_n=$(grep -c -F -- 'collection=x\x0aforged-sink-raw-probe=1' "$SMOKE_TMP/svc.log" || true)
  if [ "$raw_code" = "422" ] && [ "$raw_forged" = "0" ] && [ "$raw_n" = "1" ]; then
    echo "  ok   a newline in a collection name no call site escapes is one escaped svc.log line (the sink): $raw_line"
  else
    echo "  FAIL newline in an unregistered collection name: status $raw_code (want 422), $raw_n line(s) with" \
      "collection=x\\x0aforged-sink-raw-probe=1 (want 1), $raw_forged line(s) starting with forged-sink-raw-probe=1 (want 0):"
    grep -m 4 'forged-sink-raw-probe' "$SMOKE_TMP/svc.log" || true; fail=1
  fi
else
  echo "  FAIL svc.log has no WARN line ending collection=x\\x0aforged-sink-raw-probe=1 (status $raw_code); the sink did not escape the newline:"
  grep -m 4 'forged-sink-raw-probe' "$SMOKE_TMP/svc.log" || tail -20 "$SMOKE_TMP/svc.log"; fail=1
fi
# The installers that make the escape reach Liquibase and the JDK log (java.util.logging) say so when they cannot, and the
# pattern says so ("%PARSER_ERROR") when a converter was not found: none of them may be in this run's log.
sink_bad=$(grep -c -E -- 'event=jul_line_safe_inactive|event=jul_line_safe_failed|%PARSER_ERROR|PARSER_ERROR\[' "$SMOKE_TMP/svc.log" || true)
if [ "$sink_bad" = "0" ]; then
  echo "  ok   svc.log has no jul_line_safe_inactive, jul_line_safe_failed or %PARSER_ERROR line"
else
  echo "  FAIL svc.log has $sink_bad sink failure line(s):"
  grep -m 4 -E -- 'event=jul_line_safe_inactive|event=jul_line_safe_failed|%PARSER_ERROR|PARSER_ERROR\[' "$SMOKE_TMP/svc.log" || true; fail=1
fi

# ── T1 scratch (separate jOOQ schema, nexus-opr9m) ───────────────────────────
# T1 scratch lives in its OWN generated jOOQ schema (t1, e.g.
# dev.nexus.service.jooq.t1.T1) — a completely separate schema model from every
# assertion above (all of which are in the `nexus` schema). JooqRecordReflectionFeature
# enumerated only Nexus.NEXUS.getTables() and never T1.T1.getTables(), so
# ScratchRecord's constructor was unreachable via reflection in every native image
# built since the t1 schema was introduced (nexus-gmiaf.13) — every deployed
# get/search/list against T1 500'd with MissingReflectionRegistrationError, and
# this gate (which ran on every native build the whole time) never caught it because
# nothing above touches /v1/t1/* or /v1/sessions/*. Mint a session first (the real
# production path — mirrors mcp/core.py's lifespan) then exercise the full T1
# put/get/search/list surface so a future new generated schema being added without
# updating JooqRecordReflectionFeature fails HERE, not silently in production.
echo "T1 scratch runtime path (separate jOOQ schema):"
SESSION_RESP=$(curl -fsS "${A[@]}" "${J[@]}" -X POST -d '{"session_id":"native-smoke-t1"}' "$U/v1/sessions/start")
SESSION_TOKEN=$(python3 -c "import json,sys; print(json.loads(sys.argv[1])['session_token'])" "$SESSION_RESP" 2>/dev/null)
if [ -z "$SESSION_TOKEN" ]; then
  echo "  FAIL t1/session-mint -> could not mint session: $SESSION_RESP"; fail=1
else
  echo "  ok   t1/session-mint -> 200"
  T1=(-H "Authorization: Bearer smoketoken" -H "X-Nexus-T1-Session: ${SESSION_TOKEN}")
  PUT_RESP=$(curl -fsS "${T1[@]}" "${J[@]}" -X POST -d '{"id":"native-smoke-t1-id","session_id":"native-smoke-t1","content":"t1 native smoke","tags":"","flagged":false}' "$U/v1/t1/put")
  echo "$PUT_RESP" | grep -q '"id"' && echo "  ok   t1/put (INSERT) -> 200" || { echo "  FAIL t1/put -> $PUT_RESP"; fail=1; }
  assert "t1/get (SELECT, separate schema)"  200 "${T1[@]}" "${J[@]}" -X POST -d '{"id":"native-smoke-t1-id","session_id":"native-smoke-t1"}' "$U/v1/t1/get"
  assert "t1/search (FTS, separate schema)"  200 "${T1[@]}" "${J[@]}" -X POST -d '{"query":"native smoke","session_id":"native-smoke-t1","limit":5}' "$U/v1/t1/search"
  assert "t1/list (separate schema)"         200 "${T1[@]}" "${J[@]}" -X POST -d '{"session_id":"native-smoke-t1"}' "$U/v1/t1/list"
fi

# ── T1 via the REAL Python client (nexus-97oz3) ──────────────────────────────
# Everything above proves the native binary's /v1/t1/* endpoints work when
# driven by raw curl. It does NOT prove nexus.db.t1.get_t1_database()'s
# three-tier session-routing, HttpTokenStore.start_session() minting, or
# HttpScratchStore's request/response handling actually work against this
# SAME compiled artifact — nexus-opr9m (the reflection bug this file's T1
# section above was written to catch) came back clean on the JVM AND would
# have come back clean here too if this section had bypassed the real client
# code the way the curl section above does. Routing-correctness (tested
# elsewhere, against a JVM backend) and backend-correctness (tested above,
# via curl) have never been proven TOGETHER against the actual production
# artifact reached through the actual production client code. This closes
# that seam FOR T1 SPECIFICALLY: mint + put + get + search + list through
# the real Python nexus.db.t1.get_t1_database() factory (the identical code
# path a live bare-CLI `nx scratch` invocation takes) against the native
# binary this script just booted.
#
# The identical gap for the other jOOQ-backed endpoint families this script
# already curls above (memory/plans/taxonomy/chash) is now ALSO closed --
# see the "memory/plans/taxonomy/chash via the real Python client" section
# below (nexus-rxqqd), same fix shape, same CI wiring.
#
# ALSO requires `uv` on PATH with the nexus package importable (`uv sync`
# from the repo root) to actually run — see the CI workflow step this
# depends on (engine-service-release.yml, gated on matrix.target.smoke).
# WARN+skip loudly if unavailable rather than silently pass — a run without
# this dependency present does NOT cover routing+backend together, only
# backend-via-curl above, regardless of how green the rest of the output is.
# NOTE (unlike the bge-embed section below, whose model IS provisioned in CI
# via .github/actions/prime-bge-onnx and only rarely skips): until
# nexus-l8ybx's companion CI workflow change lands, this WARN is the
# deterministic 100%-of-runs outcome in CI, not a rare fallback — do not
# read a green run as proof this section executed.
echo "T1 via the real Python client (routing + backend together):"
REPO_ROOT="$(cd .. && pwd)"
if command -v uv >/dev/null 2>&1 && [ -f "$REPO_ROOT/pyproject.toml" ]; then
  T1_PY_TMPDIR=$(mktemp -d)
  # NX_SERVICE_URL='' (nexus-rxqqd review): NEXUS_CONFIG_DIR isolation alone is
  # NOT sufficient. resolve_service_endpoint() -> get_credential("service_url")
  # checks the NX_SERVICE_URL env var BEFORE falling back to config.yml -- so an
  # AMBIENT NX_SERVICE_URL already exported in the invoking shell (a real,
  # documented practice on this project) would pass through unisolated and
  # target that URL instead of this script's local native binary, bearing the
  # smoketoken bearer. Explicitly clearing it here closes that leg too.
  #
  # NX_SESSION_ID='' CLAUDE_CODE_SESSION_ID='' (nexus-xihsm, found while
  # building the checkout-shape pre-tag check): get_t1_database() ->
  # resolve_active_session_id() consults these two env vars (in that order,
  # nexus-36q84) BEFORE any file-based fallback. This script's OWN throwaway
  # T1 session ("native-smoke-t1", minted a few lines up) has nothing to do
  # with whatever session identity happens to be exported in the invoking
  # shell -- but when this script is run from an interactive Claude Code
  # session (routine on this project: a human or agent driving the pre-tag
  # battery by hand, not only GitHub Actions), CLAUDE_CODE_SESSION_ID is set
  # in every subprocess Claude Code spawns and passes through here
  # unisolated. The probe then resolves THAT session's lease -- which points
  # at nothing this freshly-booted engine ever published -- and fails with
  # T1ServerNotFoundError, misreading as a real regression. GitHub Actions
  # runners never set either var, so this is invisible there; it bit the
  # very first live run of this check, off this session's own worktree.
  PY_OUT=$(cd "$REPO_ROOT" && NEXUS_CONFIG_DIR="$T1_PY_TMPDIR" NX_SERVICE_URL='' \
    NX_SESSION_ID='' CLAUDE_CODE_SESSION_ID='' \
    NX_SERVICE_HOST=127.0.0.1 NX_SERVICE_PORT="$SVCPORT" NX_SERVICE_TOKEN=smoketoken \
    NX_STORAGE_BACKEND=service NATIVE_SMOKE_CLEANUP_ROWS="$NATIVE_SMOKE_CLEANUP_ROWS" \
    _bounded 60 uv run python "$REPO_ROOT/service/smoke-probes/t1_real_client.py" 2>&1)
  rm -rf "$T1_PY_TMPDIR"
  if echo "$PY_OUT" | grep -q "^OK$"; then
    echo "  ok   t1 real-client put/get/search/list (routing + backend together)"
  else
    echo "  FAIL t1 real-client check:"; echo "$PY_OUT" | sed 's/^/    /'; fail=1
  fi
else
  echo "  WARN skipping (uv or pyproject.toml not found at $REPO_ROOT) -- this run does NOT cover routing+backend together, only backend-via-curl above"
fi

# ── memory/plans/taxonomy/chash via the REAL Python client (nexus-rxqqd) ────
# nexus-97oz3 closed the routing-correctness x backend-correctness seam for T1
# specifically (block above). The identical gap remained open for every OTHER
# jOOQ-backed endpoint family this script already curls near the top of this
# file (memory/put,get,search,list; plans/search; taxonomy/topics;
# chash/distinct_collections) -- each has its own real Python HTTP client
# (src/nexus/db/t2/http_memory_store.py and siblings, structurally identical
# to http_scratch_store.py) that was equally untested against the compiled
# native artifact. A future native-image-only reflection gap in any of these
# OTHER jOOQ schemas would ship exactly the way T1's (nexus-opr9m) did,
# silently, through this same gate. Unlike get_t1_database(), these four
# classes take no session-lease routing -- HttpMemoryStore() etc. construct
# ready to use with zero args, reading the same NX_SERVICE_HOST/PORT/TOKEN
# env below. Reuses the SAME already-running native-smoke instance and the
# SAME uv/Python CI wiring nexus-l8ybx already added for the T1 block above
# -- no new CI plumbing needed. taxonomy's smoke-tested endpoints (topics)
# are pure reads that 200 even against empty state, so it seeds one row
# first (import_topic) to make the "found" assertion meaningful, mirroring
# T1's own put-then-find shape. chash is the exception since RDR-187: writes
# are accept-and-no-op and reads serve from the chunks tables, so
# read-your-write is impossible BY DESIGN -- its assertions below pin that
# contract (write acked, then NOT visible) instead of put-then-find.
#
# Deliberately a SEPARATE `uv run python <probe file>` subprocess from the T1 block
# above, not more assertions appended into that SAME block (nexus-rxqqd
# review, substantive-critic): the T1 block sets NX_STORAGE_BACKEND=service
# because get_t1_database() branches on it; these four clients take no
# such env var and construct directly (HttpMemoryStore() etc., zero args),
# so merging the blocks would either leave NX_STORAGE_BACKEND=service set
# for no reason here or, worse, invite a future edit to rely on it. If a
# future endpoint family's client DOES need get_t1_database()-style env
# branching, put it in the T1-shaped block, not this one.
echo "memory/plans/taxonomy/chash via the real Python client:"
if command -v uv >/dev/null 2>&1 && [ -f "$REPO_ROOT/pyproject.toml" ]; then
  T2_PY_TMPDIR=$(mktemp -d)
  # NEXUS_CONFIG_DIR isolation alone is NOT sufficient -- see the identical
  # NX_SERVICE_URL='' comment on the T1 block above; the same ambient-env-var
  # leak applies here and is closed the same way.
  PY_OUT=$(cd "$REPO_ROOT" && NEXUS_CONFIG_DIR="$T2_PY_TMPDIR" NX_SERVICE_URL='' \
    NX_SERVICE_HOST=127.0.0.1 NX_SERVICE_PORT="$SVCPORT" NX_SERVICE_TOKEN=smoketoken \
    NATIVE_SMOKE_CLEANUP_ROWS="$NATIVE_SMOKE_CLEANUP_ROWS" \
    _bounded 60 uv run python "$REPO_ROOT/service/smoke-probes/t2_real_client.py" 2>&1)
  rm -rf "$T2_PY_TMPDIR"
  if echo "$PY_OUT" | grep -q "^OK$"; then
    echo "  ok   memory/plans/taxonomy/chash real-client put/get/search/list (routing + backend together)"
  else
    echo "  FAIL memory/plans/taxonomy/chash real-client check:"; echo "$PY_OUT" | sed 's/^/    /'; fail=1
  fi
else
  echo "  WARN skipping (uv or pyproject.toml not found at $REPO_ROOT) -- this run does NOT cover routing+backend together for memory/plans/taxonomy/chash, only backend-via-curl above"
fi

# ── tuples (/v1/tuples) via the REAL Python client (nexus-6flt7) ────────────
# RDR-205/RDR-206's Linda tuple space had NO probe here of either kind (curl or
# real-client): every tuple route -- out, rd, rdp, in, inp, ack, ack-with-reply,
# nack, renew -- ran on the JVM jar only (the Java suite,
# tests/test_rdr206_mvv_*.py), so this script's native binary never exercised
# TupleHandler/TupleRepository at all, RDR-206's renew and ack-with-reply
# included. Same fix shape and same reasoning as the T1 (nexus-97oz3) and
# memory/plans/taxonomy/chash (nexus-rxqqd) blocks above: the real Python
# client (nexus.db.t2.http_tuple_store.HttpTupleStore), not curl, because its
# typed-error classification (ClaimNotFound vs SchemaViolation, which share
# HTTP status codes) and its parsed response shapes (renew's ISO-8601
# lease_until, ack's 64-hex-or-null reply_id) are exactly what a status-code-
# only curl assert() cannot tell apart. Covers out, inp (claim), renew
# (asserts lease_until moves forward), ack with a reply object (asserts a
# 64-hex reply_id), rdp of the reply address (asserts exactly that one row),
# and a typed refusal (a stale ack on the now-consumed claim -> ClaimNotFound).
# See service/smoke-probes/tuples_real_client.py's own header for the full
# non-vacuity argument: against an engine predating /renew, the probe's
# uncaught httpx.HTTPStatusError on the unmapped 404 fails this block exactly
# the way a real regression would.
echo "tuples (/v1/tuples) via the real Python client:"
if command -v uv >/dev/null 2>&1 && [ -f "$REPO_ROOT/pyproject.toml" ]; then
  TUPLES_PY_TMPDIR=$(mktemp -d)
  # NEXUS_CONFIG_DIR isolation alone is NOT sufficient -- see the identical
  # NX_SERVICE_URL='' comment on the T1 block above; the same ambient-env-var
  # leak applies here and is closed the same way.
  PY_OUT=$(cd "$REPO_ROOT" && NEXUS_CONFIG_DIR="$TUPLES_PY_TMPDIR" NX_SERVICE_URL='' \
    NX_SERVICE_HOST=127.0.0.1 NX_SERVICE_PORT="$SVCPORT" NX_SERVICE_TOKEN=smoketoken \
    _bounded 60 uv run python "$REPO_ROOT/service/smoke-probes/tuples_real_client.py" 2>&1)
  rm -rf "$TUPLES_PY_TMPDIR"
  if grep -q "^OK$" <<<"$PY_OUT"; then
    echo "  ok   tuples real-client out/inp/renew/ack-with-reply/rdp/typed-refusal (routing + backend together)"
  else
    echo "  FAIL tuples real-client check:"; echo "$PY_OUT" | sed 's/^/    /'; fail=1
  fi
else
  echo "  WARN skipping (uv or pyproject.toml not found at $REPO_ROOT) -- this run does NOT cover routing+backend together for tuples, and no curl fallback exists for this surface"
fi

# ── Local bge-768 EMBED (nexus-pqatt) ────────────────────────────────────────
# The embed path drives the DJL HuggingFace tokenizers JNI (libtokenizers.so) and
# the onnxruntime session run — both of which need jniAccessible registrations the
# native image previously omitted, so the FIRST embed SIGABRTed at lib.rs:475
# (Result::unwrap on a JavaException) while every other endpoint above worked. The
# old gate never embedded, so the crash shipped. We assert the encode+infer path
# returns a real 768-dim vector. Requires the ~416MB bge ONNX model (provisioned by
# `nx init --service`). If it is absent we WARN+skip loudly rather than silently
# pass — a model-less CI run must not read as "embed covered".
# RDR-204 Phase 2 fix round (nexus-ft04v.16 fix round): posts "model" directly
# rather than a "collection" -- /v1/vectors/embed no longer serves an unregistered
# collection name (422), and this probe registers nothing.
BGE_MODEL="${NX_BGE_MODEL_PATH:-$HOME/.cache/nexus/onnx_models/bge-base-en-v1.5/onnx/model.onnx}"
if [ -f "$BGE_MODEL" ]; then
  echo "local bge-768 embed path:"
  ecode=$(curl -s -o "$SMOKE_TMP/ns-embed.out" -w "%{http_code}" "${A[@]}" "${J[@]}" -X POST \
    -d '{"model":"bge-base-en-v15-768","texts":["native embed smoke"]}' "$U/v1/vectors/embed")
  if [ "$ecode" = "200" ] && grep -q '"embeddings"' "$SMOKE_TMP/ns-embed.out" \
     && [ "$(python3 -c "import json,os;print(len(json.load(open(os.environ['SMOKE_TMP'] + '/ns-embed.out'))['embeddings'][0]))" 2>/dev/null)" = "768" ]; then
    echo "  ok   embed (DJL tokenizer JNI + onnx run) -> 200, 768-dim"
  else
    echo "  FAIL embed -> $ecode (want 200 + 768-dim): $(head -c200 "$SMOKE_TMP/ns-embed.out")"; fail=1
  fi
else
  echo "  WARN embed path NOT covered — bge model absent at $BGE_MODEL"
  echo "       (set NX_BGE_MODEL_PATH or provision via 'nx init --service' to gate the JNI embed path)"
fi

# ── Fused rerank stage (RDR-188 P1) ──────────────────────────────────────────
# Reranks (query, chunk) pairs through the local ms-marco cross-encoder — DJL
# PAIR tokenization + a second OrtSession, the same native JNI risk class as the
# bge embed above. Write two chunks with their owner (write_many), search with rerank=true, and assert the
# structured envelope. With the ~91MB model present (CI: prime-crossencoder-onnx)
# the STRONG path must return real scores; absent, the LOUD-degrade contract is
# asserted instead — either way the envelope is exercised, never silently skipped.
if [ -f "$BGE_MODEL" ]; then
  echo "fused rerank stage (RDR-188):"
  RCOL="knowledge__nativesmoke__bge-base-en-v15-768__v1"
  # RDR-204 Phase 1 (nexus-ft04v.7): a write against an unregistered collection
  # is a 422, the engine no longer auto-registers on a chunk write. Register
  # the fixture collection the way the client does (POST /collections/upsert;
  # the model must match the tenant's bge profile). Found by --shakeout Phase
  # F on the v0.1.109 candidate, before the tag; this script also runs in
  # engine-service-release.yml, where the same 422 would have burned the tag.
  rreg=$(curl -s -o "$SMOKE_TMP/ns-rerank-reg.out" -w "%{http_code}" "${A[@]}" "${J[@]}" -X POST \
    -d "{\"name\":\"$RCOL\",\"content_type\":\"knowledge\",\"owner_id\":\"nativesmoke\",\"embedding_model\":\"bge-base-en-v15-768\",\"model_version\":\"v1\"}" \
    "$U/v1/catalog/collections/upsert")
  if [ "$rreg" != "200" ]; then
    echo "  FAIL rerank fixture collection register -> $rreg: $(head -c200 "$SMOKE_TMP/ns-rerank-reg.out")"; fail=1
  fi
  CHASH1="$(printf 'e%.0s' {1..64})"
  CHASH2="$(printf 'f%.0s' {1..64})"
  RTEXT1="Mix flour and water, ferment the dough, bake the bread in a hot oven."
  RTEXT2="Quantum chromodynamics describes the strong interaction between quarks."
  # RDR-223 P3: the engine refuses an ownerless chunk write (upsert-chunks), and
  # RDR-192 Step 5 makes every T3 content read go through live(c) --
  # nexus.chunk_live_owners(tenant, collection, chash) must find a
  # catalog_document_chunks manifest row owned by a non-tombstoned document, or
  # the chunk is invisible to search no matter how well it scores. So the
  # fixture is written the way the real client writes it: register the owning
  # document, then ONE write_many carrying the manifest rows AND the chunks
  # (chash = the row's chash, verbatim; the engine embeds them under the same
  # existence partition the standalone routes used). The chunk texts and the
  # ranking conditions are unchanged: the same two chunks in the same
  # collection, so the rerank stage sees the same candidate pair.
  rdoc=$(curl -s -o "$SMOKE_TMP/ns-rerank-doc.out" -w "%{http_code}" "${A[@]}" "${J[@]}" -X POST \
    -d "{\"owner_prefix\":\"nativesmoke.rerank\",\"title\":\"native-smoke rerank fixture\",\"content_type\":\"knowledge\",\"physical_collection\":\"$RCOL\"}" \
    "$U/v1/catalog/doc/register")
  rman="skipped"
  if [ "$rdoc" = "200" ]; then
    RDOC_ID=$(python3 -c "import json,os; print(json.load(open(os.environ['SMOKE_TMP'] + '/ns-rerank-doc.out'))['tumbler'])" 2>/dev/null)
    RMANY_BODY=$(RCOL="$RCOL" RDOC_ID="$RDOC_ID" CHASH1="$CHASH1" CHASH2="$CHASH2" RTEXT1="$RTEXT1" RTEXT2="$RTEXT2" python3 -c "
import json, os
e = os.environ
print(json.dumps({
    'collection': e['RCOL'],
    'docs': [{'doc_id': e['RDOC_ID'], 'rows': [
        {'position': 0, 'chash': e['CHASH1']},
        {'position': 1, 'chash': e['CHASH2']}]}],
    'chunks': [
        {'chash': e['CHASH1'], 'text': e['RTEXT1'], 'metadata': {}},
        {'chash': e['CHASH2'], 'text': e['RTEXT2'], 'metadata': {}}],
}))")
    rman=$(curl -s -o "$SMOKE_TMP/ns-rerank-man.out" -w "%{http_code}" "${A[@]}" "${J[@]}" -X POST \
      -d "$RMANY_BODY" "$U/v1/catalog/manifest/write_many")
  fi
  if [ "$rdoc" = "200" ] && [ "$rman" = "200" ] \
     && python3 -c "import json,os,sys; sys.exit(0 if json.load(open(os.environ['SMOKE_TMP'] + '/ns-rerank-man.out')).get('chunks_written')==2 else 1)" 2>/dev/null; then
    # Raw-route coverage on the native binary: re-post the SAME, now owned,
    # chashes through /v1/vectors/upsert-chunks (the only native-image probe of
    # the chunk-write route). Owned writes are
    # valid before and after the RDR-223 P3.2 refusal of ownerless writes. Same
    # texts as the write_many above, so the ranking conditions below do not move.
    RCOL="$RCOL" CHASH1="$CHASH1" CHASH2="$CHASH2" RTEXT1="$RTEXT1" RTEXT2="$RTEXT2" python3 -c "
import json, os
e = os.environ
json.dump({'collection': e['RCOL'], 'ids': [e['CHASH1'], e['CHASH2']],
           'documents': [e['RTEXT1'], e['RTEXT2']], 'metadatas': [{}, {}]}, open(e['SMOKE_TMP'] + '/ns-rerank-up.in', 'w'))"
    rup=$(curl -s -o "$SMOKE_TMP/ns-rerank-up.out" -w "%{http_code}" "${A[@]}" "${J[@]}" -X POST \
      --data-binary "@$SMOKE_TMP/ns-rerank-up.in" "$U/v1/vectors/upsert-chunks")
    if [ "$rup" = "200" ] && python3 -c "import json,os,sys; sys.exit(0 if json.load(open(os.environ['SMOKE_TMP'] + '/ns-rerank-up.out')).get('upserted')==2 else 1)" 2>/dev/null; then
      echo "  ok   upsert-chunks (owned chashes) -> 200, upserted=2"
    else
      echo "  FAIL upsert-chunks (owned chashes) -> $rup: $(head -c200 "$SMOKE_TMP/ns-rerank-up.out")"; fail=1
    fi
    # RDR-223 P3.2 (nexus-z0o2p.24): the NEGATIVE leg. A chash with no manifest row is refused 422
    # by the chunk-write route, with the typed reason a client keys on and the combined routes
    # named; the retired reference-only route answers 410. Also the only native-image probe of the
    # refusal path (a new exception type, a record and a new JSON arm).
    ORPHAN="$(printf 'd%.0s' {1..64})"
    ORPHAN="$ORPHAN" RCOL="$RCOL" python3 -c "
import json, os
e = os.environ
json.dump({'collection': e['RCOL'], 'ids': [e['ORPHAN']], 'documents': ['an ownerless chunk'],
           'metadatas': [{}]}, open(e['SMOKE_TMP'] + '/ns-orphan-up.in', 'w'))"
    # The would-refuse counter on /v1/status, read around the ownerless write: the log-only
    # branch below must see it move, not only the 200 (a log-only engine that stopped counting
    # would still answer 200). -1 when the status read fails or the field is absent.
    ownerless_would_refuse_total() {
      curl -s -o "$SMOKE_TMP/ns-status.out" "${A[@]}" "$U/v1/status" 2>/dev/null || true
      python3 -c "
import json, os
try:
    print(int(json.load(open(os.environ['SMOKE_TMP'] + '/ns-status.out'))['ownerless_writes_would_refuse_total']))
except Exception:
    print(-1)"
    }
    wr_before=$(ownerless_would_refuse_total)
    oup=$(curl -s -o "$SMOKE_TMP/ns-orphan-up.out" -w "%{http_code}" "${A[@]}" "${J[@]}" -X POST \
      --data-binary "@$SMOKE_TMP/ns-orphan-up.in" "$U/v1/vectors/upsert-chunks")
    for leg in up; do
      ocode="$oup"
      if [ "${NX_OWNERLESS_WRITE_MODE:-enforce}" = "log-only" ]; then
        # Writer-census posture: the engine inherits the mode and accepts the write.
        if [ "$ocode" = "200" ]; then echo "  ok   $leg ownerless chash -> 200 (log-only)"; else
          echo "  FAIL $leg ownerless chash (want 200 in log-only) -> $ocode"; fail=1; fi
        wr_after=$(ownerless_would_refuse_total)
        if [ "$wr_before" -ge 0 ] && [ "$wr_after" -eq $((wr_before + 1)) ]; then
          echo "  ok   would-refuse counter moved by 1 ($wr_before -> $wr_after)"
        else
          echo "  FAIL would-refuse counter (want +1 over one log-only ownerless write) -> $wr_before -> $wr_after"; fail=1
        fi
      elif [ "$ocode" = "422" ] && OLEG="$leg" python3 -c "
import json, os, sys
b = json.load(open(os.environ['SMOKE_TMP'] + '/ns-orphan-' + os.environ['OLEG'] + '.out'))
sys.exit(0 if b.get('reason') == 'ownerless_chunk_write' and '/v1/catalog/manifest/write_many' in b['error'] and '/v1/catalog/manifest/append' in b['error'] else 1)" 2>/dev/null; then
        echo "  ok   $leg ownerless chash -> 422 ownerless_chunk_write naming write_many/append"
      else
        echo "  FAIL $leg ownerless chash (want 422 ownerless_chunk_write) -> $ocode: $(head -c200 "$SMOKE_TMP/ns-orphan-$leg.out")"; fail=1
      fi
    done
    rro=$(curl -s -o "$SMOKE_TMP/ns-orphan-ro.out" -w "%{http_code}" "${A[@]}" "${J[@]}" -X POST \
      -d "{\"collection\":\"$RCOL\",\"chash\":\"$ORPHAN\",\"embedding\":[0.1]}" "$U/v1/vectors/upsert-reference-only")
    if [ "$rro" = "410" ]; then
      echo "  ok   upsert-reference-only (retired) -> 410"
    else
      echo "  FAIL upsert-reference-only (want 410) -> $rro: $(head -c200 "$SMOKE_TMP/ns-orphan-ro.out")"; fail=1
    fi
    # nexus-nt76j: the single-chunk store-put route is retired; it answers 410 Gone like upsert-reference-only.
    rsp=$(curl -s -o "$SMOKE_TMP/ns-orphan-sp.out" -w "%{http_code}" "${A[@]}" "${J[@]}" -X POST \
      -d "{\"collection\":\"$RCOL\",\"doc_id\":\"$ORPHAN\",\"content\":\"x\"}" "$U/v1/vectors/store-put")
    if [ "$rsp" = "410" ]; then
      echo "  ok   store-put (retired) -> 410"
    else
      echo "  FAIL store-put (want 410) -> $rsp: $(head -c200 "$SMOKE_TMP/ns-orphan-sp.out")"; fail=1
    fi
    rcode=$(curl -s -o "$SMOKE_TMP/ns-rerank.out" -w "%{http_code}" "${A[@]}" "${J[@]}" -X POST \
      -d "{\"query\":\"how do I bake bread\",\"collections\":[\"$RCOL\"],\"n_results\":2,\"rerank\":true}" \
      "$U/v1/vectors/search")
    CE_MODEL="${NX_CROSSENCODER_MODEL_PATH:-$HOME/.cache/nexus/onnx_models/ms-marco-minilm-l6-v2/onnx/model.onnx}"
    if [ -f "$CE_MODEL" ]; then
      if [ "$rcode" = "200" ] && python3 - <<'PYEOF' 2>/dev/null
import json, os
r = json.load(open(os.environ["SMOKE_TMP"] + "/ns-rerank.out"))
assert r["rerank_degraded"] is False, r.get("rerank_error")
assert r["rerank_model"] == "ms-marco-minilm-l6-v2"
rows = r["results"]
assert len(rows) == 2 and all("rerank_score" in x for x in rows)
assert "bread" in rows[0]["content"]
PYEOF
      then
        echo "  ok   rerank=true -> cross-encoder scores in native image (correct top doc)"
      else
        echo "  FAIL rerank strong path -> $rcode: $(head -c300 "$SMOKE_TMP/ns-rerank.out")"; fail=1
      fi
    else
      if [ "$rcode" = "200" ] && python3 - <<'PYEOF' 2>/dev/null
import json, os
r = json.load(open(os.environ["SMOKE_TMP"] + "/ns-rerank.out"))
assert r["rerank_degraded"] is True and "not found" in r["rerank_error"]
assert len(r["results"]) == 2
PYEOF
      then
        echo "  ok   rerank=true -> LOUD structured degrade (model absent at $CE_MODEL)"
        echo "       (prime the ms-marco ONNX to exercise the strong scoring path)"
      else
        echo "  FAIL rerank degrade path -> $rcode: $(head -c300 "$SMOKE_TMP/ns-rerank.out")"; fail=1
      fi
    fi
  else
    echo "  FAIL rerank fixture doc register / write_many (chunks + owner rows, want 200/200 + chunks_written=2) -> $rdoc/$rman: $(head -c200 "$SMOKE_TMP/ns-rerank-doc.out") $(head -c200 "$SMOKE_TMP/ns-rerank-man.out" 2>/dev/null)"; fail=1
  fi
else
  echo "  WARN rerank stage NOT covered — bge model absent (the chunk write needs the embedder)"
fi

if grep -qiE "MissingReflection|NoClassDefFound|UnsatisfiedLink|NullPointerException" "$SMOKE_TMP/svc.log"; then
  echo "FAIL: native runtime error in service log:"; grep -iE "MissingReflection|NoClassDefFound|UnsatisfiedLink|NullPointerException" "$SMOKE_TMP/svc.log" | head; fail=1
fi

# nexus-8ool4: the native binary must load ONNX Runtime from the shared directory. The engine
# logs where it extracted/reused; onnxruntime-java must have put NO library in the temp dir
# (only an empty onnxruntime-java<random> directory). A native image that initialised
# OnnxRuntime at build time would read the property too late and fail the second check.
ORT_LINES=$(grep -E 'ort_native_dir' "$SMOKE_TMP/svc.log" || true)
if [[ "$ORT_LINES" =~ event=ort_native_dir\ source=(extracted|reused)\ dir= ]]; then
  echo "  ok   ORT native libraries from the shared directory (source=${BASH_REMATCH[1]})"
else
  echo "  FAIL no event=ort_native_dir source=extracted|reused in the service log; saw: ${ORT_LINES:-nothing}"; fail=1
fi
# nexus-1g32a: the "no large file in the scratch tmpdir" check passes just as well when the native
# binary ignores -Djava.io.tmpdir and writes elsewhere, so it needs a positive control: once ONNX
# Runtime has initialised (the bge embed leg ran), onnxruntime-java has made its empty
# onnxruntime-java<random> directory, and it must be HERE. Absent after an embed that worked means the
# property was not honoured and the size check saw nothing to look at. Without the bge model ORT
# never initialises, so the control cannot run; that is said out loud, like the other model-gated legs.
# Function form: tests/test_native_smoke_scratch_dir_lint.py runs this exact text against fixtures.
check_ort_tmpdir() {
  local tmp="$1" have_model="$2" big dirs
  big=$(find "$tmp" -type f -size +1000k 2>/dev/null || true)
  if [ -z "$big" ]; then
    echo "  ok   no ORT library was unpacked into the temp directory"
  else
    echo "  FAIL ONNX Runtime still unpacked large file(s) into the temp directory: $big"; fail=1
  fi
  if [ "$have_model" = "1" ]; then
    dirs=$(find "$tmp" -mindepth 1 -maxdepth 1 -type d -name 'onnxruntime-java*' 2>/dev/null || true)
    if [ -n "$dirs" ]; then
      echo "  ok   the binary honoured the scratch java.io.tmpdir (onnxruntime-java directory present)"
    else
      echo "  FAIL no onnxruntime-java* directory in the scratch java.io.tmpdir $tmp although ORT initialised: the native binary ignored -Djava.io.tmpdir, so the size check above proved nothing"; fail=1
    fi
  else
    echo "  WARN tmpdir positive control NOT covered — ORT never initialised (bge model absent)"
  fi
}
HAVE_BGE=0
[ -f "$BGE_MODEL" ] && HAVE_BGE=1
check_ort_tmpdir "$SMOKE_TMP/jtmp" "$HAVE_BGE"

# ── SIGTERM during in-flight local inference (nexus-o5xyx.3) ─────────────────
# onnxruntime-java's shutdown hook frees ORT's env under a running session.run()
# and the process crashes in LoggingManager::Log. The engine now cancels in-flight
# runs through the run's terminate flag before exiting (GatedRun), and a cancelled
# run makes libonnxruntime4j_jni throw OrtException from native code, which needs
# its own jniAccessible entry: the JVM tests cannot see that class of failure.
# Eight concurrent large embeds, SIGTERM mid-flight: exit must be 143 (not a
# crash status), the gate must log the cancel, and every in-flight request must
# end 200 or 503, never 500. Requires the bge model, like the embed leg above.
if [ -f "$BGE_MODEL" ]; then
  echo "SIGTERM during in-flight inference:"
  BIG=$(python3 -c "import json;print(json.dumps({'model':'bge-base-en-v15-768','texts':[str(i)+' '+'the engine embeds this sentence under load. '*40 for i in range(64)]}))")
  rm -f "$SMOKE_TMP"/ns-term-*.code
  TPIDS=()
  for k in $(seq 1 8); do
    ( curl -s -o /dev/null -w "%{http_code}\n" --max-time 60 "${A[@]}" "${J[@]}" -X POST \
        -d "$BIG" "$U/v1/vectors/embed" > "$SMOKE_TMP/ns-term-$k.code" ) &
    TPIDS+=($!)
  done
  sleep 1.5
  kill -TERM "$SVCPID"
  # Bounded: the gate waits at most 3 s; a hang past 30 s is a failure, not a stall.
  ( sleep 30; kill -9 "$SVCPID" 2>/dev/null ) & TWATCH=$!
  wait "$SVCPID"; trc=$?
  kill "$TWATCH" 2>/dev/null; wait "$TWATCH" 2>/dev/null
  for p in "${TPIDS[@]}"; do wait "$p" 2>/dev/null; done
  codes=$(cat "$SMOKE_TMP"/ns-term-*.code 2>/dev/null | tr '\n' ' ')
  if [ "$trc" = "143" ]; then
    echo "  ok   exit 143 after SIGTERM under embed load"
  else
    echo "  FAIL exit $trc after SIGTERM under embed load (want 143; 134/139 = native crash)"; tail -20 "$SMOKE_TMP/svc.log"; fail=1
  fi
  if grep -q 'event=ort_run_cancelled' "$SMOKE_TMP/svc.log"; then
    echo "  ok   in-flight runs cancelled ($(grep -o 'event=ort_run_cancelled count=[0-9]*' "$SMOKE_TMP/svc.log" | tail -1))"
  else
    echo "  FAIL no event=ort_run_cancelled: the signal met no live run, or the gate did not cancel"; fail=1
  fi
  if grep -qw 500 <<<"$codes"; then
    echo "  FAIL an in-flight embed answered 500 (codes: $codes); a cancelled run must be a retryable 503"; fail=1
  elif grep -qw 503 <<<"$codes"; then
    echo "  ok   in-flight embeds answered 503, not 500 (codes: $codes)"
  else
    echo "  FAIL no in-flight embed answered 503 (codes: $codes); OrtException from native code may not have reached the gate"; fail=1
  fi
  # nexus-89lp5: the tokenizer is freed on the exit path too. An encode that runs after the gate
  # drained (tokenizing is not a session.run, so it was outside the gate) meets a freed native
  # handle: DJL's "Native resource has been released already" on a good run, a Rust panic and exit
  # 134 on a bad one. The exit status and the 503s above can both pass while this is in the log,
  # so the log is checked directly.
  # This is a TRIPWIRE, not a gate: on the unfixed binary one run of this leg shows the string only
  # about 40% of the time on amd64 (12 of 30) and 23% on arm64 (7 of 30), so a green run here does
  # not prove the race is closed. The deterministic proof is GatedTokenizerTest. The probe's pattern
  # itself is pinned by tests/test_native_smoke_tokenizer_probe.py (fires on the real error strings,
  # passes a clean log, fails on an unreadable one).
  tokrc=0
  tokhits=$(bash "$REPO_ROOT/service/smoke-probes/tokenizer_freed_in_log.sh" "$SMOKE_TMP/svc.log") || tokrc=$?
  if [ "$tokrc" = "0" ]; then
    echo "  ok   no encode ran against a freed tokenizer"
  else
    echo "  FAIL the tokenizer was freed under an in-flight encode, or the log could not be checked (probe exit $tokrc; nexus-89lp5):"
    head -3 <<<"$tokhits"
    fail=1
  fi
  SVCPID=""
else
  echo "  WARN SIGTERM-under-inference leg NOT covered — bge model absent at $BGE_MODEL"
fi

# ── Voyage-mode boot + egress-proxy wiring (nexus-myg2d) ──────────────────────
# The local-mode boot above never exercises the CLOUD (voyage) config path — the
# exact coverage gap that let two native-image-vs-JVM regressions ship to conexus
# deploys: nexus-0n7uc (voyage-branch OnnxEmbedder boot segfault) and nexus-f1syh
# (Voyage HttpClient ignored the egress proxy). Boot the SAME binary in voyage mode
# with a proxy and assert it (1) boots clean (segfault guard), (2) selected voyage
# mode, (3) wired the proxy onto the client from HTTPS_PROXY. The proxy points at a
# closed local port: construction must succeed (no network call at build time);
# real Voyage routing-through-proxy is covered by EgressProxyTest + the cloud STEP-6.
echo "voyage-mode boot + egress proxy:"
kill "$SVCPID" 2>/dev/null; wait "$SVCPID" 2>/dev/null
# The engine migrates on boot (Main: SchemaMigrator before the HTTP bind), so a second
# boot must target a CLEAN database — re-running Liquibase over the local-mode DB hits
# "relation already exists". With our own PG, create a fresh DB in the same container;
# with an external NX_DB_URL we can't safely reset it, so skip this phase there.
if [ "$OWN_PG" != "1" ]; then
  echo "  skip   voyage-mode phase (external NX_DB_URL — needs a clean DB)"
else
  _bounded 60 docker exec "$PGNAME" psql -U nexus -d nexus -c 'CREATE DATABASE voyagesmoke;' >/dev/null 2>&1 || true
  DEADPORT=$(python3 -c "import socket;s=socket.socket();s.bind(('',0));print(s.getsockname()[1]);s.close()")
  # RDR-210 P2.1: a keyed engine that finds the bge model files boots `dual`, so this
  # cloud-shape boot points the model directory at an EMPTY one: it is the Voyage-only
  # shape on a box that has the real models in ~/.cache too.
  mkdir -p "$SMOKE_TMP/no-onnx-models"
  NX_DB_URL="jdbc:postgresql://localhost:${PGPORT}/voyagesmoke" \
    NX_ONNX_MODEL_DIR="$SMOKE_TMP/no-onnx-models" \
    NX_VOYAGE_API_KEY=dummy-smoke-key HTTPS_PROXY="http://127.0.0.1:${DEADPORT}" \
    "$BIN" > "$SMOKE_TMP/voyage.log" 2>&1 &
SVCPID=$!
VUP=0
for i in $(seq 1 60); do
  kill -0 $SVCPID 2>/dev/null || { echo "FAIL: voyage-mode service exited during startup (segfault?)"; tail -40 "$SMOKE_TMP/voyage.log"; exit 1; }
  # This boot reuses SVCPORT, free again only since the first engine stopped: as wait_healthy, a 200
  # counts only once THIS engine has logged that it serves the port (nexus-rc4pz).
  curl -fsS "$U/health" >/dev/null 2>&1 \
    && grep -qF "event=service_started port=$SVCPORT" "$SMOKE_TMP/voyage.log" && { VUP=1; break; }
  sleep 1
done
[ "$VUP" = "1" ] || { echo "FAIL: voyage-mode service never became healthy"; tail -40 "$SMOKE_TMP/voyage.log"; exit 1; }
# (2) took the cloud (voyage) embedding branch, not local bge/onnx
if grep -qE 'event=embedding_mode_banner mode=voyage' "$SMOKE_TMP/voyage.log"; then
  echo "  ok   voyage-mode boot (no segfault)"
else
  echo "  FAIL voyage mode not selected:"; grep embedding_mode_banner "$SMOKE_TMP/voyage.log" | head; fail=1
fi
# (3) EgressProxy parsed HTTPS_PROXY and set the proxy on the Voyage client
if grep -qE "event=egress_proxy_configured.*port=${DEADPORT}" "$SMOKE_TMP/voyage.log"; then
  echo "  ok   egress proxy wired from HTTPS_PROXY -> 127.0.0.1:${DEADPORT}"
else
  echo "  FAIL egress proxy not configured from HTTPS_PROXY:"; grep egress_proxy "$SMOKE_TMP/voyage.log" | head; fail=1
fi
if grep -qiE "MissingReflection|NoClassDefFound|UnsatisfiedLink|NullPointerException" "$SMOKE_TMP/voyage.log"; then
  echo "FAIL: native runtime error in voyage-mode service log:"; grep -iE "MissingReflection|NoClassDefFound|UnsatisfiedLink|NullPointerException" "$SMOKE_TMP/voyage.log" | head; fail=1
fi
fi  # end voyage-mode phase (OWN_PG)

# ── Boot shapes at the probe's edges (RDR-210 P2.2, nexus-hgzx4) ──────────────
# The cloud shape (key, no bge files) and the three failure shapes (neither family; a truncated
# model, keyless and keyed; a zero model past the size floor) each need a clean database and their
# own env, so they live in their own script. Stop the voyage-mode engine first; the script boots the
# same binary five more times and cleans up after itself. With an external NX_DB_URL (no container to
# create databases in) it SKIPS loudly.
echo "boot shapes (cloud shape + the three failure shapes):"
[ -n "${SVCPID:-}" ] && { kill "$SVCPID" 2>/dev/null; wait "$SVCPID" 2>/dev/null; SVCPID=""; }
if [ "$OWN_PG" = "1" ]; then
  BOOT_SHAPES_PG_CONTAINER="$PGNAME" BOOT_SHAPES_PG_PORT="$PGPORT" BIN="$BIN" ./native-boot-shapes-smoke.sh || fail=1
else
  BIN="$BIN" ./native-boot-shapes-smoke.sh || fail=1
fi

if [ "$fail" = "0" ]; then echo "NATIVE SMOKE PASS"; exit 0; else echo "NATIVE SMOKE FAIL"; exit 1; fi
