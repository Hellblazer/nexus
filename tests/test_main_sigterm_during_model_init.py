# SPDX-License-Identifier: AGPL-3.0-or-later
"""A SIGTERM during the real engine's model init must exit 143, never crash (nexus-o5xyx.1).

WHY THIS EXISTS. ``OrtInitGate`` is proven at the class level by the Java tests, but the
defect lived in ``Main``'s ordering: signal handlers installed FIRST, then ``new
Bge768Embedder()`` on the main thread. Only the real jar exercises that ordering and the
real ONNX Runtime. Before the fix, a SIGTERM landing in ``OrtSession`` creation made
onnxruntime-java's own shutdown hook free ORT's logging manager under the live init:
SIGSEGV, abort, ``rc == -6`` (exit 134 through a shell), an ``hs_err`` file. tests/
test_main_bootstrap_failure.py stops engines with ``terminate()`` and only required that
they stopped, so it passed through the crash (nexus-o5xyx).

HOW. Spawn the jar, wait for the schema migration to finish and then until it logs
``onnx_model_root`` (Main is about to construct the embedder), then SIGTERM at a sweep of offsets
across the init window. Every run must exit 143. Non-vacuity: several runs must have LANDED in init,
which the fixed engine proves by logging ``ort_init_shutdown_wait`` (a pre-fix engine logs nothing
there, so it fails this guard even on offsets where it happened not to crash). The boot wait has two
phases (``_wait_for_migration``, ``_wait_for_log``): the schema walk, bounded by progress like the
substrate's own boot wait, then a short fixed bound for ``onnx_model_root``, where the offsets are
measured. A second case runs the same sweep with the wait bound at zero, where the engine must halt
with 143 instead (nexus-y6aj0).

MODEL-GATED. Needs the ~416MB bge model. Nothing provisioned: skip, loudly. Half
provisioned, or ``NX_REQUIRE_ORT_MODEL=1``: FAIL, so a skip cannot hide a regression on a
host that is meant to have it (see ``_require_model_or_skip``).

Self-contained on purpose (own spawn helper): tests/test_main_bootstrap_failure.py is
owned by another change and this must not couple to its internals.
"""

from __future__ import annotations

import os
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import types
import uuid
from pathlib import Path

import pytest

from nexus.daemon.readiness import MigrationLogScanner
from nexus.db.service_bge_model import service_bge_model_dir, service_bge_model_present
from tests._child_process import popen_in_group
from tests._engine_substrate import (
    _ENGINE_CEILING_S,
    _ENGINE_MIGRATING_STALL_S,
    _ENGINE_STALL_S,
    _bind_wait_phase,
    ensure_engine,
)

_REPO_ROOT = Path(__file__).resolve().parents[1]
_JAR = _REPO_ROOT / "service" / "target" / "nexus-service-1.0-SNAPSHOT.jar"

#: Seconds after the ``onnx_model_root`` log line. Bge session creation takes about half a
#: second warm; the crash window measured on hellmini sat 0.05 to 0.5 s into it.
_OFFSETS_S = (0.0, 0.05, 0.1, 0.15, 0.2, 0.3, 0.4, 0.5, 0.7)

#: Runs in which the deferral must have engaged, or the sweep proved nothing.
_MIN_LANDED = 3

#: The boot wait is two phases, because they scale with different things.
#: Phase 1 is the fresh-database schema walk (about 800 changesets). In develop run 47348593303 (shard 1/6,
#: six suites sharing one host) the engine log's first line was 14:22:39.755 and ``schema_migration_complete``
#: was 14:24:08.809: 89.05 s later, measured from that first line. The spawn came slightly before the first
#: line, so the walk finished about 90 s after spawn, which is when the old single 90 s bound from spawn
#: expired, before ``onnx_model_root`` was logged (it normally follows completion by 0.2 to 0.4 s). The walk
#: is therefore waited out by progress, with the windows the substrate's own boot wait uses
#: (``_ENGINE_STALL_S`` 60 s before and after the walk, ``_ENGINE_MIGRATING_STALL_S`` 180 s while the log
#: still advances, ``_ENGINE_CEILING_S`` 300 s in all): a walk that is slow but moving is not a failure, and
#: one that is stuck is named within a minute or three.
_MIGRATION_POLL_S = 0.25

