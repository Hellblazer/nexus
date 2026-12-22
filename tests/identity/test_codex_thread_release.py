# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: client
# guards: nexus-c6t9v.2.16; src/nexus/mcp/thread_identity.py; src/nexus/mcp/identity_lease.py; src/nexus/identity/bind_client.py
"""A thread let go for the cap releases its ephemeral identity (RDR-268 Step 8, Sam 2026-12-18, board ask rdr268-held-thread:
"add the engine release route"). Tenant-free: a fake engine that models the release route and an older engine's refusals, a
fake process table, no network. The real-engine rows are in ``test_codex_address_recheck_engine.py``.

What it pins: the release runs on a worker, never on the serving thread, and the evicted lease keeps renewing until it is
settled. Eviction sends ``release`` with the lease's own token and the process as holder; another process then takes the same
identity up at once. An engine that cannot be reached, a 5xx and a token that a refresh cures are tried again until the release
lands; an engine before the route, a promoted seat and another holder end it and keep today's hold. A thread that returns
cancels a release that is waiting, and waits for one on the wire, so a late release never frees the identity its new lease
holds. A process exit stops the workers and releases nothing.
"""
from __future__ import annotations

import json
import threading
from typing import Any
from pathlib import Path

import httpx
import pytest
import structlog
from mcp.server.mcpserver import MCPServer

from nexus.identity.bind_client import SCOPE_DATA, IdentityApiError, IdentityClient, IdentityUnavailableError
from nexus.mcp import identity_lease, thread_identity
from nexus.mcp.identity_lease import IdentityLease, ProcessSession
from tests._mcp_inproc import call_tool
from tests._module_seam import setattr_in
from tests.identity.codex_machine import THREAD_A, THREAD_B, FakeScratch, Machine, T0, release
from tests.identity.fakes import HOST


@pytest.fixture(autouse=True)
def _quick_retries(monkeypatch):
    """A retry waits tens of milliseconds, not seconds: the rows wait for the registry's workers, never for the clock."""
    monkeypatch.setattr(thread_identity, "RELEASE_RETRY_S", (0.01,))


@pytest.fixture
def machine(tmp_path: Path):
    machine = Machine(tmp_path)
    yield machine
    release(machine)


def _who(server: MCPServer, thread: str) -> dict:
    result = call_tool(server, "whoami", meta={"threadId": thread, "sessionId": thread})
    assert not result.is_error, result.content
    return json.loads(result.content[0].text)


def _settled() -> None:
    assert thread_identity._IDENTITIES.wait_releases(10), "the release workers settled"  # noqa: SLF001


def _evicted(machine: Machine, monkeypatch: pytest.MonkeyPatch) -> tuple[MCPServer, dict]:
    """Process A serves THREAD_A, then THREAD_B at a cap of one: THREAD_A is let go and its release runs to its end."""
    monkeypatch.setattr(thread_identity, "MAX_THREADS", 1)
    server = machine.process()
    first = _who(server, THREAD_A)
    assert _who(server, THREAD_B)["identity"] not in (None, first["identity"]), "the cap let THREAD_A go for THREAD_B"
    assert thread_identity._IDENTITIES.lease(THREAD_A) is None  # noqa: SLF001
    _settled()
    return server, first


def _another_process(machine: Machine, tmp_path: Path, thread: str, pid: int = 4901) -> IdentityLease:
    """A second server process's lease for *thread*: a different pid, so not the process that let the thread go."""
    machine.procs.start(pid, T0, registry=False)
    facts = ProcessSession(session_id=thread_identity.thread_session_id(thread), name="other", host=HOST, pid=pid,
                           started_at=pid * 1000, proc_start=T0, resumable=True)
    return IdentityLease(client_factory=lambda: machine.engine, config_dir=tmp_path / "config", process_session=facts,
                         procs=machine.procs, clock=lambda: machine.now[0], client_version="1", sleep=lambda s: None)


