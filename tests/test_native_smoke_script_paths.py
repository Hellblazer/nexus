"""The native smoke scripts under service/, run for real (nexus-s5lfh, nexus-rc4pz).

The sibling native-smoke tests pin substrings of the scripts. These run them, with a stub
``docker`` and a short ``sleep`` first on PATH and a fake ``BIN`` in place of the native
binary, so the throwaway-container lifecycle and the boot-shape checks are exercised
without a native build or a Docker daemon. The stub docker records its argv, one call per
line. native-smoke.sh: the per-run container name, the loopback publish, the readiness
loop, and that every path that started a container also removes that same container.
native-boot-shapes-smoke.sh: each shape against an engine that answers as the published
engine-service-v0.1.164 linux-amd64 binary did on chas (2026-10-23, all five shapes PASS),
and against engines that each break one check.
"""
from __future__ import annotations

import os
import re
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tests._child_process import (
    kill_group,
    kill_if_identity,
    popen_in_group,
    signal_group,
    terminal_signals_default,
)
from tests._tmp_root import child_env_with_tmpdir

SERVICE = Path(__file__).resolve().parent.parent / "service"
SMOKE = SERVICE / "native-smoke.sh"

pytestmark = pytest.mark.skipif(
    sys.platform == "win32" or shutil.which("bash") is None or shutil.which("curl") is None,
    reason="the smoke script is bash and curls the engine",
)

def _sleep_stub(tick: float) -> str:
    """The short ``sleep`` the scripts find first on PATH: one tick of a bounded wait loop.

    The scripts bound their waits by a count of ``sleep 1`` ticks; the stub shortens each tick so a run takes
    seconds. A tick spent while the fake engine is still starting (exec, interpreter, imports) is a tick the
    engine never had: on a loaded CI worker the cloud shape's 90 ticks ran out before a 30 ms start finished
    (develop run 44400504933). So the stub holds its tick while a fake the script started has not yet settled,
    that is, has neither written its pid to ``$FAKE_SETTLED`` (serving, or hung on purpose) nor ended (an
    ended process's args no longer name the fake). The bounds then count ticks of a settled engine only, and
    a hung engine still meets the script's bound. A fake that never settles is held for once, about 30 s.
    """
    return f"""#!/bin/sh
n=0
while [ "$n" -lt 600 ]; do
  pending=
  for pid in $(pgrep -P "$PPID"); do
    [ "$pid" = "$$" ] && continue
    settled=
    [ -f "$FAKE_SETTLED" ] && while read -r s; do [ "$s" = "$pid" ] && settled=1; done < "$FAKE_SETTLED"
    [ -n "$settled" ] && continue
    case "$(ps -o args= -p "$pid" 2>/dev/null)" in *"$FAKE_ENGINE"*) pending=$pid ;; esac
  done
  [ -z "$pending" ] && break
  n=$((n + 1))
  [ "$n" -lt 600 ] || echo "$pending" >> "$FAKE_SETTLED"
  /bin/sleep 0.05
done
exec /bin/sleep {tick}
"""


def _stub_env(fake: Path, settled: Path) -> dict[str, str]:
    assert shutil.which("pgrep") and shutil.which("ps"), "the sleep stub finds the fake engine with pgrep and ps"
    return {"FAKE_ENGINE": str(fake), "FAKE_SETTLED": str(settled)}


_DOCKER = """#!/bin/sh
echo "$*" >> "$DOCKER_LOG"
case "$1" in
  run)
    # The host port taken between the script's probe and docker's bind, on the run's first start only.
    if [ -n "${DOCKER_RUN_PORT_TAKEN_ONCE:-}" ] && [ ! -e "$DOCKER_RUN_PORT_TAKEN_ONCE" ]; then
      : > "$DOCKER_RUN_PORT_TAKEN_ONCE"
      echo "docker: Error response from daemon: driver failed programming external connectivity: Bind for 127.0.0.1:5432 failed: port is already allocated." >&2
      exit 125
    fi
    exit "${DOCKER_RUN_RC:-0}" ;;
  exec) case "$*" in *"CREATE DATABASE"*) exit "${CREATE_DB_RC:-0}" ;; *) exit "${PG_READY_RC:-0}" ;; esac ;;
  *) exit 0 ;;
esac
"""

# Both fakes bind NX_SERVICE_PORT through this. The scripts pick the port with a bind-and-close probe
# (free_port), so another process can take it before the fake binds: a parallel test's server, or
# another run's probe. On develop run 44400504933 the cloud boot died there with EADDRINUSE, the only
# shape that binds and the only one that failed; a stress run on chas (640 runs, 32 at once) showed
# the same death twice. The fake retries for up to ``retry_s`` until the holder lets go; the sleep stub
# holds the script's ticks meanwhile, because the fake has not settled. With ``retry_s`` 0 the fake dies
# at the taken port, as the engine does (an uncaught BindException), and the script's own retry on a
# fresh port is what saves the run. ``held_for`` > 0 makes another process take the port first, for that
# many seconds, at each of the run's first ``hold_binds`` binds (counted in ``count_file``), so a retry boot
# past them binds clean. With ``thief`` the holder answers 200 to every GET, and the fake binds (and dies)
# only after the holder has answered one: the script has seen a /health 200 from a process that is not
# its engine.
_BIND = r'''
import errno, time

_HOLDER = """
import http.server, socket, sys, time
port, secs, thief = int(sys.argv[1]), float(sys.argv[2]), sys.argv[3] == "1"
if thief:
    class T(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"{}")
            print("served", flush=True)

        def log_message(self, *args):
            pass

    srv = http.server.HTTPServer(("127.0.0.1", port), T)
    srv.timeout = 0.2
    print("held", flush=True)
    end = time.monotonic() + secs
    while time.monotonic() < end:
        srv.handle_request()
else:
    s = socket.socket()
    s.bind(("127.0.0.1", port))
    s.listen()
    print("held", flush=True)
    time.sleep(secs)
"""


def bind_service_port(handler, retry_s, held_for, hold_binds, count_file, thief, settle=None):
    port = int(os.environ["NX_SERVICE_PORT"])
    binds = int(open(count_file).read() or 0) if os.path.exists(count_file) else 0
    with open(count_file, "w") as f:
        f.write(str(binds + 1))
    if held_for and binds < hold_binds:
        import subprocess
        holder = subprocess.Popen([sys.executable, "-c", _HOLDER, str(port), str(held_for), "1" if thief else "0"],
                                  stdout=subprocess.PIPE, text=True)
        assert holder.stdout.readline() == "held\n"
        if thief:
            settle()  # waiting on the script's /health: its ticks must run, or the sleep stub holds them for us
            assert holder.stdout.readline() == "served\n"
    deadline = time.monotonic() + retry_s
    while True:
        try:
            return http.server.HTTPServer(("127.0.0.1", port), handler)
        except OSError as e:
            if e.errno != errno.EADDRINUSE or time.monotonic() >= deadline:
                raise
            time.sleep(0.05)
'''

