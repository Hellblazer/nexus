# SPDX-License-Identifier: AGPL-3.0-or-later
"""RDR-268 Step 5 and Step 6 (nexus-c6t9v.1.11, nexus-c6t9v.1.13): ``mailbox_peek`` through its real read path.

``test_mailbox_peek.py`` stands in for the whole world (``mp.Deps``). These tests do not: ``mp.default_deps()`` is the
production wiring, so the capability probe, the identity token and the engine read are the real ones, and the engine is
either a real HTTP server on 127.0.0.1 port 0 in a thread (the deadline tests) or a connection tripwire that records every
connection the code opens and refuses it (the no-token tests).

* .1.11: a 502 with the client's gateway retry, a read that is accepted and never answered, and one that stalls after
  its headers, each return the fixed notice inside :data:`mail_peek.READ_DEADLINE_S` and leave the mail pending.
* .1.13: a lapsed lease, a token past its expiry by the lease's own clock and a token file past its expiry each return
  the fixed notice with zero connects, as does a process with no token at all.
"""
from __future__ import annotations

import json
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import httpx
import pytest

from nexus.db.data_token import mint_deadline
from nexus.db.gateway_backoff import retry_past_deadline
from nexus.db.t2 import _refreshable_client
from nexus.db.t2.http_tuple_store import HttpTupleStore
from nexus.identity import token_contract, token_header
from nexus.identity.bind_client import IdentityApiError, IdentityUnavailableError
from nexus.identity.token_file import TokenFile, write_token_file
from nexus.mcp import mail_peek as mp
from nexus.mcp.identity_lease import IdentityLease, ProcessSession
from tests.identity.fake_engine import FakeEngine as FakeIdentityEngine
from tests._module_seam import setattr_in
from tests.identity.fakes import HOST, FakeProcesses

REF = "a" * 64
T0 = "2026-11-17T08:00:00Z"
#: What the peek may spend beyond its deadline on thread start and the join.
MARGIN_S = 0.25
#: The deadline the hang tests run under: short, so a failing test costs seconds. The assertions read the module's constant.
TEST_DEADLINE_S = 0.6
#: The deadline of a healthy peek that only sets a test up or checks what it left: no assertion times it, so a slow moment on a
#: loaded runner must not fail it (CI 50583566225: the setup read took longer than 0.6 s).
HEALTHY_DEADLINE_S = 20.0
#: The attempt timeout where a hung attempt is followed by a healthy re-send under the same timeout: the hang costs this long,
#: and the re-send has this long to answer, so it is not the 0.3 s of the rows that send no second attempt.
RESEND_ATTEMPT_S = 1.5
#: What the transport alone (no peek join) may spend past the deadline, and how long after a peek returned its abandoned
#: worker may still run: the transport clamps each attempt to the deadline and the client does not re-send a read that
#: timed out past it, so the worker ends with the peek. Loose enough for a loaded xdist worker, below a second 0.6 s attempt
#: (0.6 + 0.45 = 1.05 s against a doubled read's 1.2 s), so a re-send still fails.
TRANSPORT_MARGIN_S = 0.45
WORKER_SLACK_S = TRANSPORT_MARGIN_S
#: The transport timeout the thread-join tests hand the read and the probe: far past the deadline, so only the join holds it.
LONG_TRANSPORT_S = 8.0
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
    bodies: list[dict[str, Any]] = field(default_factory=list)       # the JSON body of each mailbox_peek request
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
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                with engine.lock:
                    engine.requests.append(("POST", self.path))
                    if self.path == "/v1/tuples/mailbox_peek":
                        engine.bodies.append(json.loads(raw or b"{}"))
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


@pytest.fixture
def workers(monkeypatch: pytest.MonkeyPatch) -> list[threading.Thread]:
    """The threads ``mail_peek._bounded`` starts, in start order: the abandoned worker of a peek that returned at its
    deadline. ``mail_peek`` alone sees a ``Thread`` that records itself (``tests/_module_seam.py``)."""
    started: list[threading.Thread] = []

    class RecordingThread(threading.Thread):
        def start(self) -> None:
            started.append(self)
            super().start()

    setattr_in(monkeypatch, mp, "threading.Thread", RecordingThread)
    return started


def peek_timed() -> tuple[str, float]:
    assert mp.READ_DEADLINE_S == TEST_DEADLINE_S, "a healthy peek's long deadline is still set: the timing below would prove nothing"
    started = time.monotonic()
    result = mp.peek(mp.default_deps())
    return result, time.monotonic() - started