def _releases(machine: Machine) -> list[tuple]:
    return [c for c in machine.engine.ids_called("bind") if c[1] == "release"]


def test_a_thread_let_go_at_the_cap_releases_its_identity_with_its_own_token_and_process(machine: Machine, monkeypatch) -> None:
    _server, first = _evicted(machine, monkeypatch)
    sent = _releases(machine)
    assert len(sent) == 1 and sent[0][0] == first["identity"] and sent[0][2] == first["generation"], sent
    evidence = sent[0][3]
    assert (evidence["host"], evidence["pid"]) == (HOST, 4001) and evidence["started_at"], "this process, as the holder"
    assert ("release", first["token"]) in machine.engine.bind_tokens, "the lease's own token proves the holder"
    record = machine.engine.records[first["identity"]]
    assert record["state"] == "unheld" and record["holder"] is None, "the identity is free"
    assert record["generation"] == first["generation"], "a release keeps the generation"


def test_the_eviction_that_starts_a_release_does_not_wait_for_it(machine: Machine, monkeypatch) -> None:
    """Red before the worker: the release ran on the thread that served the call, so a slow engine slowed the call."""
    monkeypatch.setattr(thread_identity, "MAX_THREADS", 1)
    server = machine.process()
    first = _who(server, THREAD_A)
    on_wire, go = threading.Event(), threading.Event()
    real = machine.engine.bind

    def slow(identity, event, *args, **kwargs):
        if event == "release":
            on_wire.set()
            assert go.wait(10)
        return real(identity, event, *args, **kwargs)

    machine.engine.bind = slow
    try:
        assert _who(server, THREAD_B)["identity"] != first["identity"], "the serving call returned with the release on the wire"
        assert on_wire.wait(5), "the release is being sent by its worker"
        assert thread_identity._IDENTITIES.lease(THREAD_B) is not None  # noqa: SLF001
    finally:
        go.set()
    _settled()
    assert machine.engine.records[first["identity"]]["state"] == "unheld"


def test_a_thread_that_returns_while_its_release_is_on_the_wire_still_holds_the_identity_when_the_release_lands(
        machine: Machine, monkeypatch) -> None:
    """Red before the cancel-and-wait: the return resumed at the same generation while the release was on the wire, and the
    late release then passed every fence and freed the identity under the new lease."""
    monkeypatch.setattr(thread_identity, "MAX_THREADS", 1)
    server = machine.process()
    first = _who(server, THREAD_A)
    on_wire, go = threading.Event(), threading.Event()
    real = machine.engine.bind

    def held(identity, event, *args, **kwargs):
        if event == "release":
            on_wire.set()
            assert go.wait(10)
        return real(identity, event, *args, **kwargs)

    machine.engine.bind = held
    _who(server, THREAD_B)                                              # THREAD_A is let go: its release goes on the wire
    assert on_wire.wait(5)
    again: dict = {}
    returner = threading.Thread(target=lambda: again.update(_who(server, THREAD_A)))
    returner.start()
    returner.join(0.3)
    assert returner.is_alive(), "the return waits for the release on the wire"
    go.set()                                                            # the release lands
    returner.join(10)
    assert not returner.is_alive()
    _settled()
    record = machine.engine.records[first["identity"]]
    assert again["identity"] == first["identity"] and again["generation"] == first["generation"] + 1
    assert record["state"] == "live" and record["holder"]["pid"] == 4001 and record["generation"] == again["generation"], \
        "the new lease holds the identity: nothing freed it after the resume"
    assert [r for r in _releases(machine) if r[0] == first["identity"]] == [_releases(machine)[0]], \
        "no second release of this identity was sent (THREAD_B's, let go for the return, is another identity)"


