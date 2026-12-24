# SPDX-License-Identifier: AGPL-3.0-or-later
"""SessionStart's host sweep runs detached from the hook (nexus-fban1, fix round).

The hook binds, writes its markers and starts ``python -m nexus.hooks.identity_sweep_child``; the child reads the token
file the bind wrote and reports the gone holders under a safety budget. These tests hold the child's behaviour: the hook
does not wait for it, the budget counts only the sending of verdicts, refused rows cannot starve the rest, rows the
engine would refuse as still reserved are not sent, a verdict that was not sent keeps its token file, and ``nx identity
sweep`` still deletes the token files of holders already recorded gone. Tenant-free: the engine is
:class:`tests.identity.fake_engine.FakeEngine`, or a small HTTP server for the one test that starts the real child."""
from __future__ import annotations

import itertools
import json
import logging
import os
import random
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
import structlog
from structlog.testing import capture_logs

from nexus.hooks import identity_sweep_child as child
from nexus.hooks import work_reap_child
from nexus.identity import sweep as sweep_module
from nexus.identity.bind_client import IdentityClient, IdentityUnavailableError
from nexus.identity.delegated import delegated_token_path
from nexus.identity.holder import this_host
from nexus.identity.ops import CallerFacts, IdentityCommandError, IdentityEnv, alive_lines
from nexus.identity.sweep import SWEEP_BUDGET_S, Budget
from nexus.identity.token_file import TokenFile, token_path, write_token_file
from tests._llm_fake_server import wait_until
from tests._module_seam import setattr_in
from tests.identity.fake_engine import FakeEngine, _refuse
from tests.identity.fakes import HOST, FakeProcesses

T0 = "2026-11-17T08:00:00Z"
OWN_PID = 500
#: The median engine round trip measured from the dev Mac to the cloud endpoint (nexus-fban1).
RTT_S = 0.163


class Box:
    """An engine, a process table and an identity directory, and the sweep the child runs over them."""

    def __init__(self, tmp_path: Path) -> None:
        self.now = [1_000.0]
        # an engine older than nexus-fban1 lists recorded-gone holders, so the sweep must still skip them itself
        self.engine = FakeEngine(lists_recorded_gone=True)
        self.procs = FakeProcesses(tmp_path / "claude-sessions", host=HOST)
        self.identity_dir = tmp_path / "config" / "identity"

    def holder(self, pid: int) -> dict[str, Any]:
        return {"host": HOST, "pid": pid, "started_at": pid * 1000, "proc_start": T0, "session_id": f"sid-{pid}"}

    def dead(self, pid: int, *, kind: str = "ephemeral", state: str = "lapsed", **kw: Any) -> str:
        """An identity whose holder process has exited."""
        return self.engine.stage(kind=kind, state=state, generation=1, holder=self.holder(pid), **kw)

    def token_file(self, pid: int, identity: str, path: Path | None = None) -> Path:
        path = path or token_path(self.identity_dir, pid, pid * 1000)
        write_token_file(path, TokenFile(identity=identity, generation=1, token=None, expires_at=None,
                                         session_id=f"sid-{pid}", pid=pid, started_at=pid * 1000, proc_start=T0,
                                         host=HOST, registry_dir=str(self.procs.sessions_dir)))
        return path

    def request(self) -> child.SweepRequest:
        return child.SweepRequest(identity_dir=self.identity_dir, claude_pid=OWN_PID, started_at=OWN_PID * 1000,
                                  token_file=None)

    def sweep(self, **kw: Any) -> Any:
        kw.setdefault("now", lambda: self.now[0])
        kw.setdefault("budget", Budget(SWEEP_BUDGET_S, clock=lambda: self.now[0]))
        kw.setdefault("start_at", lambda n: 0)
        return child.run_sweep(self.engine, self.procs, self.request(), **kw)

    def gone_ids(self) -> list[str]:
        return [args[0] for args in self.engine.ids_called("gone")]

    def slow_gone(self, seconds: float = RTT_S) -> None:
        """Each ``gone`` costs *seconds* on the box's clock."""
        real = self.engine.gone

        def gone(*a: Any, **k: Any) -> Any:
            self.now[0] += seconds
            return real(*a, **k)

        self.engine.gone = gone  # type: ignore[method-assign]


@pytest.fixture
def box(tmp_path: Path) -> Box:
    return Box(tmp_path)


@pytest.fixture
def info_logs():
    """The sweep's trace is info lines; the suite's structlog wrapper drops info by default."""
    old = structlog.get_config()["wrapper_class"]
    structlog.configure(wrapper_class=structlog.make_filtering_bound_logger(logging.INFO))
    try:
        yield
    finally:
        structlog.configure(wrapper_class=old)


