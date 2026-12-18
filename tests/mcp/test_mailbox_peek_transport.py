# SPDX-License-Identifier: AGPL-3.0-or-later
"""RDR-268 Step 5 and Step 6 (nexus-c6t9v.1.11, nexus-c6t9v.1.13): ``mailbox_peek`` through its real read path.

``test_mailbox_peek.py`` stands in for the whole world (``mp.Deps``). These tests do not: ``mp.default_deps()`` is the
production wiring, so the capability probe, the identity token and the engine read are the real ones, and the engine is
either a real HTTP server on 127.0.0.1 port 0 in a thread (the deadline tests) or a socket tripwire that records every
connect and refuses it (the no-token tests).

* .1.11: a 502 with the client's gateway retry, a read that is accepted and never answered, and one that stalls after
  its headers, each return the fixed notice inside :data:`mail_peek.READ_DEADLINE_S` and leave the mail pending.
* .1.13: a lapsed lease, a token past its expiry by the lease's own clock and a token file past its expiry each return
  the fixed notice with zero connects, as does a process with no token at all.
"""
from __future__ import annotations

import json
import socket
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from nexus.db.t2 import _refreshable_client
from nexus.identity import token_contract, token_header
from nexus.identity.bind_client import IdentityApiError, IdentityUnavailableError
from nexus.identity.token_file import TokenFile, write_token_file
from nexus.mcp import mail_peek as mp
from nexus.mcp.identity_lease import IdentityLease, ProcessSession
from tests.identity.fake_engine import FakeEngine as FakeIdentityEngine
from tests.identity.fakes import HOST, FakeProcesses

REF = "a" * 64
T0 = "2026-11-17T08:00:00Z"
#: What the peek may spend beyond its deadline on thread start and the join.
MARGIN_S = 0.6
#: The deadline the hang tests run under: short, so a failing test costs seconds. The assertions read the module's constant.
TEST_DEADLINE_S = 0.6
#: A hang the fake lets go of at teardown; this cap only keeps a forgotten release from outliving the run.
HANG_CAP_S = 30.0
#: A fixed epoch far ahead of the process's real clock (year 2096): the real clock reads a token minted at this instant as
#: live, so only the lease's own clock, stepped past the token's life, expires it.
LEASE_EPOCH = 4_000_000_000.0


def reference() -> dict[str, Any]:
    return {"id": REF, "created_at": "2026-12-15T10:00:00.000001Z", "from": "i12", "sender_session": None}


def context(result: str) -> str:
    if result == "":
        return ""
    return json.loads(result)["hookSpecificOutput"]["additionalContext"]


@pytest.fixture(autouse=True)
def _fresh_state() -> Iterator[None]:
    mp.reset_for_tests()
    token_header.reset_for_tests()
    yield
    token_header.set_lease_owner(False)
    token_header.reset_for_tests()
    mp.reset_for_tests()


# ── a real engine, in a thread, on port 0 ───────────────────────────────────────────────────────────────────────────────


@dataclass
class FakeEngine:
    """Answers ``GET /version`` and ``POST /v1/tuples/mailbox_peek``. *peek_modes* is consumed one mode per read and the last
    mode repeats: ``ok``, ``502``, ``hang`` (the request is read, nothing is answered) or ``headers_then_stall`` (a status line
    and headers, then silence). Every request is recorded; ``release`` ends every hang."""

    peek_modes: list[str] = field(default_factory=lambda: ["ok"])
    version_mode: str = "ok"
    requests: list[tuple[str, str]] = field(default_factory=list)
    release: threading.Event = field(default_factory=threading.Event)
    lock: threading.Lock = field(default_factory=threading.Lock)
    url: str = ""

    def peeks(self) -> int:
        return sum(1 for _, path in self.requests if path == "/v1/tuples/mailbox_peek")

    def claims(self) -> list[tuple[str, str]]:
        """Any request that is not the probe or the owner-only listing: a claim, an ack, a send."""
        return [r for r in self.requests if r[1] not in ("/version", "/v1/tuples/mailbox_peek")]

    def _next_peek_mode(self) -> str:
        with self.lock:
            return self.peek_modes.pop(0) if len(self.peek_modes) > 1 else self.peek_modes[0]

    def handler(self) -> type[BaseHTTPRequestHandler]:
        engine = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - the base class names it
                pass

            def _answer(self, status: int, body: dict[str, Any]) -> None:
                raw = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def _serve(self, mode: str, ok: dict[str, Any]) -> None:
                if mode == "ok":
                    self._answer(200, ok)
                elif mode == "502":
                    self._answer(502, {"error": "bad gateway"})
                elif mode == "headers_then_stall":
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", "200")
                    self.end_headers()
                    engine.release.wait(HANG_CAP_S)
                else:                                              # hang: the request was read, nothing comes back
                    engine.release.wait(HANG_CAP_S)

            def do_GET(self) -> None:  # noqa: N802
                with engine.lock:
                    engine.requests.append(("GET", self.path))
                self._serve(engine.version_mode, {"mailbox_peek_supported": True})

            def do_POST(self) -> None:  # noqa: N802
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                with engine.lock:
                    engine.requests.append(("POST", self.path))
                if self.path == "/v1/tuples/mailbox_peek":
                    self._serve(engine._next_peek_mode(), {"messages": [reference()]})
                else:
                    self._answer(200, {})

        return Handler