# The fake engine: "exit" dies at once; "health" answers 200 {} to every GET, so the script
# gets past its health wait and fails at its first real assertion (no migration in /version).
_BIN = """#!/usr/bin/env python3
import http.server, os, signal, sys
""" + _BIND + """
signal.alarm(120)  # never outlive a run whose bash was killed before its EXIT trap ran
with open(os.environ["FAKE_BIN_PIDS"], "a") as f:
    f.write(f"{os.getpid()}\\n")
if os.environ["FAKE_BIN_MODE"] == "exit":
    sys.exit(3)
if os.environ["FAKE_BIN_MODE"] == "hang-naming-a-taken-port":  # alive, never serving, the string in its log
    print("WARN a client of this engine: connect failed: Address already in use", flush=True)
    with open(os.environ["FAKE_SETTLED"], "a") as f:
        f.write(f"{os.getpid()}\\n")
    signal.pause()
MODE = os.environ["FAKE_BIN_MODE"]
if os.environ.get("FAKE_ENV_LOG"):  # what the script handed this engine to boot with
    import json
    with open(os.environ["FAKE_ENV_LOG"], "a") as f:
        f.write(json.dumps({k: os.environ.get(k) for k in ("NX_VOYAGE_API_KEY", "NX_ONNX_MODEL_DIR", "HTTPS_PROXY")}) + "\\n")
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        # "completion-*": an engine that has migrated; /v1/status carries rdr229_completion only when
        # the completion work started ("completion-ok"), as the engine's does after its first sample.
        body = b"{}"
        if MODE.startswith("completion-"):
            if self.path == "/version":
                body = b'{"schema_changeset_count":3}'
            elif self.path == "/v1/status" and MODE == "completion-ok":
                body = b'{"rdr229_completion":{"gate1":{"state":"open"}}}'
        self.send_response(200)
        self.end_headers()
        self.wfile.write(body)
    def log_message(self, *args):
        pass
srv = bind_service_port(H, float(os.environ["FAKE_BIND_RETRY_S"]), float(os.environ["FAKE_PORT_HELD_FOR"]),
                        int(os.environ["FAKE_HOLD_BINDS"]), os.environ["FAKE_BIN_PIDS"] + ".binds",
                        os.environ["FAKE_PORT_THIEF"] == "1",
                        lambda: open(os.environ["FAKE_SETTLED"], "a").write(f"{os.getpid()}\\n"))
print(f"event=service_started port={srv.server_address[1]}", flush=True)  # as NexusService.start() logs it
if MODE == "completion-not-started":  # what FkTwins' static holder did in the v0.1.200 to v0.1.202 binaries
    print("event=rdr229_completion_not_started error=ExceptionInInitializerError cause=db/rdr229/p33a-fk-twins.tsv is not on the classpath", flush=True)
with open(os.environ["FAKE_SETTLED"], "a") as f:  # serving: the sleep stub's ticks count from here
    f.write(f"{os.getpid()}\\n")
srv.serve_forever()
"""


def _run(
    tmp_path: Path, *, mode: str, run_rc: int = 0, ready_rc: int = 0, bind_retry_s: float = 20.0, port_held_for: float = 0.0,
    hold_binds: int = 1, port_thief: bool = False, docker_port_taken_once: bool = False, only: str | None = None,
    wait_s: int | None = None, env_extra: dict[str, str] | None = None,
) -> tuple[subprocess.CompletedProcess[str], list[str], list[int]]:
    stubs = tmp_path / "stubs"
    stubs.mkdir(parents=True)
    # 50 ms ticks: the script's waits stay short; the stub holds a tick while the fake is still starting.
    for name, body in (("docker", _DOCKER), ("sleep", _sleep_stub(0.05))):
        (stubs / name).write_text(body)
        (stubs / name).chmod(0o755)
    fake = tmp_path / "nexus-service"
    fake.write_text(_BIN)
    fake.chmod(0o755)
    scratch = tmp_path / "tmp"
    scratch.mkdir()
    log, pids = tmp_path / "docker.log", tmp_path / "bin.pids"
    env = child_env_with_tmpdir({k: v for k, v in os.environ.items() if not k.startswith("NX_DB_")}, scratch)
    env.update(
        PATH=f"{stubs}{os.pathsep}{env.get('PATH', '')}", BIN=str(fake),
        DOCKER_LOG=str(log), DOCKER_RUN_RC=str(run_rc), PG_READY_RC=str(ready_rc),
        FAKE_BIN_MODE=mode, FAKE_BIN_PIDS=str(pids), NX_NO_TELEMETRY="1",
        FAKE_BIND_RETRY_S=str(bind_retry_s), FAKE_PORT_HELD_FOR=str(port_held_for),
        FAKE_HOLD_BINDS=str(hold_binds), FAKE_PORT_THIEF="1" if port_thief else "0",
        **_stub_env(fake, tmp_path / "bin.settled"),
    )
    if docker_port_taken_once:
        env["DOCKER_RUN_PORT_TAKEN_ONCE"] = str(tmp_path / "docker.port-taken")
    # an ambient value must not pick the stage, the wait or the engine's embedder
    for ambient in ("NATIVE_SMOKE_ONLY", "NATIVE_SMOKE_COMPLETION_WAIT_S", "NX_VOYAGE_API_KEY", "NX_ONNX_MODEL_DIR", "HTTPS_PROXY"):
        env.pop(ambient, None)
    env["FAKE_ENV_LOG"] = str(tmp_path / "engine.env")
    if only is not None:
        env["NATIVE_SMOKE_ONLY"] = only
    if wait_s is not None:
        env["NATIVE_SMOKE_COMPLETION_WAIT_S"] = str(wait_s)
    env.update(env_extra or {})
    proc = subprocess.run(["bash", str(SMOKE)], cwd=SERVICE, env=env, capture_output=True, text=True, timeout=180)
    calls = log.read_text().splitlines() if log.exists() else []
    started = [int(p) for p in pids.read_text().split()] if pids.exists() else []
    return proc, calls, started


def _container(calls: list[str]) -> str:
    runs = [c for c in calls if c.startswith("run ")]
    assert len(runs) == 1, calls
    m = re.search(r"--name (nx-smoke-pg-\d+-\d+) ", runs[0])
    assert m, runs[0]
    assert re.search(r" -p 127\.0\.0\.1:\d+:5432 ", runs[0]), f"published beyond loopback: {runs[0]}"
    return m.group(1)


def _gone(pid: int, within: float = 2.0) -> bool:
    """True once ``pid`` has exited; the cleanup trap's kill is asynchronous."""
    deadline = time.monotonic() + within
    while time.monotonic() < deadline:
        if not _alive(pid):
            return True
        time.sleep(0.05)
    return not _alive(pid)


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def test_a_binary_that_dies_at_boot_fails_and_removes_its_container(tmp_path: Path) -> None:
    proc, calls, started = _run(tmp_path, mode="exit")
    out = proc.stdout + proc.stderr
    assert proc.returncode == 1, out
    assert "FAIL: service exited during startup" in out
    name = _container(calls)
    assert f"exec {name} pg_isready -U nexus" in calls
    assert calls[-1] == f"rm -f {name}", calls
    assert len(started) == 1, "the binary ran once"
    assert "was taken before the engine bound it" not in out, "a failure that is not a taken port is not retried"
    assert "logs kept in" in out, "a failed run keeps its scratch dir and says where"


def test_completion_only_stops_after_the_completion_check_when_the_engine_started_it(tmp_path: Path) -> None:
    """nexus-clfse.4: ci.yml's PR trip-wire runs NATIVE_SMOKE_ONLY=completion on the quick-build binary. An engine
    that reports rdr229_completion in /v1/status and logs no start failure passes, and the script stops before the
    jOOQ runtime path (which needs the real client, the models and minutes more)."""
    proc, calls, started = _run(tmp_path, mode="completion-ok", only="completion")
    out = proc.stdout + proc.stderr
    try:
        assert proc.returncode == 0, out
        assert "ok   /v1/status reports rdr229_completion" in out
        assert "ok   svc.log has no ExceptionInInitializerError" in out
        assert "native-smoke (completion only): ok" in out and "jOOQ runtime path:" not in out, out
        assert calls[-1] == f"rm -f {_container(calls)}", calls
        assert len(started) == 1 and _gone(started[0]), "the cleanup trap killed the engine"
    finally:
        for pid in started:
            kill_if_identity(pid, str(tmp_path / "nexus-service"))