# ── the budget ──────────────────────────────────────────────────────────────


def test_the_budget_starts_after_the_listing_so_a_slow_listing_does_not_use_it(box: Box) -> None:
    ids = [box.dead(pid) for pid in range(10_000, 10_004)]
    real = box.engine.bindings_by_host

    def slow(*a: Any, **k: Any) -> Any:
        box.now[0] += SWEEP_BUDGET_S * 3
        return real(*a, **k)

    box.engine.bindings_by_host = slow  # type: ignore[method-assign]

    report = box.sweep()

    assert box.gone_ids() == ids and report.recorded_gone == ids and not report.budget_exhausted


def test_the_budget_is_counted_on_a_clock_the_wall_clock_cannot_move(box: Box, monkeypatch: pytest.MonkeyPatch) -> None:
    """The default budget: a wall clock that jumps a day between verdicts (a laptop waking) ends nothing."""
    ids = [box.dead(pid) for pid in range(10_000, 10_004)]
    box.slow_gone(86_400.0)
    setattr_in(monkeypatch, sweep_module, "time.time", lambda: box.now[0])    # the sweep's wall clock is the jumping one

    report = box.sweep(budget=None)

    assert report.recorded_gone == ids and not report.budget_exhausted


# ── refused rows cannot starve the rest ─────────────────────────────────────


def test_refused_rows_ahead_of_recordable_ones_do_not_starve_them_over_several_runs(box: Box) -> None:
    refused = [box.dead(pid) for pid in range(10_000, 10_040)]
    wanted = [box.dead(pid) for pid in range(20_000, 20_005)]
    real = box.engine.gone

    def gone(identity: str, *a: Any, **k: Any) -> Any:
        box.now[0] += RTT_S
        if identity in refused:
            box.engine.calls.append(("gone", (identity,)))
            raise _refuse(409, "not_lapsed", "leased")
        return real(identity, *a, **k)

    box.engine.gone = gone  # type: ignore[method-assign]
    offsets = itertools.count(0, 9)

    for _ in range(12):
        box.sweep(budget=Budget(10 * RTT_S, clock=lambda: box.now[0]), start_at=lambda n: next(offsets) % n)

    assert [i for i in wanted if box.engine.bound(i)["gone_at"]] == wanted