@pytest.fixture
def engine(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeEngine]:
    """The fake engine, with the product's own endpoint configuration (``NX_SERVICE_URL``) pointed at it, a live identity
    token on the process, and the deadline shortened to :data:`TEST_DEADLINE_S`."""
    fake = FakeEngine()

    class Server(ThreadingHTTPServer):
        daemon_threads = True

    server = Server(("127.0.0.1", 0), fake.handler())
    fake.url = f"http://127.0.0.1:{server.server_address[1]}"
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    monkeypatch.setenv("NX_SERVICE_URL", fake.url)
    monkeypatch.setenv("NX_SERVICE_TOKEN", "test-service-token")
    monkeypatch.setattr(mp, "READ_DEADLINE_S", TEST_DEADLINE_S)
    live = TokenFile(identity="i12", generation=1, token="tok-live", expires_at=None, session_id=None, pid=1,
                     started_at=1, proc_start=None)
    token_header.set_lease_owner(True, process_record=lambda: live)
    try:
        yield fake
    finally:
        fake.release.set()
        server.shutdown()
        server.server_close()
        thread.join(5.0)


def peek_timed() -> tuple[str, float]:
    started = time.monotonic()
    result = mp.peek(mp.default_deps())
    return result, time.monotonic() - started


def assert_within_the_deadline(elapsed: float, *, waited: bool) -> None:
    assert elapsed < mp.READ_DEADLINE_S + MARGIN_S, f"peek took {elapsed:.2f}s against a {mp.READ_DEADLINE_S}s deadline"
    if waited:
        assert elapsed >= mp.READ_DEADLINE_S * 0.8, f"returned in {elapsed:.2f}s: the hang was never reached"


def assert_the_mail_is_still_pending(engine: FakeEngine) -> None:
    """Nothing was claimed or acknowledged, and a healthy engine hands the same reference over on the next peek."""
    assert engine.claims() == [], "a claim or an ack reached the engine"
    engine.release.set()
    engine.peek_modes = ["ok"]
    engine.version_mode = "ok"
    assert mp.REFERENCE_PREFIX + REF in context(mp.peek(mp.default_deps()))


# ── nexus-c6t9v.1.11: the engine read has a deadline ────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("schedule", [None, (0.05, 0.05)], ids=["production_backoff", "retries_run"])
def test_a_502_with_the_gateway_retry_returns_the_notice_inside_the_deadline(
        engine: FakeEngine, monkeypatch: pytest.MonkeyPatch, schedule: tuple[float, ...] | None) -> None:
    """With the production schedule (2 s first) the client refuses a retry that would pass the deadline; with a short one
    the retries run, and the engine counts them."""
    engine.peek_modes = ["502"]
    if schedule is not None:
        monkeypatch.setattr(_refreshable_client, "_GATEWAY_RETRY_SLEEPS", schedule)
    result, elapsed = peek_timed()
    assert context(result) == mp.NOTICE_UNCHECKED
    assert_within_the_deadline(elapsed, waited=False)
    if schedule is not None:
        assert engine.peeks() == len(schedule) + 1, "the gateway retry did not run"
    else:
        assert engine.peeks() == 1
    assert_the_mail_is_still_pending(engine)