def test_completion_only_fails_on_an_engine_whose_completion_work_never_started(tmp_path: Path) -> None:
    """The v0.1.200 to v0.1.202 shape: the engine boots and migrates, FkTwins' static holder throws "is not on the
    classpath", the log carries rdr229_completion_not_started and /v1/status never names rdr229_completion. Both
    halves of the assert see it; the run exits 1 and does not go on to the jOOQ path. This is the check proven red."""
    proc, calls, started = _run(tmp_path, mode="completion-not-started", only="completion", wait_s=3)
    out = proc.stdout + proc.stderr
    try:
        assert proc.returncode == 1, out
        assert "FAIL svc.log has 1 RDR-229 completion start failure line(s)" in out, out
        assert "FAIL /v1/status has no rdr229_completion field after 3 s" in out, out
        assert "native-smoke (completion only): FAILED" in out and "jOOQ runtime path:" not in out, out
        assert calls[-1] == f"rm -f {_container(calls)}", calls
    finally:
        for pid in started:
            kill_if_identity(pid, str(tmp_path / "nexus-service"))


def _engine_envs(tmp_path: Path) -> list[dict[str, str | None]]:
    import json

    log = tmp_path / "engine.env"
    return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []


def test_the_completion_stage_boots_the_cloud_shape_with_no_embedder_provisioned(tmp_path: Path) -> None:
    """nexus-clfse.4 review: the trip-wire job has no bge model and no Voyage key, and an engine with neither exits at
    boot (event=no_embedder_available, Main.java), so the stage hands the engine a dummy key, an EMPTY model directory
    and a proxy on a dead port, in the engine's own environment only."""
    proc, calls, started = _run(tmp_path, mode="completion-ok", only="completion")
    out = proc.stdout + proc.stderr
    try:
        assert proc.returncode == 0, out
        (env,) = _engine_envs(tmp_path)
        assert env["NX_VOYAGE_API_KEY"] == "dummy-smoke-key", env
        model_dir = Path(env["NX_ONNX_MODEL_DIR"] or "")
        assert model_dir.name == "no-onnx-models" and model_dir.parent.parent == tmp_path / "tmp", env
        assert re.fullmatch(r"http://127\.0\.0\.1:\d+", env["HTTPS_PROXY"] or ""), env
    finally:
        for pid in started:
            kill_if_identity(pid, str(tmp_path / "nexus-service"))


def test_the_completion_stage_keeps_a_voyage_key_the_caller_set(tmp_path: Path) -> None:
    proc, calls, started = _run(tmp_path, mode="completion-ok", only="completion", env_extra={"NX_VOYAGE_API_KEY": "caller-key"})
    try:
        assert proc.returncode == 0, proc.stdout + proc.stderr
        assert [e["NX_VOYAGE_API_KEY"] for e in _engine_envs(tmp_path)] == ["caller-key"]
    finally:
        for pid in started:
            kill_if_identity(pid, str(tmp_path / "nexus-service"))


def test_a_full_smoke_boots_the_local_shape_and_leaves_the_embedder_environment_alone(tmp_path: Path) -> None:
    """Only the completion stage is the cloud shape; the whole smoke's first boot is still the local onnx one."""
    proc, calls, started = _run(tmp_path, mode="health")
    try:
        assert proc.returncode == 1 and "FAIL: migration did not apply" in proc.stdout + proc.stderr
        assert _engine_envs(tmp_path) == [{"NX_VOYAGE_API_KEY": None, "NX_ONNX_MODEL_DIR": None, "HTTPS_PROXY": None}]
    finally:
        for pid in started:
            kill_if_identity(pid, str(tmp_path / "nexus-service"))


def test_a_completion_wait_that_is_not_a_number_is_refused(tmp_path: Path) -> None:
    proc, calls, started = _run(tmp_path, mode="completion-ok", only="completion", env_extra={"NATIVE_SMOKE_COMPLETION_WAIT_S": "soon"})
    try:
        assert proc.returncode == 2 and "NATIVE_SMOKE_COMPLETION_WAIT_S='soon' is not a whole number" in proc.stdout + proc.stderr
    finally:
        for pid in started:
            kill_if_identity(pid, str(tmp_path / "nexus-service"))


def test_an_unknown_native_smoke_stage_is_refused_before_anything_starts(tmp_path: Path) -> None:
    """A typo in NATIVE_SMOKE_ONLY must not quietly run (or skip) the whole smoke."""
    proc, calls, started = _run(tmp_path, mode="exit", only="completon")
    assert proc.returncode == 2 and "NATIVE_SMOKE_ONLY='completon' is not a stage" in proc.stdout + proc.stderr
    assert calls == [] and started == []


_RETRY_LINE = re.compile(r"retry:? +port (\d+) was taken before the engine bound it \(Address already in use\); one more boot on a fresh port")


def test_a_port_taken_before_the_engine_binds_gets_one_more_boot_on_a_fresh_port(tmp_path: Path) -> None:
    """nexus-rc4pz: SVCPORT comes from a probe that closes its socket, so another process can take the port
    first. Here one does, and the fake dies at its bind as the engine does (no retry of its own). The script
    boots once more on a fresh port and gets past the health wait to the first real assertion, as the
    health-mode run does; the first boot's log is kept. Without the script's retry: service exited."""
    proc, calls, started = _run(tmp_path, mode="health", bind_retry_s=0, port_held_for=3.0)
    out = proc.stdout + proc.stderr
    try:
        assert proc.returncode == 1, out
        assert "FAIL: migration did not apply" in out, "past the health wait on the second boot"
        assert "FAIL: service exited during startup" not in out, out
        retries = _RETRY_LINE.findall(proc.stdout)
        assert len(retries) == 1 and len(started) == 2, (retries, started, out)
        kept = [Path(p) for p in re.findall(r"logs kept in (\S+)", out)]
        assert len(kept) == 1 and "Address already in use" in (kept[0] / "svc.port-taken.log").read_text()
        assert calls[-1] == f"rm -f {_container(calls)}", calls
    finally:
        for pid in started:
            kill_if_identity(pid, str(tmp_path / "nexus-service"))


def test_a_process_that_took_the_port_and_answers_health_is_not_taken_for_the_engine(tmp_path: Path) -> None:
    """The critique of 59e45b852: a process that took SVCPORT can answer /health 200 while our engine dies at
    its bind, and the health wait took that 200 for the engine. Here the thief answers the script's first
    /health before the fake binds and dies. A 200 counts only once our engine has logged
    event=service_started for SVCPORT, so the script sees its engine exit, retries on a fresh port, and the
    second boot reaches the first real assertion."""
    proc, calls, started = _run(tmp_path, mode="health", bind_retry_s=0, port_held_for=5.0, port_thief=True)
    out = proc.stdout + proc.stderr
    try:
        assert proc.returncode == 1 and "FAIL: migration did not apply" in out, out
        assert len(_RETRY_LINE.findall(proc.stdout)) == 1 and len(started) == 2, (started, out)
    finally:
        for pid in started:
            kill_if_identity(pid, str(tmp_path / "nexus-service"))