def test_another_process_takes_a_released_thread_identity_up_at_once_with_no_verdict_and_no_second_identity(
        machine: Machine, tmp_path: Path, monkeypatch) -> None:
    _server, first = _evicted(machine, monkeypatch)
    made = len(machine.engine.ids_called("create_ephemeral"))
    record = machine.engine.records[first["identity"]]
    rows = len(machine.engine.logs[first["identity"]])
    other = _another_process(machine, tmp_path, THREAD_A)
    other.tick()
    assert other.identity == first["identity"], "the same identity, so the same address"
    assert other.generation == first["generation"] + 1 and other.held_by_text == ""
    resumes = [c for c in machine.engine.ids_called("bind") if c[1] == "resume"]
    assert len(resumes) == 1 and not resumes[0][3].get("holder_gone"), "free, so no verdict is needed"
    assert len(machine.engine.ids_called("create_ephemeral")) == made, "no second identity"
    assert record["state"] == "live" and record["holder"]["pid"] == 4901
    assert len(machine.engine.logs[first["identity"]]) == rows + 1, "one row: the resume"


def test_a_thread_that_returns_to_the_process_that_let_it_go_takes_its_own_identity_up_again(machine: Machine, monkeypatch) -> None:
    server, first = _evicted(machine, monkeypatch)
    again = _who(server, THREAD_A)
    assert again["identity"] == first["identity"] and again["generation"] == first["generation"] + 1
    assert len(machine.engine.ids_called("create_ephemeral")) == 2, "one per thread, none for the return"


@pytest.mark.parametrize("refusal", [
    pytest.param(lambda m: setattr(m.engine, "ephemeral_release", "forbidden"), id="an-engine-before-the-route-403"),
    pytest.param(lambda m: setattr(m.engine, "ephemeral_release", "not_a_seat"), id="the-repository-400-not-a-seat"),
    pytest.param(lambda m: m.engine.refuse.__setitem__("release", IdentityApiError(
        409, "held", "held", {"error": "held"})), id="a-409-held"),
])
def test_a_release_the_engine_refuses_for_good_is_asked_once_keeps_the_hold_and_never_fails_the_eviction(
        machine: Machine, tmp_path: Path, monkeypatch, refusal) -> None:
    refusal(machine)
    server, first = _evicted(machine, monkeypatch)                    # the eviction itself raised nothing
    assert len(_releases(machine)) == 1, "a refusal no retry can change is not asked again"
    record = machine.engine.records[first["identity"]]
    assert record["state"] == "live" and record["holder"]["pid"] == 4001, "today's behaviour: open and held by this pid"
    assert _who(server, THREAD_B)["identity"], "the thread that is still served is unharmed"
    other = _another_process(machine, tmp_path, THREAD_A)
    other.tick()
    assert other.identity is None and other.held_by_text == "pid 4001", "another process waits, told who holds it"
    assert len(machine.engine.ids_called("create_ephemeral")) == 2, "and makes no second identity"


@pytest.mark.parametrize("failure", [
    pytest.param(IdentityUnavailableError("engine down"), id="an-engine-that-cannot-be-reached"),
    pytest.param(IdentityApiError(503, "unavailable", "busy", {"error": "unavailable"}), id="a-5xx"),
])
def test_a_release_that_cannot_reach_the_engine_is_tried_again_until_the_identity_is_free_for_another_process(
        machine: Machine, tmp_path: Path, monkeypatch, failure) -> None:
    """Red before the worker: a failed release closed the lease and was never tried again, so a live pid held the identity
    for good and another process waited on it."""
    machine.engine.refuse["release"], machine.engine.refuse_times["release"] = failure, 3
    _server, first = _evicted(machine, monkeypatch)
    assert len(_releases(machine)) == 4, "three outages, then the release that landed"
    assert machine.engine.records[first["identity"]]["state"] == "unheld"
    other = _another_process(machine, tmp_path, THREAD_A)
    other.tick()
    assert other.identity == first["identity"] and other.held_by_text == "", "taken up at once"