def test_a_502_whose_retry_then_hangs_still_returns_at_the_deadline(
        engine: FakeEngine, monkeypatch: pytest.MonkeyPatch) -> None:
    """268-research-21: the attempt after a backoff sleep carried the full 30 s client timeout and outlived the hook."""
    engine.peek_modes = ["502", "hang"]
    monkeypatch.setattr(_refreshable_client, "_GATEWAY_RETRY_SLEEPS", (0.05, 0.05))
    result, elapsed = peek_timed()
    assert context(result) == mp.NOTICE_UNCHECKED
    assert_within_the_deadline(elapsed, waited=True)
    assert engine.peeks() >= 2, "the retry that hangs was never sent"
    assert_the_mail_is_still_pending(engine)


@pytest.mark.parametrize("mode", ["hang", "headers_then_stall"])
def test_a_read_the_engine_accepts_and_never_answers_returns_the_notice_at_the_deadline(
        engine: FakeEngine, mode: str) -> None:
    engine.peek_modes = [mode]
    result, elapsed = peek_timed()
    assert context(result) == mp.NOTICE_UNCHECKED
    assert_within_the_deadline(elapsed, waited=True)
    assert engine.peeks() >= 1
    assert_the_mail_is_still_pending(engine)


def test_a_capability_probe_the_engine_never_answers_is_bounded_by_the_same_deadline(engine: FakeEngine) -> None:
    engine.version_mode = "hang"
    result, elapsed = peek_timed()
    assert context(result) == mp.NOTICE_UNCHECKED
    assert_within_the_deadline(elapsed, waited=True)
    assert engine.peeks() == 0, "the read went out behind a probe that never answered"
    assert_the_mail_is_still_pending(engine)


# ── nexus-c6t9v.1.13: no usable token, no network call ──────────────────────────────────────────────────────────────────


class Tripwire:
    """Every connect the process attempts, recorded and refused. ``socket.socket.connect`` is the one door under urllib (the
    capability probe), httpx (the engine read) and the identity client (the sender lookup)."""

    def __init__(self) -> None:
        self.connects: list[Any] = []

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        def refuse(sock: socket.socket, address: Any, *args: Any) -> None:
            self.connects.append(address)
            raise AssertionError(f"a network call was made to {address!r}")

        monkeypatch.setattr(socket.socket, "connect", refuse)
        monkeypatch.setattr(socket.socket, "connect_ex", lambda sock, address: self.connects.append(address) or 111)


@pytest.fixture
def tripwire(monkeypatch: pytest.MonkeyPatch) -> Tripwire:
    """A configured, resolvable engine address (so a call made before the token check would try it) behind a transport that
    fails on any connect."""
    monkeypatch.setenv("NX_SERVICE_URL", "http://127.0.0.1:9")
    monkeypatch.setenv("NX_SERVICE_TOKEN", "test-service-token")
    monkeypatch.setenv("NX_MCP_HOST", "codex")               # no Claude ancestor to find a token file through
    monkeypatch.delenv("NX_IDENTITY_TOKEN", raising=False)
    wire = Tripwire()
    wire.install(monkeypatch)
    return wire


def assert_notice_and_no_call(wire: Tripwire) -> None:
    result = mp.peek(mp.default_deps())
    assert context(result) == mp.NOTICE_UNCHECKED
    assert "tok-" not in result and mp.REFERENCE_PREFIX not in result, "the notice carries a token or a reference"
    assert wire.connects == [], f"the transport was called: {wire.connects}"
    assert mp._STATE.failures == 0, "no token is not an engine failure"


@dataclass
class Clock:
    now: float = LEASE_EPOCH


def process_lease(tmp_path: Path, clock: Clock, engine: FakeIdentityEngine, procs: FakeProcesses) -> IdentityLease:
    procs.start(4001, T0, registry=False)
    facts = ProcessSession(session_id="16303603-01a6-4d9b-81ca-984bdd1d350a", name="codex-test", host=HOST, pid=4001,
                           started_at=4_001_000, proc_start=T0)
    return IdentityLease(client_factory=lambda: engine, config_dir=tmp_path / "config", process_session=facts, procs=procs,
                         clock=lambda: clock.now, client_version="1", sleep=lambda s: None)