def test_a_retry_whose_port_is_taken_again_fails_as_before_with_no_second_retry(tmp_path: Path) -> None:
    proc, calls, started = _run(tmp_path, mode="health", bind_retry_s=0, port_held_for=3.0, hold_binds=2)
    out = proc.stdout + proc.stderr
    assert proc.returncode == 1 and "FAIL: service exited during startup" in out, out
    assert len(_RETRY_LINE.findall(proc.stdout)) == 1 and len(started) == 2, (started, out)


def test_a_live_engine_whose_log_names_a_taken_port_is_never_retried(tmp_path: Path) -> None:
    proc, calls, started = _run(tmp_path, mode="hang-naming-a-taken-port")
    out = proc.stdout + proc.stderr
    try:
        assert proc.returncode == 1 and "FAIL: service never became healthy" in out, out
        assert not _RETRY_LINE.search(proc.stdout) and len(started) == 1, (started, out)
    finally:
        for pid in started:
            kill_if_identity(pid, str(tmp_path / "nexus-service"))


_PG_RETRY_LINE = re.compile(r"retry:? +pgvector host port (\d+) was taken before the container could bind it")


def _pg_runs(calls: list[str]) -> list[tuple[str, str]]:
    """(container name, host port) of every ``docker run`` call."""
    runs = [re.search(r"--name (\S+) .* -p 127\.0\.0\.1:(\d+):5432 ", c) for c in calls if c.startswith("run ")]
    assert all(runs), calls
    return [(m.group(1), m.group(2)) for m in runs if m]


def test_a_pg_host_port_taken_before_docker_binds_it_gets_one_more_start_on_a_fresh_port(tmp_path: Path) -> None:
    """nexus-rc4pz (critique S2): PGPORT comes from the same probe-and-close, so docker can find it taken. The
    container that failed to start is removed and docker runs once more on a fresh port; the run then goes on
    to the engine (which dies at boot here, as the dies-at-boot run does). Without the retry: the run stops at
    "could not start the throwaway pgvector container"."""
    proc, calls, started = _run(tmp_path, mode="exit", docker_port_taken_once=True)
    out = proc.stdout + proc.stderr
    assert "FAIL: service exited during startup" in out and len(started) == 1, out
    runs = _pg_runs(calls)
    assert len(runs) == 2 and runs[0][0] == runs[1][0] and runs[0][1] != runs[1][1], calls
    assert calls.index(f"rm -f {runs[0][0]}") < [i for i, c in enumerate(calls) if c.startswith("run ")][1], calls
    assert len(_PG_RETRY_LINE.findall(proc.stdout)) == 1 and "port is already allocated" in proc.stderr, out
    assert calls[-1] == f"rm -f {runs[0][0]}", calls


def test_a_binary_that_answers_health_is_killed_and_its_container_removed(tmp_path: Path) -> None:
    proc, calls, started = _run(tmp_path, mode="health")
    out = proc.stdout + proc.stderr
    try:
        assert proc.returncode == 1, out
        assert "FAIL: migration did not apply" in out, "past the health wait, at the first real assertion"
        name = _container(calls)
        assert calls[-1] == f"rm -f {name}", calls
        assert len(started) == 1 and _gone(started[0]), "the cleanup trap killed the engine"
    finally:
        for pid in started:  # a pid from the fake's pid file: signal it only while it is still that fake (nexus-xzorj)
            kill_if_identity(pid, str(tmp_path / "nexus-service"))


def test_a_container_that_never_gets_ready_is_removed_before_the_binary_runs(tmp_path: Path) -> None:
    proc, calls, started = _run(tmp_path, mode="exit", ready_rc=1)
    out = proc.stdout + proc.stderr
    assert proc.returncode == 2, out
    name = _container(calls)
    assert f"FAIL: throwaway pgvector {name} not ready after 90 s" in out
    assert calls.count(f"exec {name} pg_isready -U nexus") == 90
    assert calls[-1] == f"rm -f {name}", calls
    assert started == [], "the binary never ran"


def test_a_container_that_cannot_start_stops_the_run_before_the_binary(tmp_path: Path) -> None:
    proc, calls, started = _run(tmp_path, mode="exit", run_rc=125)
    out = proc.stdout + proc.stderr
    assert proc.returncode == 2, out
    assert "FAIL: could not start the throwaway pgvector container nx-smoke-pg-" in out
    assert [c.split()[0] for c in calls] == ["run"], calls
    assert started == []


def test_two_runs_name_their_containers_apart(tmp_path: Path) -> None:
    names = {_container(_run(tmp_path / str(i), mode="exit")[1]) for i in range(2)}
    assert len(names) == 2, names


def test_every_health_wait_in_native_smoke_counts_only_its_own_engine() -> None:
    """nexus-rc4pz: a process that took the port can answer /health while the engine dies at its bind, so every
    /health poll in native-smoke.sh must also find ``event=service_started port=$SVCPORT`` in that boot's own
    log. The first boot's wait is run by the thief test below; the voyage-mode reboot sits past checks the fake
    engine cannot pass (it stops at "migration did not apply"), so its guard is pinned here as text."""
    lines = SMOKE.read_text().splitlines()
    polls = [n for n, line in enumerate(lines) if 'curl -fsS "$U/health"' in line and not line.lstrip().startswith("#")]
    assert len(polls) == 2, polls  # wait_healthy and the voyage-mode reboot; a new poll needs the guard too
    for n, log in zip(polls, ("svc.log", "voyage.log")):
        guard = lines[n] + lines[n + 1]
        assert f'grep -qF "event=service_started port=$SVCPORT" "$SMOKE_TMP/{log}"' in guard, (n + 1, guard)


_SCRIPTS = ["native-smoke.sh", "native-boot-shapes-smoke.sh", "linux-native-verify.sh", "trace-native.sh"]


@pytest.mark.parametrize("script", _SCRIPTS)
def test_every_docker_call_in_the_script_is_bounded(script: str) -> None:
    """nexus-ub4ge bounded native-smoke.sh's docker calls through _bounded (timeout/gtimeout); its
    not-ready rm -f, and every call in native-boot-shapes-smoke.sh, were left unbounded (nexus-s5lfh);
    the two hand-run spike scripts followed (nexus-rc4pz). An ``until`` loop over a docker call is an
    unbounded wait however each call is bounded, so none is allowed. Comment lines are not code."""
    code = [
        (n, line) for n, line in enumerate((SERVICE / script).read_text().splitlines(), 1)
        if not line.lstrip().startswith("#")
    ]
    calls = [(n, line) for n, line in code if re.search(r"(^|[\s;{(]|&&|\|\|)docker\s", line)]
    assert calls, "no docker call found; this test needs updating"  # non-vacuity
    unbounded = [(n, line.strip()) for n, line in calls if not re.search(r"_bounded\s+\d+\s+docker\s", line)]
    assert unbounded == [], unbounded
    waits = [(n, line.strip()) for n, line in code if re.search(r"\buntil\b.*\bdocker\b", line)]
    assert waits == [], waits


def _bounded_fn(script: str) -> str:
    # The function and the top-level INT trap that follows it.
    m = re.search(r"^_bounded\(\) \{\n.*?^\}\ntrap [^\n]* INT\n", (SERVICE / script).read_text(), re.MULTILINE | re.DOTALL)
    assert m, f"{script} defines no _bounded followed by its INT trap"
    return m.group(0)