#: Phase 2 starts when the walk has logged ``schema_migration_complete``. What remains before
#: ``onnx_model_root`` is a few startup checks and token seeding: 0.2 to 0.4 s in every engine boot of that
#: shard. 60 s is two orders of magnitude over it and still names a stuck engine within a minute. Polled every
#: 20 ms, because the SIGTERM offsets are measured from the moment this wait sees the line.
_MODEL_INIT_TIMEOUT_S = 60
_MODEL_INIT_POLL_S = 0.02

#: Pinned to the Java by tests/test_engine_log_literals_pinned.py; both completion sites log it.
_MIGRATION_DONE = "event=schema_migration_complete"
_MODEL_INIT_STARTED = "onnx_model_root"


def _require_model_or_skip() -> None:
    if service_bge_model_present():
        return
    d = service_bge_model_dir()
    if os.environ.get("NX_REQUIRE_ORT_MODEL") == "1":
        pytest.fail(f"NX_REQUIRE_ORT_MODEL=1 but the bge model is not complete at {d}")
    if d.is_dir():
        pytest.fail(
            f"the bge model directory {d} exists but is incomplete; a half-provisioned model must "
            "not turn this crash regression test into a silent skip"
        )
    pytest.skip(f"SKIPPED (not passed): bge model not provisioned at {d}")


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _spawn(state: dict, dbname: str, log_path: Path, extra_env: dict[str, str]):
    java = shutil.which("java")
    assert java is not None, "no java on PATH"
    env = {
        **os.environ,
        "NX_SERVICE_PORT": str(_free_port()),
        "NX_SERVICE_TOKEN": "sigterm-" + uuid.uuid4().hex,
        "NX_DB_URL": f"jdbc:postgresql://127.0.0.1:{state['pg_port']}/{dbname}",
        "NX_DB_USER": "nexus_svc",
        "NX_DB_PASS": "nexus_svc_pass",
        "NX_POOL_SIZE": "4",
        "NX_DB_ADMIN_URL": f"jdbc:postgresql://127.0.0.1:{state['pg_port']}/{dbname}",
        "NX_DB_ADMIN_USER": state["pg_user"],
        "NX_DB_ADMIN_PASS": "",
        **extra_env,
    }
    env.pop("NX_STORAGE_BACKEND", None)
    env.pop("NX_VOYAGE_API_KEY", None)  # local mode: bge loads at boot
    fh = open(log_path, "wb")  # noqa: SIM115 — closed by the caller after reaping
    # popen_in_group records the JVM for the crash sweep (nexus-qsqc6) and makes it a group leader, which the
    # sweep's group kill needs.
    return popen_in_group(
        [java, f"-XX:ErrorFile={log_path.parent}/hs_err_%p.log", "-jar", str(_JAR)],
        popen=subprocess.Popen, env=env, stdout=fh, stderr=fh,
    ), fh


def _wait_for_log(
    proc: subprocess.Popen, log_path: Path, marker: str, timeout_s: float, phase: str,
    poll_s: float = _MODEL_INIT_POLL_S,
) -> None:
    """Block until ``marker`` is in the engine log; fail loud, naming ``phase``, on death or timeout.

    The marker is checked before the process: an engine that logged it and then died is a boot that reached
    the marker, and the SIGTERM assertions after this decide what that means. When the process is found dead
    the log is read once more before the death is reported, because the last line can land between the read
    and the poll. There is no fallback to a different marker: a marker that is never logged fails here, with
    the log tail.
    """
    deadline = time.monotonic() + timeout_s
    while True:
        text = log_path.read_text(errors="replace")
        if marker in text:
            return
        rc = proc.poll()
        if rc is not None:
            text = log_path.read_text(errors="replace")
            if marker in text:
                return
            raise AssertionError(f"engine died (rc={rc}) while {phase}, before logging {marker!r}: {text[-1500:]}")
        assert time.monotonic() < deadline, (
            f"engine never logged {marker!r} within {timeout_s} s while {phase}; log tail:\n{text[-1500:]}"
        )
        time.sleep(poll_s)


