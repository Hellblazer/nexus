#!/usr/bin/env bash
# nexus-lp2qo: genuine Linux/arm64 verification of the native-image path, run on
# the macOS host via Docker Desktop (linux/arm64). Builds the native image inside
# the Oracle GraalVM 25.0.3 container using the Maven wrapper (./mvnw -Pnative),
# then boots the resulting Linux binary against a sibling pgvector and asserts the
# jOOQ + liquibase runtime path. Proves the committed metadata is Linux-correct
# (the spike verified macOS/arm64; CI proves amd64; this bridges to Linux now).
set -uo pipefail
REPO="$(cd "$(dirname "$0")/.." && pwd)"
IMG=container-registry.oracle.com/graalvm/native-image:25
NET=lp2qo-net
PG=lp2qo-lin-pg
BUILDER=lp2qo-lin-build

# nexus-rc4pz: bounded docker calls, as native-smoke.sh bounds its own (nexus-ub4ge). GNU timeout on
# Linux; gtimeout from Homebrew coreutils on a Mac; neither on a vanilla Mac, where the call runs
# unbounded as before, with a warning.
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
command -v timeout >/dev/null 2>&1 || command -v gtimeout >/dev/null 2>&1 \
  || echo "WARN: neither timeout nor gtimeout (brew install coreutils); every Docker call runs unbounded" >&2

cleanup() {
  _bounded 60 docker rm -f "$PG" "$BUILDER" >/dev/null 2>&1 || true
  _bounded 60 docker network rm "$NET" >/dev/null 2>&1 || true
  build_lease_release service 2>/dev/null || true
}
trap cleanup EXIT
cleanup

# nexus-8qdpe: the ./mvnw below runs INSIDE the container, but $REPO is bind-mounted,
# so service/target is the same single-writer resource every host build writes. Take
# the host-side build lease around the docker build, as tests/e2e/gc-ab/run-ab.sh does.
# shellcheck source=../scripts/lib/build-lease.sh
. "$REPO/scripts/lib/build-lease.sh"
build_lease_acquire_wait service "${NX_BUILD_LEASE_WAIT:-3600}" linux-native-verify || exit 1

# nexus-k6zxp: service/target's jar may be a hard link into the gate-jar cache. This
# build runs as root in the container, ignores the read-only bit and rewrites the jar
# in place, which would rewrite the cache entry too: unlink it first.
# shellcheck source=../scripts/lib/gate-jar-cache.sh
. "$REPO/scripts/lib/gate-jar-cache.sh"
gate_jar_cache_unshare "$REPO/service/target/nexus-service-1.0-SNAPSHOT.jar"

_bounded 60 docker network create "$NET" >/dev/null
_bounded 600 docker run -d --name "$PG" --network "$NET" \
  -e POSTGRES_DB=nexus -e POSTGRES_USER=nexus -e POSTGRES_PASSWORD=nexus \
  pgvector/pgvector@sha256:b513c48566e4777cd3370451400000c78eda6a08131d68f4c31d4a76f27bd8fd >/dev/null
echo "waiting for pg..."
# 90 attempts: 90 s when docker answers, about 9 min at most when every exec hangs to its 5 s bound.
for _ in $(seq 1 90); do _bounded 5 docker exec "$PG" pg_isready -U nexus >/dev/null 2>&1 && break; sleep 1; done
_bounded 5 docker exec "$PG" pg_isready -U nexus >/dev/null 2>&1 || { echo "FAIL: pgvector not ready after 90 attempts"; exit 2; }
sleep 2; echo "pg ready"