@pytest.mark.parametrize("script", _SCRIPTS)
def test_bounded_ends_a_hung_command_and_lets_ctrl_c_through(script: str, tmp_path: Path) -> None:
    """timeout without --foreground puts itself in its own process group, so a terminal's Ctrl-C
    never reaches the command it runs (the rc4pz review: a 2 h native build could not be
    interrupted). The SIGINT here goes to the script's whole process group, as a terminal sends it."""
    fn = _bounded_fn(script)
    if shutil.which("timeout") or shutil.which("gtimeout"):
        t0 = time.monotonic()
        out = subprocess.run(["bash", "-c", fn + "_bounded 1 sleep 30; echo rc=$?"], capture_output=True, text=True, timeout=20)
        assert out.stdout.strip() == "rc=124" and time.monotonic() - t0 < 10, out
    else:  # a vanilla Mac: the helper runs the command bare, by design
        out = subprocess.run(["bash", "-c", fn + "_bounded 1 sh -c 'exit 7'; echo rc=$?"], capture_output=True, text=True, timeout=20)
        assert out.stdout.strip() == "rc=7", out
    _assert_ctrl_c_stops(fn, os.environ.copy())
    # uutils timeout (Ubuntu's default, chas) exits 2 on SIGINT where GNU re-raises it, and bash goes
    # on unless its child died by the signal; CI's GNU timeout cannot show that, so a stand-in does.
    shim = tmp_path / "timeout"
    shim.write_text("#!/bin/bash\ntrap 'exit 2' INT\nshift 2\n\"$@\"\n")
    shim.chmod(0o755)
    _assert_ctrl_c_stops(fn, {**os.environ, "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}"})


def _assert_ctrl_c_stops(fn: str, env: dict[str, str]) -> None:
    # SIGINT at its default in the child: a run started with & from a script inherits it ignored.
    # The script runs under a bash caller, as mac-signed-binary-gate.sh runs native-smoke.sh: the script
    # must die by SIGINT, not exit 130, or the caller carries on.
    inner = fn + "trap 'echo cleaned' EXIT\n_bounded 60 sleep 60\necho after"
    with terminal_signals_default():
        proc = popen_in_group(["bash", "-c", 'bash -c "$1"\necho caller-continues', "caller", inner], stdout=subprocess.PIPE, text=True, env=env)
    try:
        time.sleep(0.5)
        t0 = time.monotonic()
        signal_group(proc, signal.SIGINT)
        stdout, _ = proc.communicate(timeout=20)
        assert time.monotonic() - t0 < 10 and "after" not in stdout, "Ctrl-C did not reach the bounded command"
        assert "cleaned" in stdout, "the EXIT cleanup did not run"
        assert "caller-continues" not in stdout and proc.returncode == -signal.SIGINT, (proc.returncode, stdout)
    finally:
        if proc.poll() is None:
            kill_group(proc)
            proc.wait()


# --- native-boot-shapes-smoke.sh (nexus-rc4pz) ---------------------------------------
#
# The script starts every boot under ``env -i``, so the fake engine learns nothing from the
# test's environment: its pid file and its defect are written into its header. It answers each
# shape as engine-service-v0.1.164 did on chas (2026-10-23): the presence line in the engine's
# own shape, then Voyage-only readiness (key, no bge files), the two-remedy refusal (neither),
# the size floor after extracting ONNX Runtime (a model of a few bytes), or ONNX Runtime
# refusing the model in createSession (a 250 MB model of zeros). Failures leave as the JVM's
# uncaught-exception trace on stderr, as the engine's do.

BOOT_SHAPES = SERVICE / "native-boot-shapes-smoke.sh"

_SHAPES_BODY = r'''
import http.server, json, os, signal, sys, time

signal.alarm(120)  # never outlive a run whose bash was killed before its EXIT trap ran
with open(PIDS, "a") as f:
    f.write(f"{os.getpid()} {int('NX_RC4PZ_AMBIENT' in os.environ)} {os.environ['NX_DB_URL']}\n")


def log(line):
    print(line, flush=True)


def settle():
    """Serving, or hung on purpose: the sleep stub's ticks count from here (an ending engine needs no call)."""
    with open(SETTLED, "a") as f:
        f.write(f"{os.getpid()}\n")


def die(trace):
    print('Exception in thread "main" ' + trace, file=sys.stderr, flush=True)
    sys.exit(1)


bge = os.path.join(os.environ["NX_ONNX_MODEL_DIR"], "bge-base-en-v1.5", "onnx")
model, tok = os.path.join(bge, "model.onnx"), os.path.join(bge, "tokenizer.json")
present = os.path.exists(model) and os.path.exists(tok)
key = bool(os.environ.get("NX_VOYAGE_API_KEY"))
if not present:  # a slow start when a test asks for one: the cloud boot waits on readiness, neither on exit
    time.sleep(START_DELAY)
shown = "/opt/elsewhere/onnx" if DEFECT == "cloud-wrong-probe-path" else bge
state = lambda p: "present" if os.path.exists(p) else "absent"
said = (present or (DEFECT == "cloud-presence-wrong" and key)) and not (DEFECT == "truncated-presence-absent" and present)
log(f"event=embedder_presence bge_present={str(said).lower()} voyage_key_present={str(key).lower()} "
    f'bge="model={state(model)} path={shown}/model.onnx tokenizer={state(tok)} path={shown}/tokenizer.json"')
if DEFECT == "truncated-keyed-boots" and present and key:
    present = False  # a key lets the engine boot Voyage-only past a broken model (Sam's ruling: it must not)

if present:
    ort = os.environ["NX_ORT_NATIVE_DIR"]
    if DEFECT != "truncated-skips-extraction":
        log(f"event=ort_native_dir source=extracted dir={ort}/1.20.0-linux-x64")
        open(os.path.join(ort, "libonnxruntime.so"), "w").close()
    if DEFECT == "truncated-reads-as-absent":
        log("event=no_embedder_available")
    size = os.path.getsize(model)
    if size < 1_000_000:
        if DEFECT == "truncated-no-size-floor":
            die("java.lang.IllegalStateException: cannot load the bge model")
        die(f"java.lang.IllegalStateException: model at {model} is {size} bytes, far below the standard fp32 bge export")
    if DEFECT == "zero-boots":
        log("event=service_ready")
    if DEFECT == "zero-hangs":
        settle()
        time.sleep(600)
    if DEFECT == "zero-fails-before-session":
        die("java.lang.RuntimeException: Failed to initialise Bge768Embedder: tokenizer refused")
    if DEFECT == "zero-other-failure":
        die("java.lang.IllegalStateException: pool closed\n\tat ai.onnxruntime.OrtSession.createSession(Native Method)")
    die("java.lang.RuntimeException: Failed to initialise Bge768Embedder: Error code - ORT_INVALID_PROTOBUF - message: "
        f"Load model from {model} failed:Protobuf parsing failed.\n"
        "\tat dev.nexus.service.vectors.Bge768Embedder.<init>(Bge768Embedder.java:296)\n"
        "Caused by: ai.onnxruntime.OrtException: Error code - ORT_INVALID_PROTOBUF\n"
        "\tat ai.onnxruntime.OrtSession.createSession(Native Method)")

if not key:
    if DEFECT == "neither-crashes":
        os.kill(os.getpid(), signal.SIGSEGV)
    if DEFECT == "neither-boots":
        log("event=service_ready")
    remedy = {
        "neither-names-one-remedy": "event=no_embedder_available remedy: set NX_VOYAGE_API_KEY",
        "neither-drops-key-remedy": "event=no_embedder_available remedy: run nx init --service",
        "neither-no-event": "no embedder: set NX_VOYAGE_API_KEY or run nx init --service",
    }.get(DEFECT, "event=no_embedder_available remedy: set NX_VOYAGE_API_KEY or run nx init --service")
    log(remedy)
    if DEFECT == "neither-hangs":
        settle()
        time.sleep(600)
    sys.exit(0 if DEFECT == "neither-exits-zero" else 1)

if DEFECT == "cloud-dies-before-ready":
    die("java.lang.IllegalStateException: Voyage client refused")
if DEFECT == "cloud-extracts-ort":
    log("event=ort_native_dir source=extracted")
if DEFECT == "cloud-fills-ort-dir":
    open(os.path.join(os.environ["NX_ORT_NATIVE_DIR"], "libonnxruntime.so"), "w").close()
if DEFECT == "cloud-builds-onnx-root":
    log("event=onnx_model_root root=/opt/elsewhere source=default")
if DEFECT == "cloud-ignores-sigterm":
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
version = {"embedding_mode": "voyage", "embedding_models": ["voyage-context-3", "voyage-code-3"]}
if DEFECT == "cloud-reports-bge":
    version = {"embedding_mode": "local", "embedding_models": ["bge-base-en-v15-768"]}


class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(404 if DEFECT == "cloud-no-version" else 200)
        self.end_headers()
        self.wfile.write(json.dumps(version).encode())

    def log_message(self, *args):
        pass


srv = bind_service_port(H, BIND_RETRY_S, PORT_HELD_FOR, HOLD_BINDS, PIDS + ".binds", False)
if DEFECT == "cloud-hangs-naming-a-taken-port":  # alive and never ready, with the string in its log
    log("WARN a client of this engine: connect failed: Address already in use")
if DEFECT not in ("cloud-never-ready", "cloud-hangs-naming-a-taken-port"):
    log("event=service_ready")
settle()
srv.serve_forever()
'''