def test_a_release_refused_for_a_token_a_refresh_cures_is_tried_again_with_a_live_one(machine: Machine, tmp_path: Path, monkeypatch) -> None:
    machine.engine.refuse["release"] = IdentityApiError(403, "identity_token_required", "token gone", {"error": "identity_token_required"})
    machine.engine.refuse_times["release"] = 1
    _server, first = _evicted(machine, monkeypatch)
    sent = _releases(machine)
    assert len(sent) == 2, "refused once for the token, then sent again"
    assert machine.engine.records[first["identity"]]["state"] == "unheld", "freed on the retry"
    assert sent[1][2] >= sent[0][2], "with the generation the lease holds by then"


class _Scoped:
    """The engine as a client of one credential scope: a tenant-scope client drops the identity token of a bind, as
    ``IdentityClient.bind`` does."""

    def __init__(self, engine, scope: str) -> None:
        self._engine, self.scope = engine, scope

    def bind(self, identity, event, generation, evidence=None, *, token=None, timeout=None):
        return self._engine.bind(identity, event, generation, evidence, token=None if self.scope == "tenant" else token)

    def __getattr__(self, name):
        return getattr(self._engine, name)


def _lease_of(machine: Machine, tmp_path: Path, scope: str, pid: int) -> IdentityLease:
    machine.procs.start(pid, T0, registry=False)
    facts = ProcessSession(session_id=thread_identity.thread_session_id(THREAD_A), name=scope, host=HOST, pid=pid,
                           started_at=pid * 1000, proc_start=T0, resumable=True)
    lease = IdentityLease(client_factory=lambda: _Scoped(machine.engine, scope), config_dir=tmp_path / "config",
                          process_session=facts, procs=machine.procs, clock=lambda: machine.now[0], client_version="1",
                          sleep=lambda s: None)
    lease.tick()
    return lease


class _Wire:
    """An httpx transport standing for the engine: it records each request (its timeouts included) and answers *status*."""

    def __init__(self, status: int = 200) -> None:
        self.status = status
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return httpx.Response(self.status, json={"id": "i7", "generation": 1, "state": "unheld", "error": "busy"})

    def lease(self, machine: Machine, tmp_path: Path, pid: int) -> IdentityLease:
        """A lease that holds identity ``i7`` at generation 1 with a live token, over a real ``IdentityClient`` on this wire."""
        client = IdentityClient("http://engine.test", "bearer", scope=SCOPE_DATA, http=httpx.Client(transport=httpx.MockTransport(self)))
        machine.procs.start(pid, T0, registry=False)
        facts = ProcessSession(session_id=thread_identity.thread_session_id(THREAD_A), name="wire", host=HOST, pid=pid,
                               started_at=pid * 1000, proc_start=T0, resumable=True)
        lease = IdentityLease(client_factory=lambda: client, config_dir=tmp_path / "config", process_session=facts,
                              procs=machine.procs, clock=lambda: machine.now[0], client_version="1", sleep=lambda s: None)
        lease.identity, lease.generation = "i7", 1
        lease.token, lease.token_expires_at = "tok-own", machine.now[0] + 3600
        return lease


def test_the_release_request_reaches_the_http_layer_with_the_send_timeout(machine: Machine, tmp_path: Path) -> None:
    """Red before the pin: deleting ``timeout=`` from the lease's call, or the plumbing under it in the client, left every test
    green, and the wait of a returning thread rests on this bound."""
    wire = _Wire()
    assert wire.lease(machine, tmp_path, 4960).release_identity() == identity_lease.RELEASED
    assert len(wire.requests) == 1 and wire.requests[0].url.path == "/v1/identity/i7/release-thread"
    sent: Any = wire.requests[0].extensions["timeout"]
    assert sent == {"connect": identity_lease.RELEASE_SEND_TIMEOUT_S, "read": identity_lease.RELEASE_SEND_TIMEOUT_S,
                    "write": identity_lease.RELEASE_SEND_TIMEOUT_S, "pool": identity_lease.RELEASE_SEND_TIMEOUT_S}, sent