def test_the_child_starts_its_sweep_at_a_random_row_under_the_safety_budget(box: Box, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[dict[str, Any]] = []
    real = sweep_module.sweep_host

    def spy(*a: Any, **k: Any) -> Any:
        seen.append(k)
        return real(*a, **k)

    monkeypatch.setattr(sweep_module, "sweep_host", spy)

    child.run_sweep(box.engine, box.procs, box.request())

    assert seen[0]["start_at"] is random.randrange
    assert seen[0]["budget"].seconds == SWEEP_BUDGET_S and SWEEP_BUDGET_S >= 60


# ── rows the engine would refuse are not sent ───────────────────────────────


@pytest.mark.parametrize("scope,lease,reserved_until,sent", [
    ("data", "leased", 2_000.0, False),      # the engine would answer 409 still_reserved
    ("data", "leased", 900.0, True),         # the reservation has passed
    ("data", "unleased", 2_000.0, True),     # the engine does not apply a reservation to an unleased holder
    ("tenant", "leased", 2_000.0, True),     # nor to the tenant credential
])
def test_a_row_still_inside_its_reservation_costs_no_call_when_the_reservation_binds_the_credential(
        box: Box, scope: str, lease: str, reserved_until: float, sent: bool) -> None:
    box.engine.scope = scope  # type: ignore[attr-defined]
    held = box.dead(10_000, lease=lease, reserved_until=reserved_until)

    report = box.sweep()

    assert box.gone_ids() == ([held] if sent else [])
    assert report.skipped_reserved == (0 if sent else 1)


def test_a_delegated_row_still_inside_its_reservation_costs_no_call_and_keeps_its_token_file(box: Box) -> None:
    box.engine.scope = "data"  # type: ignore[attr-defined]
    parent = box.engine.stage(kind="seat", name="alpha", state="unheld")
    held = box.dead(10_000, kind="delegated", parent=parent, reserved_until=2_000.0)
    path = box.token_file(10_000, held, delegated_token_path(box.identity_dir, held))

    report = box.sweep()

    assert box.gone_ids() == [] and report.skipped_reserved == 1
    assert path.exists(), "the file may be the only proof that the row is this machine's: it waits for the verdict"


# ── delegated rows under the same budget ────────────────────────────────────


def test_delegated_rows_skip_the_recorded_ones_stop_at_the_budget_and_keep_the_unsent_token_files(box: Box) -> None:
    parent = box.engine.stage(kind="seat", name="alpha", state="unheld")
    recorded = box.dead(10_000, kind="delegated", parent=parent, gone_at="2026-12-23T09:08:22Z")
    waiting = [box.dead(pid, kind="delegated", parent=parent) for pid in (10_001, 10_002, 10_003)]
    files = {i: box.token_file(box.engine.bound(i)["holder"]["pid"], i, delegated_token_path(box.identity_dir, i))
             for i in [recorded, *waiting]}
    box.slow_gone()

    report = box.sweep(budget=Budget(RTT_S, clock=lambda: box.now[0]))

    assert box.gone_ids() == [waiting[0]] and report.budget_exhausted
    assert not files[recorded].exists() and not files[waiting[0]].exists()
    assert files[waiting[1]].exists() and files[waiting[2]].exists(), "no verdict was sent for them yet"

    box.sweep()

    assert box.gone_ids() == waiting and not files[waiting[1]].exists() and not files[waiting[2]].exists()


def test_a_budget_stop_still_counts_the_rows_after_it_and_cleans_the_recorded_ones(box: Box) -> None:
    first, second = box.dead(10_000), box.dead(10_001)
    recorded = box.dead(10_002, gone_at="2026-12-23T09:08:22Z")
    path = box.token_file(10_002, recorded)
    parent = box.engine.stage(kind="seat", name="alpha", state="unheld")
    delegated = box.dead(10_003, kind="delegated", parent=parent)
    box.slow_gone()

    report = box.sweep(budget=Budget(RTT_S, clock=lambda: box.now[0]))

    assert box.gone_ids() == [first] and report.budget_exhausted
    assert report.already_gone == [recorded] and report.skipped_delegated == 1
    assert report.unrecorded == [second, delegated]
    assert not path.exists()


def test_a_live_row_that_carries_gone_at_is_judged_again(box: Box) -> None:
    """A rebound binding is live under a new holder: an old ``gone_at`` on it says nothing about that holder."""
    live = box.dead(10_000, state="live", gone_at="2026-12-23T09:08:22Z")

    report = box.sweep()

    assert box.gone_ids() == [live] and report.already_gone == []


# ── the child's client ──────────────────────────────────────────────────────


def _child_world(box: Box, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(IdentityClient, "from_config", classmethod(lambda cls, **kw: box.engine))
    monkeypatch.setattr("nexus.identity.holder.Processes", lambda *a, **k: box.procs)


def test_the_child_closes_its_client_once_after_the_last_verdict(box: Box, monkeypatch: pytest.MonkeyPatch) -> None:
    for pid in (10_000, 10_001):
        box.dead(pid)
    parent = box.engine.stage(kind="seat", name="alpha", state="unheld")
    box.dead(10_002, kind="delegated", parent=parent)
    _child_world(box, monkeypatch)

    assert child.sweep_once(box.request()) == 0

    routes = [name for name, _ in box.engine.calls]
    assert routes.count("close") == 1 and routes[-1] == "close" and routes.count("gone") == 3


def test_the_child_closes_its_client_when_the_engine_stops_answering(box: Box, monkeypatch: pytest.MonkeyPatch) -> None:
    def silent(*a: Any, **k: Any) -> Any:
        raise IdentityUnavailableError("timed out")

    box.engine.bindings_by_host = silent  # type: ignore[method-assign]
    _child_world(box, monkeypatch)

    assert child.sweep_once(box.request()) == 0

    assert [name for name, _ in box.engine.calls] == ["close"]


def test_the_child_with_no_engine_to_resolve_ends_quietly(box: Box, monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(cls: type, **kw: Any) -> Any:
        raise IdentityUnavailableError("no engine")

    monkeypatch.setattr(IdentityClient, "from_config", classmethod(refuse))

    assert child.sweep_once(box.request()) == 1


# ── a verdict that is refused or unanswered ─────────────────────────────────


@pytest.mark.parametrize("refusal", [
    _refuse(409, "still_reserved", "reserved"),
    _refuse(409, "not_lapsed", "leased"),
    _refuse(500, "internal", "boom"),
    IdentityUnavailableError("timed out"),
], ids=["still_reserved", "not_lapsed", "failed", "unavailable"])
def test_a_delegated_row_whose_verdict_is_refused_keeps_its_token_file(box: Box, refusal: Exception) -> None:
    parent = box.engine.stage(kind="seat", name="alpha", state="unheld")
    held = box.dead(10_000, kind="delegated", parent=parent)
    path = box.token_file(10_000, held, delegated_token_path(box.identity_dir, held))

    def gone(identity: str, *a: Any, **k: Any) -> Any:
        box.engine.calls.append(("gone", (identity,)))
        raise refusal

    box.engine.gone = gone  # type: ignore[method-assign]

    report = box.sweep()

    assert box.gone_ids() == [held] and report.unrecorded == [held]
    assert path.exists(), "the verdict is still owed, and the file is the proof for it"


def _three_and_a_delegated_one_with_the_second_unanswered(box: Box) -> tuple[list[str], dict[str, Path]]:
    ids = [box.dead(pid) for pid in (10_000, 10_001, 10_002)]
    parent = box.engine.stage(kind="seat", name="alpha", state="unheld")
    ids.append(box.dead(10_003, kind="delegated", parent=parent))
    files = {i: box.token_file(pid, i) for i, pid in zip(ids[:3], (10_000, 10_001, 10_002))}
    files[ids[3]] = box.token_file(10_003, ids[3], delegated_token_path(box.identity_dir, ids[3]))
    real = box.engine.gone

    def gone(identity: str, *a: Any, **k: Any) -> Any:
        if identity == ids[1]:
            box.engine.calls.append(("gone", (identity,)))
            raise IdentityUnavailableError("timed out")
        return real(identity, *a, **k)

    box.engine.gone = gone  # type: ignore[method-assign]
    return ids, files


def test_a_verdict_the_engine_never_answers_ends_the_sending_and_keeps_the_report(box: Box, info_logs: None) -> None:
    ids, files = _three_and_a_delegated_one_with_the_second_unanswered(box)

    with capture_logs() as logs:
        report = box.sweep()

    assert report is not None and report.recorded_gone == ids[:1] and report.unreachable
    assert box.gone_ids() == ids[:2], "nothing is sent to an engine that stopped answering"
    assert report.failed == [ids[1]] and report.unrecorded == ids[1:]
    assert not files[ids[0]].exists(), "what was sent is cleaned up"
    assert all(files[i].exists() for i in ids[1:]), "what was not is kept"
    done = next(e for e in logs if e["event"] == "identity_sweep_done")
    assert done["unreachable"] is True and done["recorded_gone"] == 1


def _only_clean_local_files_removes(box: Box) -> list[Path]:
    """A stale temp file, and the token file of a holder recorded gone before: no verdict is sent for either."""
    recorded = box.dead(20_000, gone_at="2026-12-23T09:08:22Z")
    tmp = box.identity_dir / "crashed-writer.tmp"
    path = box.token_file(20_000, recorded)
    tmp.write_text("half")
    then = time.time() - 2 * sweep_module.TMP_MAX_AGE_S
    os.utime(tmp, (then, then))
    return [tmp, path]


def test_nx_identity_sweep_still_fails_when_a_verdict_goes_unanswered(box: Box) -> None:
    ids, files = _three_and_a_delegated_one_with_the_second_unanswered(box)
    leftovers = _only_clean_local_files_removes(box)

    with pytest.raises(IdentityCommandError, match="the engine is not answering"):
        alive_lines(_cli_env(box), None)

    assert box.gone_ids() == ids[:2] and not files[ids[0]].exists() and files[ids[2]].exists()
    assert not any(p.exists() for p in leftovers), "what needs no engine is cleaned before the command fails"


def _delegated_rows_that_are_never_answered(box: Box) -> tuple[list[str], list[Path]]:
    parent = box.engine.stage(kind="seat", name="alpha", state="unheld")
    ids = [box.dead(pid, kind="delegated", parent=parent) for pid in (10_001, 10_002)]
    files = [box.token_file(pid, i, delegated_token_path(box.identity_dir, i)) for i, pid in zip(ids, (10_001, 10_002))]
    real = box.engine.gone

    def gone(identity: str, *a: Any, **k: Any) -> Any:
        if identity in ids:
            box.engine.calls.append(("gone", (identity,)))
            raise IdentityUnavailableError("timed out")
        return real(identity, *a, **k)

    box.engine.gone = gone  # type: ignore[method-assign]
    return ids, files


def test_a_delegated_verdict_the_engine_never_answers_ends_the_delegated_sending(box: Box) -> None:
    ids, files = _delegated_rows_that_are_never_answered(box)

    report = box.sweep()

    assert box.gone_ids() == ids[:1], "the second one would wait out its own timeout"
    assert report.unreachable == "timed out" and report.unrecorded == ids
    assert all(f.exists() for f in files)


def test_nx_identity_sweep_fails_when_a_delegated_verdict_goes_unanswered(box: Box) -> None:
    main = box.dead(10_000)
    ids, files = _delegated_rows_that_are_never_answered(box)
    leftovers = _only_clean_local_files_removes(box)

    with pytest.raises(IdentityCommandError, match="the engine is not answering .*1 recorded gone before it stopped"):
        alive_lines(_cli_env(box), None)

    assert box.gone_ids() == [main, ids[0]] and all(f.exists() for f in files)
    assert not any(p.exists() for p in leftovers)


# ── what the hook hands the child, and the child's own bounds ───────────────


def _quiet_main(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Make :func:`child.main` safe to run in the test process; returns the alarms it set."""
    alarms: list[int] = []
    monkeypatch.setattr("nexus._hook_runtime._io.configure_hook_logging", lambda: None)
    setattr_in(monkeypatch, child, "signal.alarm", alarms.append, raising=False)   # Windows has no alarm
    return alarms


@pytest.mark.parametrize("started_at,with_token", [(OWN_PID * 1000, True), (None, False)])
def test_the_child_receives_the_request_the_hook_spawned_it_with(
        box: Box, monkeypatch: pytest.MonkeyPatch, info_logs: None, started_at: int | None, with_token: bool) -> None:
    monkeypatch.delenv(child.DISABLE_ENV, raising=False)
    spawned: list[tuple[str, tuple[str, ...]]] = []
    monkeypatch.setattr(work_reap_child, "spawn_detached", lambda module, *args: spawned.append((module, args)) or True)
    token = token_path(box.identity_dir, OWN_PID, OWN_PID * 1000) if with_token else None
    request = child.SweepRequest(identity_dir=box.identity_dir, claude_pid=OWN_PID, started_at=started_at, token_file=token)

    assert child.spawn(request) is True

    (module, args), = spawned
    received: list[child.SweepRequest] = []
    monkeypatch.setattr(child, "sweep_once", lambda r: received.append(r) or 0)
    _quiet_main(monkeypatch)
    with capture_logs() as logs:
        assert child.main(list(args)) == 0
    assert module == child.__name__ and received == [request]
    started = next(e for e in logs if e["event"] == "identity_sweep_started")
    assert (started["claude_pid"], started["pid"]) == (OWN_PID, os.getpid())


def test_the_disable_switch_starts_no_child(box: Box, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(child.DISABLE_ENV, "1")
    spawned: list[str] = []
    monkeypatch.setattr(work_reap_child, "spawn_detached", lambda module, *args: spawned.append(module) or True)

    assert child.spawn(box.request()) is False and spawned == []


def test_the_child_sets_an_alarm_past_its_budget_and_gives_its_requests_their_own_timeout(
        box: Box, monkeypatch: pytest.MonkeyPatch) -> None:
    built: list[dict[str, Any]] = []
    _child_world(box, monkeypatch)
    monkeypatch.setattr(IdentityClient, "from_config", classmethod(lambda cls, **kw: built.append(kw) or box.engine))
    alarms = _quiet_main(monkeypatch)

    assert child.main([str(box.identity_dir), str(OWN_PID), "", ""]) == 0

    assert alarms == [int(SWEEP_BUDGET_S) + child.ALARM_MARGIN_S]
    assert built == [{"timeout": child.REQUEST_TIMEOUT_S}] and child.REQUEST_TIMEOUT_S > 5.0


# ── the child is never silent ───────────────────────────────────────────────


def test_a_detached_child_writes_its_stderr_to_its_crash_log(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NEXUS_CONFIG_DIR", str(tmp_path))
    log = tmp_path / "logs" / "no_such.crash.log"

    assert work_reap_child.spawn_detached("nexus.hooks.no_such_child") is True

    assert wait_until(lambda: log.exists() and "No module named" in log.read_text(errors="replace"), timeout=60)


@pytest.mark.parametrize("starts", [True, False], ids=["started", "refused"])
def test_the_parent_closes_its_handle_on_the_childs_crash_log(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, starts: bool) -> None:
    handle = (tmp_path / "child.crash.log").open("ab")
    monkeypatch.setattr("nexus.logging_setup.open_child_log_or_devnull", lambda *a, **k: handle)
    given: list[Any] = []

    def popen(argv: Any, **k: Any) -> Any:
        given.append((k["stdout"], k["stderr"], handle.closed))
        if not starts:
            raise OSError("no more processes")
        return object()

    setattr_in(monkeypatch, work_reap_child, "subprocess.Popen", popen)

    assert work_reap_child.spawn_detached("nexus.hooks.identity_sweep_child") is starts

    assert given and all(g == (handle, handle, False) for g in given), "the child is given the open file"
    assert handle.closed, "a hook that leaves it open leaks a descriptor"


def test_a_child_that_cannot_be_started_is_logged(box: Box, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(child.DISABLE_ENV, raising=False)
    monkeypatch.setenv("NEXUS_CONFIG_DIR", str(box.identity_dir.parent))

    def refuse(*a: Any, **k: Any) -> Any:
        raise OSError("no more processes")

    setattr_in(monkeypatch, work_reap_child, "subprocess.Popen", refuse)

    with capture_logs() as logs:
        assert child.spawn(box.request()) is False

    failed = next(e for e in logs if e["event"] == "detached_child_spawn_failed")
    assert failed["module"] == child.__name__ and "no more processes" in failed["error"]


def _raising(exc: Exception) -> Any:
    def call(*a: Any, **k: Any) -> Any:
        raise exc
    return call


def _lock_cannot_be_written(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("nexus._winsec.open_private", _raising(PermissionError("read-only")))


@pytest.mark.parametrize("how,event", [
    ("ok", "identity_sweep_done"),
    ("listing", "identity_sweep_failed"),
    ("forbidden", "identity_sweep_stopped"),
    ("gone failed", "identity_sweep_gone_failed"),
    ("gone unanswered", "identity_sweep_gone_unanswered"),
    ("delegated failed", "delegated_sweep_row_failed"),
    ("delegated unanswered", "delegated_sweep_row_failed"),
    ("no engine", "identity_sweep_failed"),
    ("held", "identity_sweep_skipped"),
    ("no lock", "identity_sweep_lock_unavailable"),
])
def test_every_sweep_line_names_the_caller_and_its_own_process(
        box: Box, monkeypatch: pytest.MonkeyPatch, info_logs: None, how: str, event: str) -> None:
    box.dead(10_000)
    _child_world(box, monkeypatch)
    failure = IdentityUnavailableError("down") if how.endswith("unanswered") else _refuse(500, "internal", "boom")
    if how.startswith("delegated"):
        box.engine.records.clear()
        parent = box.engine.stage(kind="seat", name="alpha", state="unheld")
        box.dead(10_001, kind="delegated", parent=parent)
    if how == "listing":
        box.engine.bindings_by_host = _raising(IdentityUnavailableError("down"))  # type: ignore[method-assign]
    if how == "forbidden":
        box.engine.gone = _raising(_refuse(403, "forbidden", "no"))  # type: ignore[method-assign]
    if how.startswith(("gone", "delegated")):
        box.engine.gone = _raising(failure)  # type: ignore[method-assign]
    if how == "no engine":
        monkeypatch.setattr(IdentityClient, "from_config", classmethod(_raising(IdentityUnavailableError("none"))))
    if how == "held":
        box.identity_dir.mkdir(parents=True)
        (box.identity_dir / child.LOCK_NAME).write_text(str(os.getpid()), encoding="utf-8")
    if how == "no lock":
        _lock_cannot_be_written(monkeypatch)

    with capture_logs() as logs:
        child.sweep_once(box.request())

    assert event in [e["event"] for e in logs], logs
    unnamed = [e["event"] for e in logs if (e.get("claude_pid"), e.get("pid")) != (OWN_PID, os.getpid())]
    assert unnamed == [], logs


# ── one sweep at a time ─────────────────────────────────────────────────────


def test_a_second_child_exits_at_once_while_the_first_one_sweeps(
        box: Box, monkeypatch: pytest.MonkeyPatch, info_logs: None) -> None:
    box.dead(10_000)
    _child_world(box, monkeypatch)
    built: list[int] = []
    monkeypatch.setattr(IdentityClient, "from_config", classmethod(lambda cls, **kw: built.append(1) or box.engine))
    inside, release = threading.Event(), threading.Event()
    real = box.engine.gone

    def gone(*a: Any, **k: Any) -> Any:
        inside.set()
        release.wait(30)
        return real(*a, **k)

    box.engine.gone = gone  # type: ignore[method-assign]
    first = threading.Thread(target=child.sweep_once, args=(box.request(),))
    first.start()
    try:
        assert inside.wait(30)
        with capture_logs() as logs:
            assert child.sweep_once(box.request()) == 0
    finally:
        release.set()
        first.join(30)

    skipped = next(e for e in logs if e["event"] == "identity_sweep_skipped")
    assert (skipped["holder_pid"], skipped["claude_pid"], skipped["pid"]) == (os.getpid(), OWN_PID, os.getpid())
    assert len(built) == 1 and len(box.gone_ids()) == 1
    assert not (box.identity_dir / child.LOCK_NAME).exists(), "the first one released its lock"


#: past every platform's maximum pid: no such process
_NO_PID = 90_000_001
#: this test's own pid, named rather than written into the parameters: xdist workers must collect the same ids
_ALIVE = "this process"


@pytest.mark.parametrize("holder,age_s,runs", [
    (_ALIVE, 0, False),             # a sweep that is running
    (_ALIVE, 150, False),           # still inside the alarm horizon (210 s)
    (_ALIVE, 300, True),            # older than any sweep can live: the pid was given to another process
    (_NO_PID, 0, True),             # a sweep that was killed
    (None, 0, False),               # created, its pid not written yet
    (None, 300, True),              # killed before it wrote one: an empty file does not hold for ever
])
def test_a_lock_holds_only_while_its_sweep_can_still_be_running(
        box: Box, monkeypatch: pytest.MonkeyPatch, holder: int | str | None, age_s: int, runs: bool) -> None:
    holder = os.getpid() if holder == _ALIVE else holder
    box.dead(10_000)
    _child_world(box, monkeypatch)
    lock = box.identity_dir / child.LOCK_NAME
    lock.parent.mkdir(parents=True)
    lock.write_text("" if holder is None else str(holder))
    then = time.time() - age_s
    os.utime(lock, (then, then))

    assert child.sweep_once(box.request()) == 0

    assert bool(box.gone_ids()) is runs and lock.exists() is (not runs)


@pytest.mark.parametrize("replacement", [b"12345", b"\xff\xfe"], ids=["another pid", "not text"])
def test_releasing_leaves_a_lock_another_sweep_holds(
        box: Box, monkeypatch: pytest.MonkeyPatch, replacement: bytes) -> None:
    """A sweep that outlived the horizon had its lock replaced: it must not remove the replacement."""
    _child_world(box, monkeypatch)
    lock = box.identity_dir / child.LOCK_NAME
    monkeypatch.setattr(child, "run_sweep", lambda *a, **k: lock.write_bytes(replacement))

    assert child.sweep_once(box.request()) == 0

    assert lock.read_bytes() == replacement


def test_a_lock_that_cannot_be_written_still_sweeps(box: Box, monkeypatch: pytest.MonkeyPatch) -> None:
    box.dead(10_000)
    _child_world(box, monkeypatch)
    _lock_cannot_be_written(monkeypatch)

    assert child.sweep_once(box.request()) == 0

    assert len(box.gone_ids()) == 1


@pytest.mark.parametrize("age_s,runs", [(0, False), (300, True)], ids=["young", "old"])
def test_a_lock_that_is_not_text_is_judged_by_its_age(
        box: Box, monkeypatch: pytest.MonkeyPatch, age_s: int, runs: bool) -> None:
    box.dead(10_000)
    _child_world(box, monkeypatch)
    lock = box.identity_dir / child.LOCK_NAME
    lock.parent.mkdir(parents=True)
    lock.write_bytes(b"\xff\xfe\x00 not a pid")
    then = time.time() - age_s
    os.utime(lock, (then, then))

    assert child.sweep_once(box.request()) == 0

    assert bool(box.gone_ids()) is runs and lock.exists() is (not runs)


def test_a_sweep_that_fails_releases_its_lock(box: Box, monkeypatch: pytest.MonkeyPatch) -> None:
    _child_world(box, monkeypatch)

    def broken(*a: Any, **k: Any) -> Any:
        raise KeyboardInterrupt

    monkeypatch.setattr(child, "run_sweep", broken)

    with pytest.raises(KeyboardInterrupt):
        child.sweep_once(box.request())

    assert not (box.identity_dir / child.LOCK_NAME).exists()


# ── nx identity sweep ───────────────────────────────────────────────────────


@pytest.mark.parametrize("listed", [True, False], ids=["engine lists recorded-gone rows", "engine leaves them out"])
def test_nx_identity_sweep_deletes_the_token_files_of_holders_already_recorded_gone(box: Box, listed: bool) -> None:
    recorded = box.dead(10_000, gone_at="2026-12-23T09:08:22Z")
    path = box.token_file(10_000, recorded)
    if not listed:
        box.engine.bindings_by_host = lambda *a, **k: []  # type: ignore[method-assign]
    alive_lines(_cli_env(box), None)

    assert not path.exists() and box.gone_ids() == []


def _cli_env(box: Box) -> IdentityEnv:
    return IdentityEnv(client=box.engine, procs=box.procs, identity_dir=box.identity_dir, environ={},
                       caller=lambda: CallerFacts(claude_pid=0, ancestors=()), clock=lambda: 1_000.0,
                       client_version="9.9.9-test", command_name=lambda pid: "claude")


# ── the hook does not wait ──────────────────────────────────────────────────


class _Engine(ThreadingHTTPServer):
    """``GET /v1/identity/bindings`` and ``POST /v1/identity/<id>/gone`` for the real child. No verdict is answered
    until :attr:`release` is set."""

    daemon_threads = True

    def __init__(self, rows: list[dict[str, Any]]) -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self.rows = rows
        self.release = threading.Event()
        self.recorded: list[str] = []
        self.all_recorded = threading.Event()


class _Handler(BaseHTTPRequestHandler):
    server: _Engine

    def log_message(self, *args: Any) -> None:
        pass

    def _answer(self, body: dict[str, Any]) -> None:
        data = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:  # noqa: N802 — http.server's name
        host = parse_qs(urlsplit(self.path).query).get("host", [""])[0]
        self._answer({"bindings": [r for r in self.server.rows if r["holder"]["host"] == host]})

    def do_POST(self) -> None:  # noqa: N802
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self.server.release.wait(60)
        self.server.recorded.append(urlsplit(self.path).path.split("/")[-2])
        self._answer({"recorded": True})
        if len(self.server.recorded) == len(self.server.rows):
            self.server.all_recorded.set()


def test_session_start_returns_without_waiting_and_the_detached_child_records_the_verdicts(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from nexus import hooks  # noqa: PLC0415

    config = tmp_path / "config"
    claude = tmp_path / "claude"
    for name in ("NX_SESSION_ID", "NX_IDENTITY_TOKEN", "NX_IDENTITY_BIND", "NX_SEAT", child.DISABLE_ENV):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("NEXUS_CONFIG_DIR", str(config))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(claude))
    host = this_host()
    # pids past every platform's maximum: the real child's real process probe finds them not running
    rows = [{"id": f"i{n}", "kind": "ephemeral", "state": "lapsed", "generation": 1,
             "holder": {"host": host, "pid": n, "started_at": n * 1000, "proc_start": T0}}
            for n in (90_000_001, 90_000_002, 90_000_003)]
    server = _Engine(rows)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("NX_SERVICE_URL", f"http://127.0.0.1:{server.server_address[1]}")
    monkeypatch.setenv("NX_SERVICE_TOKEN", "test-bearer")
    # the hook's own bind runs here, against the fake; the child is a real process and resolves the server above
    bound = FakeEngine()
    procs = FakeProcesses(claude / "sessions", host=host)
    procs.start(OWN_PID, T0, session_id="sid-500", started_at=500_000)
    monkeypatch.setattr(IdentityClient, "from_config", classmethod(lambda cls, **kw: bound))
    monkeypatch.setattr("nexus.hooks.identity_bind.Processes", lambda *a, **k: procs)
    monkeypatch.setattr("nexus.session.find_immediate_claude_pid", lambda *a, **k: OWN_PID)
    monkeypatch.setattr("nexus.session._command_name_of", lambda pid: "claude")
    monkeypatch.setattr(hooks, "_write_t1_handoff_markers", lambda sid, fields=None: None)
    monkeypatch.setattr(hooks, "_write_tuple_watch_session_marker", lambda sid: None)
    monkeypatch.setattr(hooks, "_stale_mcp_host_warning", lambda: "")
    monkeypatch.setattr(hooks, "_mailbox_arm_block", lambda sid, bound=True: "")
    try:
        text = hooks.session_start(claude_session_id="sid-500", source="clear")

        assert "Nexus ready (session: sid-500)." in text
        assert server.recorded == [], "the hook returned while every verdict was still unanswered"
        assert bound.ids_called("gone") == [], "the hook sends no verdict of its own"
        server.release.set()
        assert server.all_recorded.wait(60), f"the detached child recorded only {server.recorded}"
        assert sorted(server.recorded) == ["i90000001", "i90000002", "i90000003"]
        assert (config / "logs" / "identity_sweep.crash.log").exists(), "the child's streams have a file"
        log = config / "logs" / "hook.log"
        assert wait_until(lambda: log.exists() and "identity_sweep_done" in log.read_text(errors="replace"), timeout=60)
    finally:
        server.release.set()
        server.shutdown()
        server.server_close()