_SHAPES = ("cloud-shape", "neither-family", "truncated-model:keyless", "truncated-model:keyed", "zero-model")


class _ShapesRun:
    def __init__(self, proc: subprocess.CompletedProcess[str], calls: list[str], boots: list[tuple[int, str]],
                 leftover: list[int], scratch: Path) -> None:
        self.proc, self.calls, self.boots, self.leftover, self.scratch = proc, calls, boots, leftover, scratch
        self.elapsed = 0.0
        self.leaked: list[int] = []
        self.out = proc.stdout + proc.stderr

    def verdicts(self) -> dict[str, tuple[str, list[str]]]:
        """shape -> (PASS|FAIL, the indented ``FAIL <check>`` lines printed for it)."""
        found: dict[str, tuple[str, list[str]]] = {}
        fails: list[str] = []
        for line in self.proc.stdout.splitlines():
            if line.startswith("    FAIL "):
                fails.append(line[len("    FAIL "):])
            elif m := re.match(r"^(PASS|FAIL) (\S+?)(?: \((keyless|keyed)\b|\s|$)", line):
                found[m.group(2) + (f":{m.group(3)}" if m.group(3) else "")] = (m.group(1), fails)
                fails = []
        return found

    def kept(self) -> list[Path]:
        return sorted(self.scratch.glob("native-boot-shapes.*"))


def _run_shapes(
    tmp_path: Path, *, defect: str = "", db_url: str | None = None, require_shapes: bool = False,
    borrowed_pg: tuple[str, str] | None = None, tick: float = 0.1, start_delay: float = 0.0,
    port_held_for: float = 0.0, bind_retry_s: float = 20.0, hold_binds: int = 1, docker_port_taken_once: bool = False,
    **docker_rc: int,
) -> _ShapesRun:
    stubs = tmp_path / "stubs"
    stubs.mkdir(parents=True)
    # 100 ms ticks: the script's waits are 1 s loops (90 for readiness and for a failing boot's exit, 30
    # after SIGTERM); a tenth keeps a run to seconds. The stub counts a tick only once the fake has settled
    # (_sleep_stub), so a hung engine meets the 9 s bound and a slow start spends none of it.
    for name, body in (("docker", _DOCKER), ("sleep", _sleep_stub(tick))):
        (stubs / name).write_text(body)
        (stubs / name).chmod(0o755)
    log, pids, settled = tmp_path / "docker.log", tmp_path / "bin.pids", tmp_path / "bin.settled"
    fake = tmp_path / "nexus-service"
    fake.write_text(
        f"#!/usr/bin/env python3\nDEFECT = {defect!r}\nPIDS = {str(pids)!r}\nSETTLED = {str(settled)!r}\n"
        f"START_DELAY = {start_delay!r}\nPORT_HELD_FOR = {port_held_for!r}\nBIND_RETRY_S = {bind_retry_s!r}\n"
        f"HOLD_BINDS = {hold_binds!r}\n"
        f"{_BIND}{_SHAPES_BODY}"
    )
    fake.chmod(0o755)
    scratch = tmp_path / "tmp"
    scratch.mkdir()
    base = {k: v for k, v in os.environ.items() if not k.startswith(("NX_DB_", "BOOT_SHAPES_", "NATIVE_SMOKE_"))}
    env = child_env_with_tmpdir(base, scratch)
    env.update(PATH=f"{stubs}{os.pathsep}{env.get('PATH', '')}", BIN=str(fake), DOCKER_LOG=str(log), NX_NO_TELEMETRY="1")
    env.update(_stub_env(fake, settled))
    if docker_port_taken_once:
        env["DOCKER_RUN_PORT_TAKEN_ONCE"] = str(tmp_path / "docker.port-taken")
    env["NX_RC4PZ_AMBIENT"] = "1"  # the script boots under env -i; the fake records whether this leaked through
    env.update({k.upper(): str(v) for k, v in docker_rc.items()})
    if db_url is not None:
        env["NX_DB_URL"] = db_url
    if require_shapes:
        env["NATIVE_SMOKE_REQUIRE_SHAPES"] = "1"
    if borrowed_pg is not None:
        env["BOOT_SHAPES_PG_CONTAINER"], env["BOOT_SHAPES_PG_PORT"] = borrowed_pg
    boots: list[tuple[int, str]] = []
    leaked: list[int] = []
    t0 = time.monotonic()
    try:
        proc = subprocess.run(["bash", str(BOOT_SHAPES)], cwd=SERVICE, env=env, capture_output=True, text=True, timeout=300)
    finally:
        if pids.exists():
            rows = [line.split(" ", 2) for line in pids.read_text().splitlines()]
            boots = [(int(pid), url) for pid, _, url in rows]
            leaked = [int(pid) for pid, leak, _ in rows if leak == "1"]
        leftover = [pid for pid, _ in boots if not _gone(pid, 1.0)]
        for pid in leftover:  # a pid from the fake's pid file: signal it only while it is still that fake (nexus-xzorj)
            kill_if_identity(pid, str(fake))
    calls = log.read_text().splitlines() if log.exists() else []
    run = _ShapesRun(proc, calls, boots, leftover, scratch)
    run.elapsed, run.leaked = time.monotonic() - t0, leaked
    return run


def _own_container(calls: list[str]) -> tuple[str, str]:
    runs = [c for c in calls if c.startswith("run ")]
    assert len(runs) == 1, calls
    m = re.search(r"--name (nx-bootshapes-pg-\d+) .* -p 127\.0\.0\.1:(\d+):5432 ", runs[0])
    assert m, f"not named per run, or published beyond loopback: {runs[0]}"
    return m.group(1), m.group(2)