def test_a_bind_that_asks_for_no_timeout_keeps_the_clients_own() -> None:
    wire = _Wire()
    client = IdentityClient("http://engine.test", "bearer", scope=SCOPE_DATA, http=httpx.Client(transport=httpx.MockTransport(wire)))
    client.bind("i7", "refresh", 1, {"pid": 1}, token="tok")
    assert wire.requests[0].extensions["timeout"]["read"] != identity_lease.RELEASE_SEND_TIMEOUT_S


@pytest.mark.parametrize("status", [
    pytest.param(408, id="408-request-timeout"),
    pytest.param(429, id="429-too-many-requests"),
    pytest.param(502, id="a-502"),
])
def test_a_release_answered_408_429_or_a_5xx_is_asked_again_later(machine: Machine, tmp_path: Path, status: int) -> None:
    """Red before the change: 408 and 429 were classed as refusals no retry can change, and the lease was closed."""
    wire = _Wire(status)
    assert wire.lease(machine, tmp_path, 4961).release_identity() == identity_lease.RETRY


@pytest.mark.parametrize("status", [400, 403, 404, 409])
def test_a_release_answered_with_any_other_4xx_is_refused_for_good(machine: Machine, tmp_path: Path, status: int) -> None:
    assert _Wire(status).lease(machine, tmp_path, 4962).release_identity() == identity_lease.REFUSED


def test_a_release_the_engine_answers_429_is_sent_again_until_the_identity_is_free(machine: Machine, tmp_path: Path,
                                                                                    monkeypatch) -> None:
    machine.engine.refuse["release"] = IdentityApiError(429, "rate_limited", "slow down", {"error": "rate_limited"})
    machine.engine.refuse_times["release"] = 2
    _server, first = _evicted(machine, monkeypatch)
    assert len(_releases(machine)) == 3, "two 429s, then the release that landed"
    assert machine.engine.records[first["identity"]]["state"] == "unheld"


def test_a_lease_whose_client_holds_the_tenant_credential_releases_with_the_process_and_no_token(
        machine: Machine, tmp_path: Path) -> None:
    """A local install's client is the tenant credential: it sends no identity token, so the lease must not give up for want of
    one (a data credential's lease does, below)."""
    machine.engine.tenant_scope = True
    lease = _lease_of(machine, tmp_path, "tenant", 4950)
    identity = lease.identity
    lease.token = None                                                  # nothing to prove the holder with, and nothing needed
    assert lease.release_identity() == identity_lease.RELEASED
    sent = _releases(machine)
    assert len(sent) == 1 and sent[0][0] == identity and sent[0][3]["pid"] == 4950, sent
    assert machine.engine.records[identity]["state"] == "unheld"
    assert machine.engine.bind_tokens == [], "no identity token went with it"


def test_a_lease_whose_client_holds_the_data_credential_asks_again_later_when_it_has_no_live_token(
        machine: Machine, tmp_path: Path) -> None:
    lease = _lease_of(machine, tmp_path, "data", 4951)
    identity = lease.identity
    lease.token = None
    assert lease.release_identity() == identity_lease.RETRY, "a token is made again by the next heartbeat"
    assert _releases(machine) == [], "no token, so nothing to prove the holder with: no request is made"
    assert machine.engine.records[identity]["state"] == "live"


def test_a_process_exit_leaves_every_identity_open_and_releases_none(machine: Machine) -> None:
    server = machine.process()
    first = _who(server, THREAD_A)
    machine.exit()
    assert _releases(machine) == [], "an exit is not an eviction"
    assert machine.engine.records[first["identity"]]["state"] == "live"