def _wait_for_migration(
    proc: subprocess.Popen, log_path: Path, *, stall_s: float = _ENGINE_STALL_S,
    migrating_stall_s: float = _ENGINE_MIGRATING_STALL_S, ceiling_s: float = _ENGINE_CEILING_S,
    poll_s: float = _MIGRATION_POLL_S,
) -> float:
    """Block until the engine logs ``schema_migration_complete``; returns seconds from this call to it.

    Gives up on a stall, not on a clock: ``stall_s`` without migration progress (a new ``Running Changeset:``
    line or ``schema_migration_*`` event) before and after the walk, ``migrating_stall_s`` while it is under
    way, ``ceiling_s`` in all. The same shape as the substrate's ``_wait_engine_ready`` and the bootstrap
    test's ``_wait_ready`` (release PR #1690), on the same scanner. Fails, naming the phase the log shows,
    on death, stall or ceiling; the failure always carries the log tail.
    """
    started_at = last_progress_at = time.monotonic()
    scanner = MigrationLogScanner()
    consumed = 0  # chars of complete lines already fed to the scanner

    def feed(text: str) -> None:
        nonlocal consumed
        complete = text[: text.rfind("\n") + 1]  # a half-written line is not yet a changeset name
        if len(complete) > consumed:
            scanner.feed(complete[consumed:].splitlines())
            consumed = len(complete)

    last_key: tuple = (scanner.changeset, scanner.started, scanner.complete, scanner.pending)
    while True:
        text = log_path.read_text(errors="replace")
        feed(text)
        if scanner.complete:
            return time.monotonic() - started_at
        rc = proc.poll()
        if rc is not None:
            text = log_path.read_text(errors="replace")  # the last line can land between the read and the poll
            feed(text)
            if scanner.complete:
                return time.monotonic() - started_at
            raise AssertionError(
                f"engine died (rc={rc}) while waiting for the schema migration ({_bind_wait_phase(scanner)}), "
                f"before logging {_MIGRATION_DONE!r}: {text[-1500:]}"
            )
        key = (scanner.changeset, scanner.started, scanner.complete, scanner.pending)
        now = time.monotonic()
        if key != last_key:
            last_key, last_progress_at = key, now
        window = migrating_stall_s if scanner.migrating else stall_s
        if now - started_at >= ceiling_s:
            raise AssertionError(
                f"engine never logged {_MIGRATION_DONE!r}: still advancing but past the {ceiling_s:g} s ceiling "
                f"({_bind_wait_phase(scanner)}); log tail:\n{text[-1500:]}"
            )
        if now - last_progress_at >= window:
            raise AssertionError(
                f"engine never logged {_MIGRATION_DONE!r}: no migration progress for {now - last_progress_at:g} s "
                f"(window {window:g} s, {now - started_at:g} s in; {_bind_wait_phase(scanner)}); "
                f"log tail:\n{text[-1500:]}"
            )
        time.sleep(poll_s)


#: (extra engine env, offsets, the log event that proves the sweep reached the path under
#: test). The second case sets the wait bound to zero, so it expires with init in flight on
#: every run that lands there: what a loaded host does to the default bound (nexus-y6aj0, a
#: 6-CPU cgroup with five suites running). The expiry must halt, never ``System.exit``.
#: Fewer offsets there: each one is an engine boot, and this is the slowest test in the suite.
#: The fourth field is how many runs must have landed inside init; the fifth, for the per-push case, stops
#: the sweep at the first landed run. The full sweeps run in the nightly slow leg (Sam 2026-11-19, suite audit
#: item 2: one landed boot per push, the sweeps nightly). Init's length depends on the host (a fast warm Mac
#: finished it inside 0.3 s on 2 of 3 boots, chas never did), so the per-push case escalates through up to
#: three offsets and stops at the first whose SIGTERM landed in init: usually one or two boots. Landing is
#: required, because ``ort_init_shutdown_wait`` is logged only when Main installs its handlers before it
#: builds the embedder, the ordering this case exists to keep; a crash at that one landing is probabilistic
#: (30-40 % a boot before the fix), which the nightly sweeps cover.
_CASES = (
    pytest.param({}, (0.05, 0.15, 0.3), "ort_init_shutdown_wait", 1, True, id="one-landed-boot-per-push"),
    pytest.param({}, _OFFSETS_S, "ort_init_shutdown_wait", _MIN_LANDED, False, id="init-fits-the-bound",
                 marks=pytest.mark.slow),
    pytest.param(
        {"NX_ORT_INIT_SHUTDOWN_WAIT_MS": "0"}, (0.05, 0.1, 0.2, 0.3, 0.4),
        "ort_init_shutdown_halt", _MIN_LANDED, False, id="bound-expires", marks=pytest.mark.slow,
    ),
)