def _databases(calls: list[str], container: str) -> list[str]:
    return [m.group(1) for c in calls if (m := re.fullmatch(rf"exec {container} psql -U nexus -d nexus -c CREATE DATABASE (\w+);", c))]


def test_every_boot_shape_passes_against_an_engine_that_answers_as_the_published_binary_did(tmp_path: Path) -> None:
    run = _run_shapes(tmp_path)
    assert run.proc.returncode == 0, run.out
    assert run.verdicts() == {shape: ("PASS", []) for shape in _SHAPES}, run.out
    assert "BOOT SHAPES PASS" in run.out
    assert run.leftover == [], "every engine ended before the script did"
    assert run.leaked == [], "an engine saw the test's environment: the boot is not under env -i"
    # The throwaway pgvector: cleared first, started once on loopback, removed last; each boot gets
    # its own fresh database, and the engine is pointed at that database on the published port.
    name, port = _own_container(run.calls)
    assert run.calls[0] == f"rm -f {name}" and run.calls[-1] == f"rm -f {name}", run.calls
    dbs = _databases(run.calls, name)
    assert len(dbs) == len(_SHAPES) == len(set(dbs)), run.calls
    assert [url for _, url in run.boots] == [f"jdbc:postgresql://localhost:{port}/{db}" for db in dbs], run.boots
    assert run.kept() == [], "a passing run removes its scratch dir"


def test_a_port_taken_between_the_scripts_probe_and_the_engines_bind_still_passes_every_shape(tmp_path: Path) -> None:
    """develop run 44400504933 (shard 1, xdist): the cloud shape FAILed on "reaches service_ready" with every
    other shape passing. The fake died binding NX_SERVICE_PORT (EADDRINUSE): the script had probed the port
    free and another process took it before the bind. Here a process holds the port for 2 s as the cloud boot
    binds; the fake waits it out (_BIND) and the stub does not count those 2 s against the 9 s bound. Without
    the retry the cloud shape fails exactly as CI's did."""
    run = _run_shapes(tmp_path, port_held_for=2.0)
    assert run.proc.returncode == 0, run.out
    assert run.verdicts() == {shape: ("PASS", []) for shape in _SHAPES}, run.out
    assert run.leftover == [], "every engine ended before the script did"


def test_a_port_the_engine_cannot_bind_gets_one_more_cloud_boot_on_a_fresh_port(tmp_path: Path) -> None:
    """nexus-rc4pz, the script side: the fake dies at the taken port as the engine does (no retry of its
    own), and the cloud shape boots once more on a fresh database and port. Every shape passes, the retry
    is named once, and the first boot's files are kept beside the second's. Without the script's retry
    the cloud shape fails on "reaches service_ready", as CI's did."""
    run = _run_shapes(tmp_path, port_held_for=3.0, bind_retry_s=0)
    assert run.proc.returncode == 0, run.out
    assert run.verdicts() == {shape: ("PASS", []) for shape in _SHAPES}, run.out
    retries = _RETRY_LINE.findall(run.proc.stdout)
    assert len(retries) == 1 and len(run.boots) == len(_SHAPES) + 1, run.out
    name, port = _own_container(run.calls)
    dbs = _databases(run.calls, name)
    assert len(dbs) == len(_SHAPES) + 1 and dbs[0] == dbs[1], "the second cloud boot gets its database re-created"
    assert [url for _, url in run.boots] == [f"jdbc:postgresql://localhost:{port}/{db}" for db in dbs], run.boots
    assert run.leftover == [] and run.kept() == [], "every engine ended, and a passing run removes its scratch dir"


def test_a_cloud_retry_whose_port_is_taken_again_fails_as_before_with_no_second_retry(tmp_path: Path) -> None:
    run = _run_shapes(tmp_path, port_held_for=3.0, bind_retry_s=0, hold_binds=2)
    assert run.proc.returncode == 1, run.out
    verdicts = run.verdicts()
    assert verdicts["cloud-shape"][0] == "FAIL" and [g for g in verdicts["cloud-shape"][1] if g.startswith("reaches service_ready")], run.out
    assert {s: v[0] for s, v in verdicts.items() if s != "cloud-shape"} == dict.fromkeys(_SHAPES[1:], "PASS"), run.out
    assert len(_RETRY_LINE.findall(run.proc.stdout)) == 1 and len(run.boots) == len(_SHAPES) + 1, run.out


def test_a_pg_host_port_taken_before_docker_binds_it_gets_one_more_start_for_the_shapes(tmp_path: Path) -> None:
    """nexus-rc4pz (critique S2): the throwaway pgvector's host port, as native-smoke.sh's. Without the retry:
    "cannot start the throwaway pgvector container", exit 2, no boot."""
    run = _run_shapes(tmp_path, docker_port_taken_once=True)
    assert run.proc.returncode == 0, run.out
    assert run.verdicts() == {shape: ("PASS", []) for shape in _SHAPES}, run.out
    runs = _pg_runs(run.calls)
    assert len(runs) == 2 and runs[0][0] == runs[1][0] and runs[0][1] != runs[1][1], run.calls
    assert len(_PG_RETRY_LINE.findall(run.proc.stdout)) == 1, run.out
    assert {url.rsplit("/", 1)[0] for _, url in run.boots} == {f"jdbc:postgresql://localhost:{runs[1][1]}"}, run.boots
    assert run.calls[-1] == f"rm -f {runs[0][0]}", run.calls


def test_an_engine_that_starts_slower_than_the_scripts_bounds_still_passes_every_shape(tmp_path: Path) -> None:
    """The script's bounds are counts of ``sleep`` ticks, and a plain stub's ticks run on while the fake
    engine is still starting (or waiting out a taken port). Here 90 ticks are well under a second of stub
    time and the cloud and neither boots start 3 s late; the shapes pass because a tick counts only once
    the engine has settled (_sleep_stub). With a plain ``sleep 0.005`` stub this run fails both shapes."""
    run = _run_shapes(tmp_path, tick=0.005, start_delay=3.0)
    assert run.proc.returncode == 0, run.out
    assert run.verdicts() == {shape: ("PASS", []) for shape in _SHAPES}, run.out
    assert run.leftover == [], "every engine ended before the script did"


def test_a_borrowed_container_is_used_and_never_started_or_removed(tmp_path: Path) -> None:
    """native-smoke.sh hands the script its own pgvector (the release workflow's path)."""
    run = _run_shapes(tmp_path, borrowed_pg=("nx-smoke-pg-1-2", "5999"))
    assert run.proc.returncode == 0, run.out
    assert run.verdicts() == {shape: ("PASS", []) for shape in _SHAPES}, run.out
    assert not [c for c in run.calls if c.split()[0] in ("run", "rm")], run.calls
    dbs = _databases(run.calls, "nx-smoke-pg-1-2")
    assert [url for _, url in run.boots] == [f"jdbc:postgresql://localhost:5999/{db}" for db in dbs] and len(dbs) == 5, run.calls


_EXIT = ("exits within the bound", "exits non-zero, not a crash or a kill")