def healthy_peek() -> str:
    """A peek of an engine that answers, under :data:`HEALTHY_DEADLINE_S`; returns its context. The short deadline is back when
    it returns, so the timed peek of the same test runs under :data:`TEST_DEADLINE_S`."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(mp, "READ_DEADLINE_S", HEALTHY_DEADLINE_S)
        return context(mp.peek(mp.default_deps()))


def assert_within_the_deadline(elapsed: float, *, waited: bool) -> None:
    assert elapsed < mp.READ_DEADLINE_S + MARGIN_S, f"peek took {elapsed:.2f}s against a {mp.READ_DEADLINE_S}s deadline"
    if waited:
        assert elapsed >= mp.READ_DEADLINE_S * 0.8, f"returned in {elapsed:.2f}s: the hang was never reached"


def assert_the_worker_ended(workers: list[threading.Thread]) -> None:
    """The transport's own deadline ended the abandoned worker: it is not left on a hung socket or a retry."""
    assert workers, "the peek started no worker: the read never went out"
    for worker in workers:
        worker.join(WORKER_SLACK_S)
        assert not worker.is_alive(), f"the abandoned worker was still running {WORKER_SLACK_S}s after the peek returned"


def prime(engine: FakeEngine) -> dict[str, Any]:
    """One healthy peek, so the thread has a cursor; returns the ``since`` the next read must still carry."""
    assert mp.REFERENCE_PREFIX + REF in healthy_peek()
    cursor = mp._STATE.cursors[mp._scope()]
    return {"since": {"created_at": cursor[0], "id": cursor[1]}}


def assert_the_mail_is_still_pending(engine: FakeEngine, since: dict[str, Any]) -> None:
    """Checked against state: nothing was claimed or acknowledged, the cursor is where the last good read left it, and the
    next read carries that same ``since`` (a failure advanced nothing)."""
    assert engine.claims() == [], "a claim or an ack reached the engine"
    expected = since.get("since")
    cursor = mp._STATE.cursors.get(mp._scope())
    assert (None if cursor is None else {"created_at": cursor[0], "id": cursor[1]}) == expected, "a failure moved the cursor"
    assert all(body == since for body in engine.bodies[-1:]), "the failed read carried another cursor"
    engine.release.set()
    engine.peek_modes = ["ok"]
    engine.version_mode = "ok"
    assert mp.REFERENCE_PREFIX + REF in healthy_peek()
    assert engine.bodies[-1] == since, "the next read did not ask from where the last good one stopped"


# ── nexus-c6t9v.1.11: the engine read has a deadline ────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("schedule", [None, (0.05, 0.05)], ids=["production_backoff", "retries_run"])
def test_a_502_with_the_gateway_retry_returns_the_notice_inside_the_deadline(
        engine: FakeEngine, workers: list[threading.Thread], monkeypatch: pytest.MonkeyPatch,
        schedule: tuple[float, ...] | None) -> None:
    """With the production schedule (2 s first) the client refuses a retry that would pass the deadline, so the read fails at
    once and no retry follows it; with a short schedule the retries run, and the engine counts them."""
    engine.peek_modes = ["ok", "502"]
    since = prime(engine)
    del workers[:]
    if schedule is not None:
        monkeypatch.setattr(_refreshable_client, "_GATEWAY_RETRY_SLEEPS", schedule)
    result, elapsed = peek_timed()
    assert context(result) == mp.NOTICE_UNCHECKED
    assert_within_the_deadline(elapsed, waited=False)
    assert_the_worker_ended(workers)
    if schedule is not None:
        assert engine.peeks() == 1 + len(schedule) + 1, "the gateway retry did not run"
    else:
        assert elapsed < mp.READ_DEADLINE_S / 2, f"{elapsed:.2f}s: the past-deadline retry was waited on, not refused"
        assert engine.peeks() == 2, "a late retry reached the engine after the peek returned"
    assert_the_mail_is_still_pending(engine, since)


def test_a_502_whose_retry_then_hangs_still_returns_at_the_deadline(
        engine: FakeEngine, workers: list[threading.Thread], monkeypatch: pytest.MonkeyPatch) -> None:
    """268-research-21: the attempt after a backoff sleep carried the full 30 s client timeout and outlived the hook."""
    engine.peek_modes = ["ok", "502", "hang"]
    since = prime(engine)
    del workers[:]
    monkeypatch.setattr(_refreshable_client, "_GATEWAY_RETRY_SLEEPS", (0.05, 0.05))
    result, elapsed = peek_timed()
    assert context(result) == mp.NOTICE_UNCHECKED
    assert_within_the_deadline(elapsed, waited=True)
    assert engine.peeks() >= 3, "the retry that hangs was never sent"
    assert_the_worker_ended(workers)
    assert_the_mail_is_still_pending(engine, since)