@pytest.mark.needs_stamped_jar
@pytest.mark.parametrize(("extra_env", "offsets", "landed_event", "min_landed", "stop_at_landing"), _CASES)
def test_sigterm_during_bge_init_exits_143_and_never_crashes(
    tmp_path: Path, extra_env: dict[str, str], offsets: tuple[float, ...], landed_event: str, min_landed: int,
    stop_at_landing: bool, record_property,
) -> None:
    _require_model_or_skip()
    state = ensure_engine()
    bindir = Path(state["pg_bin"])
    landed = 0
    results: list[str] = []
    migration_times: list[str] = []
    for offset in offsets:
        db = "nx_sigterm_" + uuid.uuid4().hex[:12]
        subprocess.run(
            [str(bindir / "createdb"), "-h", "127.0.0.1", "-p", str(state["pg_port"]),
             "-U", state["pg_user"], db],
            check=True, capture_output=True, timeout=60,
        )
        log = tmp_path / f"boot-{offset}.log"
        proc, fh = _spawn(state, db, log, extra_env)
        try:
            migration_times.append(f"{_wait_for_migration(proc, log):.1f}")
            _wait_for_log(proc, log, _MODEL_INIT_STARTED, _MODEL_INIT_TIMEOUT_S, "waiting for model init to start")
            time.sleep(offset)
            proc.send_signal(signal.SIGTERM)
            try:
                rc = proc.wait(timeout=60)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
                pytest.fail(f"engine did not exit within 60 s of SIGTERM at +{offset}s")
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            fh.close()
            subprocess.run(
                [str(bindir / "dropdb"), "--force", "-h", "127.0.0.1", "-p", str(state["pg_port"]),
                 "-U", state["pg_user"], db],
                capture_output=True, timeout=60,
            )
        text = log.read_text(errors="replace")
        waited = landed_event in text
        landed += waited
        results.append(f"+{offset}s rc={rc} waited={waited}")
        assert "A fatal error has been detected" not in text, (
            f"JVM crash banner after SIGTERM at +{offset}s:\n{text[-2500:]}"
        )
        assert rc == 143, (
            f"SIGTERM {offset}s after model init began: rc={rc}, want 143 (-6 is SIGABRT after the "
            f"ORT logging-manager SEGV, nexus-o5xyx.1). log tail:\n{text[-2500:]}"
        )
        if stop_at_landing and landed >= min_landed:
            break
    record_property("sigterm_runs", "; ".join(results))
    # Report-only: seconds from the wait's start (just after spawn) to schema_migration_complete, one per boot.
    # Never asserted; it is the number that moves when a shard is loaded.
    record_property("migration_s", "; ".join(migration_times))
    assert landed >= min_landed, (
        f"non-vacuity: SIGTERM must have landed inside model init ({landed_event} logged) on >= "
        f"{min_landed} runs, got {landed}: {results}"
    )


# The wait helper's own contract. No engine, no model: a real child process stands in for the JVM, so these
# run everywhere and show the message each phase fails with.


def _child(code: str) -> subprocess.Popen:
    return subprocess.Popen([sys.executable, "-c", code])


def test_wait_for_log_returns_when_the_marker_is_already_logged(tmp_path: Path) -> None:
    log = tmp_path / "e.log"
    log.write_text("x\n" + _MIGRATION_DONE + " new_changesets=0\n")
    proc = _child("import time; time.sleep(30)")
    try:
        _wait_for_log(proc, log, _MIGRATION_DONE, 5, "waiting for the schema migration")
    finally:
        proc.kill()
        proc.wait()


def test_wait_for_log_names_the_phase_when_the_engine_dies_first(tmp_path: Path) -> None:
    log = tmp_path / "e.log"
    log.write_text("2026-12-04 INFO event=schema_migration_start\n")
    proc = _child("raise SystemExit(3)")
    proc.wait()
    with pytest.raises(AssertionError) as exc:
        _wait_for_log(proc, log, _MIGRATION_DONE, 5, "waiting for the schema migration")
    msg = str(exc.value)
    assert "died (rc=3)" in msg and "waiting for the schema migration" in msg and _MIGRATION_DONE in msg
    assert "event=schema_migration_start" in msg  # the log tail is in the failure