@pytest.mark.parametrize(
    ("defect", "fails"),
    [
        ("cloud-never-ready", {"cloud-shape": ["reaches service_ready"]}),
        # A live engine whose log happens to name a taken port is never retried (nexus-rc4pz).
        ("cloud-hangs-naming-a-taken-port", {"cloud-shape": ["reaches service_ready"]}),
        ("cloud-dies-before-ready", {"cloud-shape": ["reaches service_ready"]}),
        ("cloud-presence-wrong", {"cloud-shape": ["probe saw the voyage key and no bge"]}),
        ("cloud-no-version", {"cloud-shape": ["GET /version answers", "/version reports embedding_mode voyage"]}),
        ("cloud-wrong-probe-path", {"cloud-shape": ["probe looked in NX_ONNX_MODEL_DIR"]}),
        ("cloud-reports-bge", {"cloud-shape": ["/version reports embedding_mode voyage with Voyage models only"]}),
        ("cloud-extracts-ort", {"cloud-shape": ["no ort_native_dir event"]}),
        ("cloud-builds-onnx-root", {"cloud-shape": ["no onnx_model_root event"]}),
        ("cloud-fills-ort-dir", {"cloud-shape": ["NX_ORT_NATIVE_DIR stays empty"]}),
        ("cloud-ignores-sigterm", {"cloud-shape": ["SIGTERM exits 143"]}),
        ("neither-hangs", {"neither-family": list(_EXIT)}),
        ("neither-exits-zero", {"neither-family": [_EXIT[1]]}),
        ("neither-crashes", {"neither-family": [_EXIT[1], "logs event=no_embedder_available",
                                                 "names the Voyage-key remedy", "names the local-model remedy"]}),
        ("neither-boots", {"neither-family": ["never reaches service_ready"]}),
        ("neither-no-event", {"neither-family": ["logs event=no_embedder_available"]}),
        ("neither-drops-key-remedy", {"neither-family": ["names the Voyage-key remedy"]}),
        ("neither-names-one-remedy", {"neither-family": ["names the local-model remedy"]}),
        ("truncated-presence-absent", {leg: ["probe reports the truncated model PRESENT"]
                                       for leg in ("truncated-model:keyless", "truncated-model:keyed")}),
        ("truncated-reads-as-absent", {leg: ["is not reported as absent"] for leg in ("truncated-model:keyless", "truncated-model:keyed")}),
        ("truncated-no-size-floor", {leg: ["names the size floor"] for leg in ("truncated-model:keyless", "truncated-model:keyed")}),
        ("truncated-skips-extraction", {
            "truncated-model:keyless": ["positive control: applyAtBoot logged", "positive control: NX_ORT_NATIVE_DIR was filled"],
            "truncated-model:keyed": ["positive control: applyAtBoot logged", "positive control: NX_ORT_NATIVE_DIR was filled"],
            "zero-model": ["ONNX Runtime extracted (applyAtBoot ran)"],
        }),
        ("truncated-keyed-boots", {"truncated-model:keyed": [
            *_EXIT, "never reaches service_ready", "positive control: applyAtBoot logged",
            "positive control: NX_ORT_NATIVE_DIR was filled", "names the size floor"]}),
        ("zero-hangs", {"zero-model": [*_EXIT, "reached createSession", "the failure is the embedder's"]}),
        ("zero-boots", {"zero-model": ["never reaches service_ready"]}),
        ("zero-fails-before-session", {"zero-model": ["reached createSession"]}),
        ("zero-other-failure", {"zero-model": ["the failure is the embedder's"]}),
    ],
)
def test_each_check_fails_on_an_engine_that_breaks_it_and_nothing_else_does(
    tmp_path: Path, defect: str, fails: dict[str, list[str]],
) -> None:
    """One defect in the fake engine fails exactly the checks it breaks, in the shapes it reaches;
    every other shape still passes, so the fake started and the run went the whole way."""
    run = _run_shapes(tmp_path, defect=defect)
    assert run.proc.returncode == 1, run.out
    verdicts = run.verdicts()
    assert set(verdicts) == set(_SHAPES), run.out
    for shape in _SHAPES:
        want = fails.get(shape, [])
        status, got = verdicts[shape]
        # str messages: pytest prints a str whole, where a tuple's repr was cut before the failing check's line.
        assert status == ("FAIL" if want else "PASS"), f"{shape}\n{run.out}"
        assert len(got) == len(want) and all(any(g.startswith(w) for g in got) for w in want), f"{shape} {got} {want}\n{run.out}"
    assert "BOOT SHAPES FAIL" in run.out
    # None of these defects is a taken port, so no boot is retried: one boot per shape, and the verdicts above
    # are the first boot's (nexus-rc4pz).
    assert len(run.boots) == len(_SHAPES) and not _RETRY_LINE.search(run.proc.stdout), run.out
    assert run.leftover == [], "the script ended every engine it started, the hung ones included"
    # A hung engine is killed by the script's 90-step bound (9 s here), not by the fake's 120 s alarm.
    assert run.elapsed < 90, f"{run.elapsed:.0f} s: something other than the script ended a hung engine"
    assert len(run.kept()) == 1 and "logs kept in" in run.out, "a failed run keeps its scratch dir and says where"


def test_the_zero_model_is_past_the_engines_size_floor() -> None:
    """Below Bge768Embedder.MIN_MODEL_BYTES the zero-model shape would fail at the size floor, as the
    truncated shape does, and its createSession check would fail at release, not here."""
    java = (SERVICE / "src/main/java/dev/nexus/service/vectors/Bge768Embedder.java").read_text()
    floor = re.search(r"MIN_MODEL_BYTES = ([\d_]+)L;", java)
    size = re.search(r"truncate\((\d+)\)", BOOT_SHAPES.read_text())
    assert floor and size, "the floor constant or the zero model's size moved; this test needs updating"
    assert int(size.group(1)) > int(floor.group(1).replace("_", "")), (size.group(1), floor.group(1))


def test_a_container_that_cannot_start_or_never_gets_ready_stops_the_run_before_any_boot(tmp_path: Path) -> None:
    run = _run_shapes(tmp_path / "start", docker_run_rc=125)
    assert run.proc.returncode == 2 and "FAIL: cannot start the throwaway pgvector container" in run.out, run.out
    assert run.boots == []
    run = _run_shapes(tmp_path / "ready", pg_ready_rc=1)
    assert run.proc.returncode == 2 and "FAIL: pgvector never became ready" in run.out, run.out
    name, _ = _own_container(run.calls)
    assert run.calls[-1] == f"rm -f {name}" and run.boots == [], run.calls


def test_a_database_that_cannot_be_created_fails_every_shape_without_booting(tmp_path: Path) -> None:
    run = _run_shapes(tmp_path, create_db_rc=1)
    assert run.proc.returncode == 1, run.out
    assert {s: v[0] for s, v in run.verdicts().items()} == dict.fromkeys(_SHAPES, "FAIL"), run.out
    assert run.out.count("FAIL: cannot create database bootshape_") == len(_SHAPES)
    name, _ = _own_container(run.calls)
    assert run.calls[-1] == f"rm -f {name}" and run.boots == [], run.calls


def test_an_external_database_skips_the_shapes_loudly_and_fails_when_they_are_required(tmp_path: Path) -> None:
    url = "jdbc:postgresql://127.0.0.1:1/external"
    run = _run_shapes(tmp_path / "a", db_url=url)
    assert run.proc.returncode == 0, run.out
    assert "SKIP boot shapes" in run.proc.stdout and "NOT covered" in run.proc.stdout
    assert run.calls == [] and run.boots == []
    run = _run_shapes(tmp_path / "b", db_url=url, require_shapes=True)
    assert run.proc.returncode == 3, run.out
    assert "NATIVE_SMOKE_REQUIRE_SHAPES=1 and the boot shapes were skipped" in run.proc.stdout
    assert run.calls == [] and run.boots == []