@pytest.mark.parametrize("mode", ["hang", "headers_then_stall"])
def test_a_read_the_engine_accepts_and_never_answers_returns_the_notice_at_the_deadline(
        engine: FakeEngine, workers: list[threading.Thread], mode: str) -> None:
    engine.peek_modes = ["ok", mode]
    since = prime(engine)
    del workers[:]
    result, elapsed = peek_timed()
    assert context(result) == mp.NOTICE_UNCHECKED
    assert_within_the_deadline(elapsed, waited=True)
    assert engine.peeks() >= 2
    assert_the_worker_ended(workers)
    assert_the_mail_is_still_pending(engine, since)


def test_a_capability_probe_the_engine_never_answers_returns_the_notice_at_the_deadline(
        engine: FakeEngine, workers: list[threading.Thread]) -> None:
    """The probe path: the peek returns at the deadline, the read never goes out behind it, and the probe's own timeout ends
    the abandoned worker. Which guard holds the deadline is shown by the two tests below."""
    engine.version_mode = "hang"
    result, elapsed = peek_timed()
    assert context(result) == mp.NOTICE_UNCHECKED
    assert_within_the_deadline(elapsed, waited=True)
    assert engine.peeks() == 0, "the read went out behind a probe that never answered"
    assert_the_worker_ended(workers)
    assert_the_mail_is_still_pending(engine, {})


@pytest.fixture
def long_transport(monkeypatch: pytest.MonkeyPatch) -> None:
    """The production read and probe, handed a transport timeout of :data:`LONG_TRANSPORT_S` whatever the peek's budget is, so
    the transport-level deadline can never be what ends the wait."""
    real_read, real_probe = mp._read, mp._capability
    monkeypatch.setattr(mp, "_read", lambda payload, timeout: real_read(payload, LONG_TRANSPORT_S))
    monkeypatch.setattr(mp, "_capability", lambda timeout: real_probe(LONG_TRANSPORT_S))


@pytest.mark.parametrize("hang", ["read", "headers_then_stall", "probe"])
def test_the_peek_holds_its_deadline_by_itself_when_the_transport_timeout_is_far_longer(
        engine: FakeEngine, workers: list[threading.Thread], long_transport: None, hang: str) -> None:
    """The thread join (``_bounded``) alone returns the peek at the deadline: the read and the probe wait up to 8 s here."""
    if hang == "probe":
        engine.version_mode = "hang"
    else:
        engine.peek_modes = ["hang" if hang == "read" else hang]
    result, elapsed = peek_timed()
    assert context(result) == mp.NOTICE_UNCHECKED
    assert_within_the_deadline(elapsed, waited=True)
    assert workers and workers[-1].is_alive(), "the read ended on its own: its transport timeout was not the long one"
    engine.release.set()
    for worker in workers:
        worker.join(LONG_TRANSPORT_S * 3)


def test_the_transport_deadline_ends_an_abandoned_worker_by_itself(
        engine: FakeEngine, workers: list[threading.Thread]) -> None:
    """The other half: with the peek's own join taken out of the picture, the clamp on the read (``mint_deadline`` and the
    httpx timeout) and on the probe ends each worker near the deadline. The read is called straight, as ``_bounded`` does."""
    engine.peek_modes = ["hang"]
    started = time.monotonic()
    with pytest.raises(Exception):  # noqa: B017, PT011 -- the timeout, whatever the client wraps it in
        mp._read({}, mp.READ_DEADLINE_S)
    read_s = time.monotonic() - started
    assert engine.peeks() >= 1, "the read never reached the engine"
    assert read_s < mp.READ_DEADLINE_S + TRANSPORT_MARGIN_S, f"the read took {read_s:.2f}s"
    engine.version_mode = "hang"
    started = time.monotonic()
    with pytest.raises(Exception):  # noqa: B017, PT011
        mp._capability(mp.READ_DEADLINE_S)
    probe_s = time.monotonic() - started
    assert probe_s < mp.READ_DEADLINE_S + TRANSPORT_MARGIN_S, f"the probe took {probe_s:.2f}s"


