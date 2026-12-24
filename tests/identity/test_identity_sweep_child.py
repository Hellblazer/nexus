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
import random
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest

from nexus.hooks import identity_sweep_child as child
from nexus.identity import sweep as sweep_module
from nexus.identity.bind_client import IdentityClient, IdentityUnavailableError
from nexus.identity.delegated import delegated_token_path
from nexus.identity.holder import this_host
from nexus.identity.ops import CallerFacts, IdentityEnv, alive_lines
from nexus.identity.sweep import SWEEP_BUDGET_S, Budget
from nexus.identity.token_file import TokenFile, token_path, write_token_file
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
        self.engine = FakeEngine()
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


# ── nx identity sweep ───────────────────────────────────────────────────────


@pytest.mark.parametrize("listed", [True, False], ids=["engine lists recorded-gone rows", "engine leaves them out"])
def test_nx_identity_sweep_deletes_the_token_files_of_holders_already_recorded_gone(box: Box, listed: bool) -> None:
    recorded = box.dead(10_000, gone_at="2026-12-23T09:08:22Z")
    path = box.token_file(10_000, recorded)
    if not listed:
        box.engine.bindings_by_host = lambda *a, **k: []  # type: ignore[method-assign]
    env = IdentityEnv(client=box.engine, procs=box.procs, identity_dir=box.identity_dir, environ={},
                      caller=lambda: CallerFacts(claude_pid=0, ancestors=()), clock=lambda: 1_000.0,
                      client_version="9.9.9-test", command_name=lambda pid: "claude")

    alive_lines(env, None)

    assert not path.exists() and box.gone_ids() == []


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
    finally:
        server.release.set()
        server.shutdown()
        server.server_close()