def lease_that_cannot_recover(tmp_path: Path, clock: Clock, *, refuse_refresh: bool) -> IdentityLease:
    """A bound process lease whose token has lapsed and whose engine will not start the identity again (so the heartbeat's own
    recovery leaves it lapsed), installed as the token header's record provider."""
    engine = FakeIdentityEngine(now=lambda: clock.now)
    lease = process_lease(tmp_path, clock, engine, FakeProcesses(tmp_path / "sessions"))
    lease.tick()
    assert lease.bound and lease.token, "the lease did not bind"
    real = engine.bind

    def bind(identity: str, event: str, generation: int, evidence: Any = None, **kwargs: Any) -> Any:
        if event == "refresh" and refuse_refresh:
            raise IdentityApiError(403, token_contract.TOKEN_REQUIRED_CODE, "a live identity token is required", {})
        if event == "start":
            raise IdentityUnavailableError("connection refused")
        return real(identity, event, generation, evidence, **kwargs)

    engine.bind = bind  # type: ignore[method-assign]
    token_header.set_lease_owner(True, process_record=lease.process_record)
    return lease


def test_a_live_lease_is_read_as_a_token_so_the_lapse_tests_are_not_vacuous(tmp_path: Path, tripwire: Tripwire) -> None:
    """Control: the same lease, not lapsed, gives the process a token and the peek goes to the transport."""
    clock = Clock()
    lease = lease_that_cannot_recover(tmp_path, clock, refuse_refresh=False)
    assert token_header.verified_current() is not None
    mp.peek(mp.default_deps())
    assert tripwire.connects, "the tripwire did not see the capability probe of a peek that has a token"
    assert lease.bound


def test_a_lease_whose_refresh_the_engine_refused_has_lapsed_and_the_peek_says_so_with_no_call(
        tmp_path: Path, tripwire: Tripwire) -> None:
    clock = Clock()
    lease = lease_that_cannot_recover(tmp_path, clock, refuse_refresh=True)
    clock.now += 3500                                          # the token is still usable, and due for a refresh
    lease.tick()
    assert lease._token_lapsed and not lease.bound            # noqa: SLF001 -- the honest way in: a 403 on the refresh
    assert token_header.verified_current() is None
    assert_notice_and_no_call(tripwire)


def test_a_token_past_its_expiry_by_the_lease_clock_says_so_with_no_call(tmp_path: Path, tripwire: Tripwire) -> None:
    """268-research-21/22: the lease's own wall clock passed the token's expiry; the lease lapses at once, with no refresh."""
    clock = Clock()
    lease = lease_that_cannot_recover(tmp_path, clock, refuse_refresh=False)
    assert token_contract.usable(lease.token, lease.token_expires_at, now=clock.now)
    clock.now += token_contract.REFRESH_BELOW_S + 4000        # a sleep: the lease clock moves, the engine is not asked
    lease.tick()
    assert lease._token_lapsed and not lease.bound            # noqa: SLF001
    assert not token_contract.usable(lease.token, lease.token_expires_at, now=clock.now)
    assert_notice_and_no_call(tripwire)


def test_a_token_file_past_its_recorded_expiry_says_so_with_no_call(
        tmp_path: Path, tripwire: Tripwire, monkeypatch: pytest.MonkeyPatch) -> None:
    """The Claude side and a delegated child read a token file; a token it records as expired is never sent."""
    path = tmp_path / "child.token"
    write_token_file(path, TokenFile(identity="i12", generation=1, token="tok-old", expires_at=5_000.0, session_id=None,
                                     pid=1, started_at=1, proc_start=None))
    monkeypatch.setenv("NX_IDENTITY_TOKEN", str(path))
    assert token_header.verified_current() is None
    assert_notice_and_no_call(tripwire)


def test_a_process_with_no_identity_token_says_so_with_no_call(tripwire: Tripwire) -> None:
    assert token_header.verified_current() is None
    assert_notice_and_no_call(tripwire)


def test_no_usable_token_reaches_none_of_the_seams_the_peek_reads_from() -> None:
    """Every part the peek reads from the world fails the test on any call: the probe, the read and the identity lookup."""
    calls: list[str] = []

    def boom(name: str):
        def fail(*args: Any, **kwargs: Any) -> Any:
            calls.append(name)
            raise AssertionError(f"{name} was called with no usable token")
        return fail

    deps = mp.Deps(scope=lambda: "thread:t1", token=lambda: None, capability=boom("capability"), read=boom("read"),
                   identity_of=boom("identity_of"))
    assert context(mp.peek(deps)) == mp.NOTICE_UNCHECKED
    assert calls == []
    assert mp._STATE.failures == 0