@pytest.mark.parametrize(("timed_out", "left", "attempt", "skipped"), [
    (True, None, 0.3, False),       # no deadline minted: the re-send is as it always was
    (True, 30.0, 0.3, False),       # the deadline holds another attempt
    (True, 0.3, 0.3, True),         # it holds exactly the attempt it has already spent once: still skipped (<=, not <)
    (True, 0.31, 0.3, False),       # a hair more than one attempt
    (True, 0.2, 0.3, True),         # it cannot hold one
    (True, 0.0, None, True),        # spent, whatever the attempt's timeout
    (True, 5.0, None, False),       # no timeout known and time left
    (False, 0.0, 0.3, False),       # not a timeout: the other retryable errors are untouched
])
def test_the_re_send_rule_skips_only_a_timeout_the_deadline_cannot_hold(
        timed_out: bool, left: float | None, attempt: float | None, skipped: bool) -> None:
    assert retry_past_deadline(timed_out, left, attempt) is skipped


def test_a_timed_out_read_is_re_sent_when_no_deadline_is_minted_and_when_the_deadline_has_room(
        engine: FakeEngine) -> None:
    """The self-heal re-send stays: with no deadline minted, and with one that can hold a whole second attempt."""
    for deadline in (None, 30.0):
        engine.requests.clear()
        engine.peek_modes = ["hang", "ok"]
        store = HttpTupleStore()
        try:
            with mint_deadline(deadline):
                answer = store._post("/mailbox_peek", {}, mutates=False, timeout=RESEND_ATTEMPT_S)
        finally:
            engine.release.set()
            store.close()
        assert answer == {"messages": [reference()]}, f"deadline={deadline}: the re-send did not return the answer"
        assert engine.peeks() == 2, f"deadline={deadline}: expected the hung attempt and one re-send"
        engine.release.clear()


class StallingConnect:
    """Wraps a store's ``_request_once`` so the first attempts wait out the attempt's own timeout (an event nobody sets, so no
    sleep call) and fail with a ``ConnectTimeout``, as a connect to a dead or restarting endpoint does; later attempts go to
    the real engine. ``attempts`` counts every try."""

    def __init__(self, store: Any, stalls: int, timeout_s: float) -> None:
        self.attempts, self._stalls, self._timeout_s, self._real = 0, stalls, timeout_s, store._request_once
        store._request_once = self

    def __call__(self, method: str, path: str, **kwargs: Any) -> Any:
        self.attempts += 1
        if self.attempts <= self._stalls:
            threading.Event().wait(self._timeout_s)
            raise httpx.ConnectTimeout("timed out")
        return self._real(method, path, **kwargs)


@pytest.mark.parametrize("mode", ["hang", "headers_then_stall"])
def test_a_timeout_that_leaves_less_than_an_attempt_of_deadline_is_not_re_sent_through_the_client(
        engine: FakeEngine, mode: str) -> None:
    """The rule's middle range, through the real ``_send``: 0.5 s of deadline, a 0.3 s attempt that times out. 0.2 s is left,
    short of another 0.3 s attempt, so the second request is never made (a re-send would outlive the deadline by 0.1 s or
    more, and with the real timeouts by a whole attempt)."""
    engine.peek_modes = [mode, "ok"]
    store = HttpTupleStore()
    try:
        with mint_deadline(0.5), pytest.raises(Exception):  # noqa: B017, PT011 -- the timeout, whatever the client wraps it in
            store._post("/mailbox_peek", {}, mutates=False, timeout=0.3)
    finally:
        engine.release.set()
        store.close()
    assert engine.peeks() == 1, f"the timed-out read was sent again ({engine.peeks()} requests)"


@pytest.mark.parametrize(("deadline", "attempts"), [(0.5, 1), (30.0, 2), (None, 2)],
                         ids=["no_room_no_resend", "room_resends", "no_deadline_resends"])
def test_a_connect_timeout_follows_the_same_rule_as_a_read_timeout(
        engine: FakeEngine, deadline: float | None, attempts: int) -> None:
    """Every ``httpx.TimeoutException`` is covered, not only ``ReadTimeout``: narrowing the rule's ``isinstance`` fails the
    first row; the other two keep the re-send for a ConnectTimeout that the deadline can hold or that has no deadline."""
    store = HttpTupleStore()
    attempt_s = 0.3 if attempts == 1 else RESEND_ATTEMPT_S
    stalling = StallingConnect(store, stalls=1, timeout_s=attempt_s)
    try:
        with mint_deadline(deadline):
            if attempts == 1:
                with pytest.raises(httpx.ConnectTimeout):
                    store._post("/mailbox_peek", {}, mutates=False, timeout=attempt_s)
            else:
                answer = store._post("/mailbox_peek", {}, mutates=False, timeout=attempt_s)
                assert answer == {"messages": [reference()]}
    finally:
        store.close()
    assert stalling.attempts == attempts, f"{stalling.attempts} attempts under deadline={deadline}"