def test_wait_for_log_names_the_phase_and_bound_on_timeout(tmp_path: Path) -> None:
    log = tmp_path / "e.log"
    log.write_text(_MIGRATION_DONE + "\n")  # phase 1 is satisfied; phase 2's marker never comes
    proc = _child("import time; time.sleep(30)")
    try:
        with pytest.raises(AssertionError) as exc:
            _wait_for_log(proc, log, _MODEL_INIT_STARTED, 0.3, "waiting for model init to start")
    finally:
        proc.kill()
        proc.wait()
    msg = str(exc.value)
    assert "never logged 'onnx_model_root' within 0.3 s" in msg and "waiting for model init to start" in msg


def test_a_marker_logged_before_death_is_not_a_failed_wait(tmp_path: Path) -> None:
    """The marker wins the race with the exit, so the SIGTERM assertions, not the wait, judge that boot."""
    log = tmp_path / "e.log"
    log.write_text(_MODEL_INIT_STARTED + "\n")
    proc = _child("raise SystemExit(143)")
    proc.wait()
    _wait_for_log(proc, log, _MODEL_INIT_STARTED, 5, "waiting for model init to start")


def _write_later(path: Path, delay_s: float, text: str) -> threading.Thread:
    def go() -> None:
        time.sleep(delay_s)
        with open(path, "a") as f:
            f.write(text)

    t = threading.Thread(target=go)
    t.start()
    return t


def test_wait_for_log_sees_a_marker_written_late_while_the_engine_lives(tmp_path: Path) -> None:
    log = tmp_path / "e.log"
    log.write_text("boot\n")
    proc = _child("import time; time.sleep(30)")
    writer = _write_later(log, 0.5, _MODEL_INIT_STARTED + "\n")
    try:
        t0 = time.monotonic()
        _wait_for_log(proc, log, _MODEL_INIT_STARTED, 10, "waiting for model init to start")
        assert time.monotonic() - t0 >= 0.4  # it waited for the line, it did not find it already there
    finally:
        writer.join()
        proc.kill()
        proc.wait()


class _FakeClock:
    """A deterministic clock for the waiters: ``sleep`` advances time and writes any log lines now due."""

    def __init__(self, log: Path, writes: list[tuple[float, str]] = ()) -> None:
        self.now = 0.0
        self._log = log
        self._pending = sorted(writes)
        log.touch()
        self._flush()

    def _flush(self) -> None:
        while self._pending and self._pending[0][0] <= self.now:
            with open(self._log, "a") as f:
                f.write(self._pending.pop(0)[1])

    def monotonic(self) -> float:
        return self.now

    def sleep(self, dt: float) -> None:
        self.now += dt
        self._flush()


class _DyingProc:
    """``poll()`` reports the process alive until ``die_at`` calls have been made, then dead with ``rc``.

    ``on_death`` runs at the first dead poll, before it returns: the last log line landing between the
    waiter's read and its poll, which the re-read after a death exists for.
    """

    def __init__(self, rc: int, on_death=lambda: None, die_at: int = 1) -> None:
        self._rc, self._on_death, self._die_at, self.calls = rc, on_death, die_at, 0

    def poll(self):
        self.calls += 1
        if self.calls < self._die_at:
            return None
        self._on_death()
        return self._rc


def _alive() -> _DyingProc:
    return _DyingProc(1, die_at=10**9)


def _use_clock(monkeypatch: pytest.MonkeyPatch, clock: _FakeClock) -> None:
    module = sys.modules[__name__]
    monkeypatch.setattr(module, "time", types.SimpleNamespace(monotonic=clock.monotonic, sleep=clock.sleep))


_STEP = "Running Changeset: db/changelog/x-%d.xml::a::b\n"  # liquibase prints it bare, not as a logback line
_DONE_LINE = f"2026-12-04 14:00:01,000 INFO  [main] dev.nexus.service.db.SchemaMigrator - {_MIGRATION_DONE}\n"