# Build + smoke inside the linux/arm64 GraalVM container. Docker socket + host
# override let the jOOQ codegen runner (service/src/build/java/JooqCodegen.java)
# reach the host daemon; the smoke
# pgvector is reached by container name on $NET. ONNX model mounted from host cache.
# Two hours bound the native build and smoke; a timeout leaves the container to cleanup()'s rm -f.
_bounded 7200 docker run --rm --name "$BUILDER" --platform linux/arm64 --network "$NET" \
  -v "$REPO:$REPO" -w "$REPO/service" \
  -v "$HOME/.m2:/root/.m2" \
  -v "$HOME/.cache/nexus/onnx_models:/root/.cache/nexus/onnx_models" \
  -v /var/run/docker.sock:/var/run/docker.sock \
  -e TESTCONTAINERS_HOST_OVERRIDE=host.docker.internal \
  -e DOCKER_HOST=unix:///var/run/docker.sock \
  --add-host=host.docker.internal:host-gateway \
  --entrypoint bash "$IMG" -c '
    set -e
    echo "=== container: $(native-image --version | head -1) ==="
    echo "=== Linux native build via wrapper ==="
    ./mvnw -q -Pnative -DskipTests package
    echo "=== boot linux native binary + smoke ==="
    export NX_DB_URL="jdbc:postgresql://'"$PG"':5432/nexus" NX_DB_USER=nexus NX_DB_PASS=nexus
    export NX_SERVICE_PORT=8080 NX_SERVICE_TOKEN=lintoken
    ./target/nexus-service > /tmp/lin-svc.log 2>&1 &
    PID=$!
    UP=0
    for i in $(seq 1 60); do
      kill -0 $PID 2>/dev/null || { echo "SVC EXITED"; tail -30 /tmp/lin-svc.log; break; }
      curl -fsS http://localhost:8080/health >/dev/null 2>&1 && { UP=1; break; }
      sleep 1
    done
    [ "$UP" = 1 ] || { echo "LINUX SMOKE FAIL: not healthy"; tail -30 /tmp/lin-svc.log; exit 1; }
    echo -n "version : "; curl -s -H "Authorization: Bearer lintoken" http://localhost:8080/version; echo
    echo -n "put     : "; curl -s -o /dev/null -w "%{http_code}" -H "Authorization: Bearer lintoken" -H "Content-Type: application/json" -X POST -d "{\"project\":\"lin\",\"title\":\"a\",\"content\":\"linux native\",\"tags\":\"t\",\"ttl\":30}" http://localhost:8080/v1/memory/put; echo
    echo -n "get     : "; curl -s -o /dev/null -w "%{http_code}" -H "Authorization: Bearer lintoken" "http://localhost:8080/v1/memory/get?project=lin&title=a"; echo
    echo -n "search  : "; curl -s -o /dev/null -w "%{http_code}" -H "Authorization: Bearer lintoken" -H "Content-Type: application/json" -X POST -d "{\"query\":\"linux\",\"project\":\"lin\"}" http://localhost:8080/v1/memory/search; echo
    # bge-768 EMBED (nexus-pqatt): the DJL tokenizers JNI + onnx-run path that
    # SIGABRTed at lib.rs:475 under native-image. Model mounted from host cache.
    # RDR-204 Phase 2 fix round (nexus-ft04v.16 fix round): posts "model" directly
    # rather than a "collection" -- /v1/vectors/embed no longer serves an
    # unregistered collection name (422), and this probe registers nothing.
    echo -n "embed   : "
    ecode=$(curl -s -o /tmp/lin-embed.out -w "%{http_code}" -H "Authorization: Bearer lintoken" -H "Content-Type: application/json" -X POST -d "{\"model\":\"bge-base-en-v15-768\",\"texts\":[\"linux native embed\"]}" http://localhost:8080/v1/vectors/embed); echo "$ecode"
    kill -0 $PID 2>/dev/null || { echo "LINUX EMBED FAIL: service died on embed (SIGABRT?)"; tail -30 /tmp/lin-svc.log; exit 1; }
    [ "$ecode" = 200 ] && grep -q "\"embeddings\"" /tmp/lin-embed.out || { echo "LINUX EMBED FAIL: $ecode $(head -c160 /tmp/lin-embed.out)"; tail -30 /tmp/lin-svc.log; exit 1; }
    grep -iE "MissingReflection|NoClassDefFound|UnsatisfiedLink|NullPointer" /tmp/lin-svc.log && { echo "LINUX RUNTIME ERROR"; exit 1; } || true
    kill $PID 2>/dev/null || true
    echo "LINUX NATIVE OK"
  '