class _Lease:
    """The part of a lease the registry and its release worker touch, recording how it was driven. *answers* are what
    :meth:`release_identity` answers in turn, the last one for ever; *pause* holds an attempt on the wire."""

    bound = True

    def __init__(self, thread_id: str, answers: tuple[str, ...] = (identity_lease.RELEASED,),
                 pause: tuple[threading.Event, threading.Event] | None = None) -> None:
        self.thread_id, self.identity, self.answers, self.pause = thread_id, f"i-{thread_id}", answers, pause
        self.attempts = 0
        self.ticks = 0
        self.shutdowns = 0
        self.attempted = threading.Event()

    def ensure_live(self) -> None:
        pass

    def due(self) -> bool:
        return False

    def tick(self) -> None:
        self.ticks += 1

    def release_identity(self) -> str:
        answer = self.answers[min(self.attempts, len(self.answers) - 1)]
        self.attempts += 1
        self.attempted.set()
        if self.pause is not None:
            on_wire, go = self.pause
            on_wire.set()
            assert go.wait(10)
        return answer

    def shutdown(self, wait_for_claude: bool = True) -> None:
        self.shutdowns += 1


def _registry(build) -> thread_identity.ThreadIdentities:
    return thread_identity.ThreadIdentities(build, host="codex", build_scratch=FakeScratch, drain=lambda s, st: None)


def _t(n: int) -> str:
    return f"019e0000-{n:04x}-7000-8000-{n:012x}"


def _two_threads_at_a_cap_of_one(monkeypatch, first_lease: _Lease):
    """A registry whose first lease of _t(1) is *first_lease* and whose later ones are plain; the second thread evicts the first."""
    monkeypatch.setattr(thread_identity, "MAX_THREADS", 1)
    built: list[_Lease] = []

    def build(thread_id: str) -> _Lease:
        lease = first_lease if thread_id == _t(1) and not any(b.thread_id == _t(1) for b in built) else _Lease(thread_id)
        built.append(lease)
        return lease

    return _registry(build), built


def test_an_evicted_lease_keeps_renewing_between_attempts_and_is_closed_once_when_the_release_lands(monkeypatch) -> None:
    first = _Lease(_t(1), (identity_lease.RETRY, identity_lease.RETRY, identity_lease.RELEASED))
    identities, _built = _two_threads_at_a_cap_of_one(monkeypatch, first)
    identities.ensure(_t(1))
    identities.ensure(_t(2))
    _settled_registry(identities)
    assert first.attempts == 3 and first.shutdowns == 1, "tried until it landed, closed after"
    assert first.ticks >= 2, "the lease renewed between the attempts: its token stayed fresh"
    identities.shutdown()


def test_a_refusal_no_retry_can_change_closes_the_lease_after_one_attempt(monkeypatch) -> None:
    first = _Lease(_t(1), (identity_lease.REFUSED,))
    identities, _built = _two_threads_at_a_cap_of_one(monkeypatch, first)
    identities.ensure(_t(1))
    identities.ensure(_t(2))
    _settled_registry(identities)
    assert first.attempts == 1 and first.shutdowns == 1
    identities.shutdown()


def _settled_registry(identities: thread_identity.ThreadIdentities) -> None:
    assert identities.wait_releases(10), "the release workers settled"
    assert not identities._releases, "nothing is left in the books"  # noqa: SLF001


def test_a_thread_that_returns_cancels_a_release_that_is_waiting_and_takes_the_still_held_identity_back(monkeypatch) -> None:
    first = _Lease(_t(1), (identity_lease.RETRY,))                    # the engine never lets it go
    identities, built = _two_threads_at_a_cap_of_one(monkeypatch, first)
    identities.ensure(_t(1))
    identities.ensure(_t(2))
    assert first.attempted.wait(5)
    back = identities.ensure(_t(1))
    assert back is not None and back is not first and len([b for b in built if b.thread_id == _t(1)]) == 2
    settled_attempts = first.attempts
    assert first.shutdowns == 1, "the cancelled lease was closed without a release"
    assert identities.wait_releases(5) and first.attempts == settled_attempts, "and tries no more"
    identities.shutdown()