def test_wait_for_log_rereads_the_log_when_the_engine_is_found_dead(tmp_path: Path) -> None:
    """The marker lands after the read and before the poll that reports death: not a failed wait."""
    log = tmp_path / "e.log"
    log.write_text("boot\n")
    proc = _DyingProc(143, on_death=lambda: log.open("a").write(_MODEL_INIT_STARTED + "\n"))
    _wait_for_log(proc, log, _MODEL_INIT_STARTED, 5, "waiting for model init to start")
    assert proc.calls == 1


def test_wait_for_migration_rereads_the_log_when_the_engine_is_found_dead(tmp_path: Path) -> None:
    log = tmp_path / "e.log"
    log.write_text("boot\n")
    proc = _DyingProc(143, on_death=lambda: log.open("a").write(_DONE_LINE))
    elapsed = _wait_for_migration(proc, log, poll_s=0.02)
    assert elapsed >= 0 and proc.calls == 1


def test_wait_for_migration_follows_a_walk_that_outlasts_the_stall_window(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Progress resets the stall clock: a walk of 3.2 s, never silent for more than 0.5 s of a 1.0 s window, passes."""
    log = tmp_path / "e.log"
    clock = _FakeClock(log, [(0.5 * i, _STEP % i) for i in range(1, 7)] + [(3.2, _DONE_LINE)])
    _use_clock(monkeypatch, clock)
    elapsed = _wait_for_migration(
        _alive(), log, stall_s=1.0, migrating_stall_s=1.0, ceiling_s=100, poll_s=0.1,
    )
    assert 3.2 <= elapsed < 3.4


def test_wait_for_migration_uses_the_migrating_window_only_once_the_walk_has_started(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Before any migration output the short window applies...
    log = tmp_path / "idle.log"
    clock = _FakeClock(log)
    _use_clock(monkeypatch, clock)
    with pytest.raises(AssertionError) as before:
        _wait_for_migration(
            _alive(), log, stall_s=1.0, migrating_stall_s=50.0, ceiling_s=1000, poll_s=0.1,
        )
    assert "window 1 s" in str(before.value) and 1.0 <= clock.now < 1.2
    # ...and once a changeset has run, the long one does: the same silence now lasts 50 s.
    log = tmp_path / "walking.log"
    clock = _FakeClock(log, [(0.0, _STEP % 1)])
    _use_clock(monkeypatch, clock)
    with pytest.raises(AssertionError) as during:
        _wait_for_migration(
            _alive(), log, stall_s=1.0, migrating_stall_s=50.0, ceiling_s=1000, poll_s=0.1,
        )
    assert "window 50 s" in str(during.value) and "x-1.xml" in str(during.value) and 50.0 <= clock.now < 50.2


def test_wait_for_migration_stops_at_the_ceiling_even_while_the_log_advances(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log = tmp_path / "e.log"
    clock = _FakeClock(log, [(float(i), _STEP % i) for i in range(1, 200)])  # a new changeset every second
    _use_clock(monkeypatch, clock)
    with pytest.raises(AssertionError) as exc:
        _wait_for_migration(
            _alive(), log, stall_s=5.0, migrating_stall_s=5.0, ceiling_s=20.0, poll_s=0.5
        )
    assert "past the 20 s ceiling" in str(exc.value) and 20.0 <= clock.now < 20.6


def test_wait_for_migration_names_the_changeset_it_stalled_on(tmp_path: Path) -> None:
    log = tmp_path / "e.log"
    log.write_text("Running Changeset: db/changelog/x-7.xml::a::b\n")
    proc = _child("import time; time.sleep(30)")
    try:
        with pytest.raises(AssertionError) as exc:
            _wait_for_migration(proc, log, stall_s=0.3, migrating_stall_s=0.3, ceiling_s=10, poll_s=0.02)
    finally:
        proc.kill()
        proc.wait()
    msg = str(exc.value)
    assert "no migration progress" in msg and "x-7.xml" in msg and _MIGRATION_DONE in msg


def test_wait_for_migration_names_the_phase_when_the_engine_dies(tmp_path: Path) -> None:
    log = tmp_path / "e.log"
    log.write_text("JVM banner\n")
    proc = _child("raise SystemExit(5)")
    proc.wait()
    with pytest.raises(AssertionError) as exc:
        _wait_for_migration(proc, log, poll_s=0.02)
    msg = str(exc.value)
    assert "died (rc=5)" in msg and "before any migration output" in msg and "JVM banner" in msg