@pytest.mark.parametrize("mode", ["hang", "headers_then_stall", "502", "502_then_hang"])
def test_the_store_under_a_mint_deadline_returns_within_it(
        engine: FakeEngine, monkeypatch: pytest.MonkeyPatch, mode: str) -> None:
    """Bead item 4: ``HttpTupleStore._post`` as ``_read`` calls it, under ``mint_deadline(D)``, against the same fake."""
    deadline = mp.READ_DEADLINE_S
    if mode == "502_then_hang":
        engine.peek_modes = ["502", "hang"]
        monkeypatch.setattr(_refreshable_client, "_GATEWAY_RETRY_SLEEPS", (0.05, 0.05))
    else:
        engine.peek_modes = [mode]
    store = HttpTupleStore()                       # resolved from NX_SERVICE_URL as in _read: its endpoint self-heal is live
    started = time.monotonic()
    try:
        with mint_deadline(deadline), pytest.raises(Exception):  # noqa: B017, PT011
            store._post("/mailbox_peek", {}, mutates=False, timeout=deadline)
    finally:
        elapsed = time.monotonic() - started
        engine.release.set()
        store.close()
    assert elapsed < deadline + TRANSPORT_MARGIN_S, f"the store call took {elapsed:.2f}s under a {deadline}s deadline"
    if mode == "502":
        assert elapsed < deadline / 2 and engine.peeks() == 1, "the past-deadline retry was not refused"


# ── nexus-c6t9v.1.13: no usable token, no network call ──────────────────────────────────────────────────────────────────


class Tripwire:
    """Every connection the code under test opens, recorded and refused, host and port as the client asked for them (a name
    is recorded before any lookup of it). ``create_connection`` is the one door under urllib and ``http.client`` (the
    capability probe) and under httpcore, which httpx (the engine read, the identity client's sender lookup) runs on. The
    fake is installed in those two modules only (``tests/_module_seam.py``); no other thread or module sees it.

    It covers ``create_connection`` in ``http.client`` and ``httpcore`` and nothing else: not a raw ``socket.socket`` connect
    and not ``getaddrinfo``. The module-seam lint forbids patching a stdlib module process-wide, and a process-wide trap would
    also catch other threads' sockets. A code path that opened a socket by hand would pass this tripwire; the peek has none."""

    def __init__(self) -> None:
        self.connects: list[Any] = []

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        def create_connection(address: Any, *args: Any, **kwargs: Any) -> Any:
            self.connects.append(address)
            raise AssertionError(f"a network call was made to {address!r}")

        for module in ("http.client", "httpcore._backends.sync"):
            setattr_in(monkeypatch, module, "socket.create_connection", create_connection)

    def hosts(self) -> list[Any]:
        return [address[0] for address in self.connects]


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


def test_a_live_lease_with_a_hostname_endpoint_is_seen_by_the_connection_trap(
        tmp_path: Path, tripwire: Tripwire, monkeypatch: pytest.MonkeyPatch) -> None:
    """Control for a hostname endpoint: a peek that has a token asks for the engine's name, and the trap records it. (The
    client refuses a plain-http endpoint that is not loopback before it connects, so the name is an https one.)"""
    monkeypatch.setenv("NX_SERVICE_URL", "https://engine.invalid:9")
    lease_that_cannot_recover(tmp_path, Clock(), refuse_refresh=False)
    mp.peek(mp.default_deps())
    assert "engine.invalid" in tripwire.hosts(), f"the trap did not see the name: {tripwire.connects}"


def test_a_lease_whose_refresh_the_engine_refused_has_lapsed_and_the_peek_says_so_with_no_call(
        tmp_path: Path, tripwire: Tripwire) -> None:
    clock = Clock()
    lease = lease_that_cannot_recover(tmp_path, clock, refuse_refresh=True)
    clock.now += 3500                                          # the token is still usable, and due for a refresh
    assert token_contract.usable(lease.token, lease.token_expires_at, now=clock.now), "the token had lapsed before the refusal"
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


@pytest.mark.parametrize("url", ["http://127.0.0.1:9", "https://engine.invalid:9"], ids=["address", "hostname"])
def test_a_process_with_no_identity_token_says_so_with_no_call(
        tripwire: Tripwire, monkeypatch: pytest.MonkeyPatch, url: str) -> None:
    monkeypatch.setenv("NX_SERVICE_URL", url)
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