def test_a_thread_that_returns_while_its_release_is_on_the_wire_waits_for_it_before_it_takes_the_identity_up(monkeypatch) -> None:
    on_wire, go = threading.Event(), threading.Event()
    first = _Lease(_t(1), (identity_lease.RELEASED,), (on_wire, go))
    identities, built = _two_threads_at_a_cap_of_one(monkeypatch, first)
    identities.ensure(_t(1))
    identities.ensure(_t(2))                                           # _t(1) goes: its release is on the wire
    assert on_wire.wait(5)
    returner = threading.Thread(target=identities.ensure, args=(_t(1),))
    returner.start()
    returner.join(0.3)
    assert returner.is_alive() and len([b for b in built if b.thread_id == _t(1)]) == 1, \
        "the return waits: its resume must not beat the release"
    go.set()
    returner.join(5)
    assert not returner.is_alive() and len([b for b in built if b.thread_id == _t(1)]) == 2
    assert first.attempts == 1 and first.shutdowns == 1
    _settled_registry(identities)
    identities.shutdown()


def test_a_return_that_outlasts_its_wait_says_so_and_goes_on(monkeypatch) -> None:
    monkeypatch.setattr(thread_identity, "RELEASE_WAIT_S", 0.05)
    on_wire, go = threading.Event(), threading.Event()
    first = _Lease(_t(1), (identity_lease.RELEASED,), (on_wire, go))
    identities, built = _two_threads_at_a_cap_of_one(monkeypatch, first)
    identities.ensure(_t(1))
    identities.ensure(_t(2))
    assert on_wire.wait(5)
    try:
        with structlog.testing.capture_logs() as logs:
            assert identities.ensure(_t(1)) is not None
        assert [e for e in logs if e["event"] == "thread_lease_release_wait_timed_out"], logs
        assert len([b for b in built if b.thread_id == _t(1)]) == 2
    finally:
        go.set()
    _settled_registry(identities)
    identities.shutdown()


def test_a_process_exit_stops_the_release_workers_and_releases_nothing_more(monkeypatch) -> None:
    first = _Lease(_t(1), (identity_lease.RETRY,))
    identities, _built = _two_threads_at_a_cap_of_one(monkeypatch, first)
    identities.ensure(_t(1))
    identities.ensure(_t(2))
    assert first.attempted.wait(5)
    identities.shutdown()
    assert first.shutdowns == 1 and not identities._releases, "the worker ended and closed its lease"  # noqa: SLF001
    attempts = first.attempts
    assert identities.wait_releases(5) and first.attempts == attempts, "no attempt after the exit began"


def test_a_worker_that_cannot_start_leaves_nothing_waiting_and_closes_the_lease(monkeypatch) -> None:
    class Refusing(threading.Thread):
        def start(self) -> None:
            if self.name == "nx-thread-lease-release-attempts":
                raise RuntimeError("can't start new thread")
            super().start()

    first = _Lease(_t(1))
    identities, built = _two_threads_at_a_cap_of_one(monkeypatch, first)
    identities.ensure(_t(1))
    with monkeypatch.context() as patched:
        setattr_in(patched, thread_identity, "threading.Thread", Refusing)   # what thread_identity sees, nothing else
        identities.ensure(_t(2))                                       # the eviction raises nothing
    assert first.shutdowns == 1 and first.attempts == 0, "closed without an attempt"
    assert not identities._releases, "the books are clear: nothing waits for a worker that never ran"  # noqa: SLF001
    assert identities.ensure(_t(1)) is not None and len([b for b in built if b.thread_id == _t(1)]) == 2
    identities.shutdown()


def test_a_lease_whose_shutdown_raises_does_not_leave_a_thread_waiting(monkeypatch) -> None:
    class Broken(_Lease):
        def shutdown(self, wait_for_claude: bool = True) -> None:
            raise RuntimeError("shutdown blew up")

    identities, built = _two_threads_at_a_cap_of_one(monkeypatch, Broken(_t(1)))
    identities.ensure(_t(1))
    identities.ensure(_t(2))
    _settled_registry(identities)
    assert identities.ensure(_t(1)) is not None and len([b for b in built if b.thread_id == _t(1)]) == 2
    identities.shutdown()
