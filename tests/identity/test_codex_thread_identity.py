# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: client
# guards: nexus-hxa24; src/nexus/mcp/thread_identity.py
"""A Codex tool call binds the identity of its thread (RDR-268 Open Questions 2 and 3).

Codex sends ``_meta.threadId`` on every ``tools/call`` and never puts the thread id in an MCP child's environment, so the
server binds from the request. A real ``MCPServer`` is driven through the SDK's client path (middleware, dispatcher,
handler), with the in-memory engine of ``tests/identity/fake_engine.py`` and a fixed process table: tenant-free. The engine
rows of ``tests/identity/test_lease_wiring.py`` run the same behaviour against a real engine over stdio.
"""
from __future__ import annotations

import asyncio
import json
import threading
import time
from pathlib import Path

import pytest
from mcp import Client
from mcp.server.mcpserver import MCPServer
from structlog.testing import capture_logs

from nexus.identity import token_header
from nexus.identity.bind_client import IdentityApiError
from nexus.mcp import identity_lease, subscriptions, thread_identity
from nexus.mcp.identity_lease import IdentityLease, ProcessSession
from tests._mcp_inproc import call_tool
from tests.identity.codex_machine import THREAD_A, THREAD_B, FakeScratch, Machine, T0, release
from tests.identity.fakes import HOST


@pytest.fixture
def machine(tmp_path: Path):
    machine = Machine(tmp_path)
    yield machine
    release(machine)


def _who(server: MCPServer, thread: str | None) -> dict:
    result = call_tool(server, "whoami", meta={"threadId": thread, "sessionId": thread} if thread else None)
    assert not result.is_error, result.content
    return json.loads(result.content[0].text)


def test_a_thread_binds_its_own_identity_on_its_first_call_and_keeps_it(machine: Machine) -> None:
    server = machine.process()
    first = _who(server, THREAD_A)
    assert first["identity"] and first["identity"].startswith("i")
    assert _who(server, THREAD_A)["identity"] == first["identity"]
    other = _who(server, THREAD_B)
    assert other["identity"] not in (None, first["identity"])
    assert _who(server, THREAD_A)["identity"] == first["identity"], "each call reads the identity of its own thread"
    sessions = {sid: ident for sid, (ident, _) in machine.engine.sessions.items()}
    assert sessions[thread_identity.thread_session_id(THREAD_A)] == first["identity"]
    assert sessions[thread_identity.thread_session_id(THREAD_B)] == other["identity"]


def test_a_call_with_no_thread_runs_under_the_launcher_lease_or_none(machine: Machine, monkeypatch) -> None:
    server = machine.process()
    assert _who(server, None) == {"identity": None}
    launcher = IdentityLease(
        client_factory=lambda: machine.engine, config_dir=machine.tmp / "config", procs=machine.procs,
        clock=lambda: machine.now[0], client_version="1",
        process_session=ProcessSession(session_id="16303603-01a6-4d9b-81ca-984bdd1d350a", name="codex-launcher", host=HOST,
                                       pid=4001, started_at=4_001_999, proc_start=T0))
    launcher.tick()
    monkeypatch.setattr(identity_lease, "_LEASE", launcher)
    server = machine.process()
    mine = _who(server, THREAD_A)["identity"]
    assert _who(server, None)["identity"] == launcher.identity != mine


def _scope(server: MCPServer, thread: str | None) -> dict:
    result = call_tool(server, "scratch_scope", meta={"threadId": thread, "sessionId": thread} if thread else None)
    assert not result.is_error, result.content
    return json.loads(result.content[0].text)


@pytest.fixture
def process_scratch():
    from nexus import mcp_infra  # noqa: PLC0415

    store = FakeScratch("launcher-session")
    mcp_infra.inject_t1(store)
    yield store
    mcp_infra.inject_t1(None)


def test_each_thread_has_its_own_t1_scope_and_session_id(machine: Machine, process_scratch: FakeScratch) -> None:
    """The live run of 2026-12-15: Codex started the server with no NX_SESSION_ID, so scratch and the subscription tools
    had no session. A thread call is scoped by its thread's session id; a call with no thread keeps the process's."""
    server = machine.process()
    a, b = _scope(server, THREAD_A), _scope(server, THREAD_B)
    assert a["session"] == a["scratch"] == thread_identity.thread_session_id(THREAD_A)
    assert b["session"] == b["scratch"] == thread_identity.thread_session_id(THREAD_B)
    assert _scope(server, THREAD_A)["store"] == a["store"], "one store per thread, made once"
    assert [s.session_id for s in machine.scratch_built] == [a["scratch"], b["scratch"]]
    assert _scope(server, None) == {"session": None, "tree": None, "scratch": "launcher-session", "store": id(process_scratch)}


def test_a_thread_scratch_that_cannot_be_made_fails_that_call_and_is_tried_again(machine: Machine, process_scratch) -> None:
    """Never the process's scope instead: that would put one thread's notes in a scope another reads."""
    server = machine.process()
    machine.scratch_fails = True
    result = call_tool(server, "scratch_scope", meta={"threadId": THREAD_A, "sessionId": THREAD_A})
    assert result.is_error and "engine down" in result.content[0].text
    machine.scratch_fails = False
    assert _scope(server, THREAD_A)["scratch"] == thread_identity.thread_session_id(THREAD_A)


def test_a_bad_thread_id_is_no_thread(machine: Machine) -> None:
    server = machine.process()
    assert _who(server, "x") == {"identity": None}
    assert _who(server, "a b/../c d e f g") == {"identity": None}
    assert machine.engine.sessions == {}


def test_the_same_thread_keeps_its_identity_and_mailbox_after_an_app_restart(machine: Machine) -> None:
    server = machine.process()
    before = _who(server, THREAD_A)
    machine.exit()
    assert machine.engine.records[before["identity"]]["state"] == "live", "the exit leaves the identity open"
    restarted = machine.process()
    after = _who(restarted, THREAD_A)
    assert after["identity"] == before["identity"], "the thread's mailbox is the same address"
    assert after["generation"] == before["generation"] + 1 and after["token"] != before["token"]
    assert [c for c in machine.engine.ids_called("bind") if c[1] == "resume"], "taken up again, not created again"
    assert len(machine.engine.ids_called("create_ephemeral")) == 1


def test_a_thread_whose_old_process_still_runs_waits_unbound_and_takes_its_identity_up_when_that_process_is_gone(
        machine: Machine) -> None:
    """RDR-268 Open Question 3, two processes on one thread (nexus-c6t9v.2.16, option C): the running holder keeps the
    identity, the newcomer binds none (no second address) and takes the same one up once the holder is gone."""
    server = machine.process()
    before = _who(server, THREAD_A)
    thread_identity._IDENTITIES = None  # the first process keeps running: it is not shut down, its pid stays alive
    second = machine.process()
    assert _who(second, THREAD_A) == {"identity": None}, "the identity is held: nothing is bound in its place"
    assert machine.engine.records[before["identity"]]["state"] == "live"
    assert len(machine.engine.ids_called("create_ephemeral")) == 1
    machine.procs.stop(4001)
    machine.now[0] += identity_lease.ENSURE_RETRY_S + 1
    after = _who(second, THREAD_A)
    assert after["identity"] == before["identity"] and after["generation"] == before["generation"] + 1
    assert len(machine.engine.ids_called("create_ephemeral")) == 1


def test_a_thread_whose_identity_ended_binds_a_new_one(machine: Machine) -> None:
    server = machine.process()
    before = _who(server, THREAD_A)["identity"]
    machine.exit()
    machine.engine.records[before]["state"], machine.engine.records[before]["holder"] = "ended", None
    after = _who(machine.process(), THREAD_A)["identity"]
    assert after not in (None, before)


def _mailbox_server(machine: Machine, inbox: subscriptions.SubscriptionSet, hold: float = 0.0) -> MCPServer:
    """A server whose ``mailbox`` tool lists the shared inbox after *hold* seconds, awaiting in the middle of the call."""
    server = machine.process()

    @server.tool()
    async def mailbox() -> str:
        await asyncio.sleep(hold)
        return json.dumps({"identity": token_header.current().identity, "mailbox": inbox.identity_mailbox})

    return server


async def _overlapping(server: MCPServer, *threads: str) -> list[dict]:
    async with Client(server, mode="legacy") as client:
        calls = [client.call_tool("mailbox", {}, meta={"threadId": t, "sessionId": t}) for t in threads]
        return [json.loads(r.content[0].text) for r in await asyncio.gather(*calls)]


@pytest.fixture
def inbox():
    shared = subscriptions.SubscriptionSet(session_id="16303603-01a6-4d9b-81ca-984bdd1d350a")
    identity_lease.add_identity_listener(shared.set_identity)  # what get_or_load registers for a real set
    yield shared
    identity_lease.remove_identity_listener(shared.set_identity)
    subscriptions.set_call_identity(None)


def test_the_mailbox_listing_follows_the_thread_being_served(machine: Machine, inbox) -> None:
    server = _mailbox_server(machine, inbox)
    a, b = (asyncio.run(_overlapping(server, t))[0] for t in (THREAD_A, THREAD_B))
    assert a["mailbox"] == f"mailbox/{a['identity']}" and b["mailbox"] == f"mailbox/{b['identity']}"
    assert a["identity"] != b["identity"]
    assert asyncio.run(_overlapping(server, THREAD_A))[0] == a


def test_two_overlapping_calls_each_see_the_mailbox_of_their_own_thread(machine: Machine, inbox) -> None:
    """One server process, two threads in flight at once: the shared set must not hand either one the other's address."""
    server = _mailbox_server(machine, inbox, hold=0.3)
    first, second = asyncio.run(_overlapping(server, THREAD_A, THREAD_B))
    assert first["identity"] != second["identity"]
    assert first["mailbox"] == f"mailbox/{first['identity']}", "thread A listed another thread's mailbox"
    assert second["mailbox"] == f"mailbox/{second['identity']}", "thread B listed another thread's mailbox"


def test_a_lease_notification_for_another_thread_does_not_move_the_mailbox_of_the_next_call(machine: Machine, inbox) -> None:
    """A recovery, an eviction or a shutdown of thread B's lease notifies process-wide; thread A's next call is still A's."""
    server = _mailbox_server(machine, inbox)
    asyncio.run(_overlapping(server, THREAD_B))
    a = asyncio.run(_overlapping(server, THREAD_A))[0]  # A is now the thread served last
    identity_lease._notify_identity(None)  # noqa: SLF001 — what a non-active lease's shutdown or lapse does
    again = asyncio.run(_overlapping(server, THREAD_A))[0]
    assert again["mailbox"] == a["mailbox"] == f"mailbox/{a['identity']}"


def test_outside_a_thread_call_the_set_keeps_the_identity_it_was_told(machine: Machine, inbox) -> None:
    _mailbox_server(machine, inbox)
    inbox.set_identity("i7")
    assert inbox.identity_mailbox == "mailbox/i7"


def _mailbox_or_none_server(machine: Machine, inbox: subscriptions.SubscriptionSet) -> MCPServer:
    server = machine.process()

    @server.tool()
    def mailbox() -> str:
        return json.dumps({"mailbox": inbox.identity_mailbox})

    return server


async def _listing(server: MCPServer, thread: str | None) -> str | None:
    async with Client(server, mode="legacy") as client:
        meta = {"threadId": thread, "sessionId": thread} if thread else None
        return json.loads((await client.call_tool("mailbox", {}, meta=meta)).content[0].text)["mailbox"]


def test_a_call_with_no_thread_lists_no_mailbox_and_never_the_last_bound_threads(machine: Machine, inbox) -> None:
    """The set's own identity follows whichever thread bound last; a call that names no thread must not read it."""
    server = _mailbox_or_none_server(machine, inbox)
    mine = asyncio.run(_listing(server, THREAD_A))
    assert mine and mine.startswith("mailbox/i") and inbox.identity_mailbox == mine, "the set moved to thread A"
    assert asyncio.run(_listing(server, None)) is None
    assert asyncio.run(_listing(server, THREAD_A)) == mine


def test_a_call_with_no_thread_lists_the_launcher_mailbox_when_there_is_a_launcher(machine: Machine, inbox, monkeypatch) -> None:
    launcher = IdentityLease(
        client_factory=lambda: machine.engine, config_dir=machine.tmp / "config", procs=machine.procs,
        clock=lambda: machine.now[0], client_version="1",
        process_session=ProcessSession(session_id="16303603-01a6-4d9b-81ca-984bdd1d350a", name="codex-launcher", host=HOST,
                                       pid=4001, started_at=4_001_999, proc_start=T0))
    launcher.tick()
    monkeypatch.setattr(identity_lease, "_LEASE", launcher)
    server = _mailbox_or_none_server(machine, inbox)
    mine = asyncio.run(_listing(server, THREAD_A))
    assert asyncio.run(_listing(server, None)) == f"mailbox/{launcher.identity}" != mine


def test_the_channel_waiter_is_started_in_a_context_that_carries_no_call(machine: Machine) -> None:
    """The deferred-mint path starts the waiter from a tool worker thread; the waiter task copies the context it starts
    in, so a call's thread must not ride along and pin the waiter to that thread's mailbox."""
    import contextvars  # noqa: PLC0415
    import threading  # noqa: PLC0415

    from nexus.mcp import core  # noqa: PLC0415

    seen: list[str | None] = []
    done = threading.Event()

    async def main() -> None:
        loop = asyncio.get_running_loop()

        def from_worker() -> None:
            token = thread_identity._THREAD.set(THREAD_A)  # noqa: SLF001 — a worker running a call of thread A
            try:
                core._schedule_channel_waiter(loop)  # noqa: SLF001
            finally:
                thread_identity._THREAD.reset(token)  # noqa: SLF001

        original = core._start_channel_waiter  # noqa: SLF001
        core._start_channel_waiter = lambda: (seen.append(thread_identity.current_thread()), done.set())  # noqa: SLF001
        try:
            threading.Thread(target=contextvars.copy_context().run, args=(from_worker,)).start()
            for _ in range(100):
                if done.is_set():
                    break
                await asyncio.sleep(0.02)
        finally:
            core._start_channel_waiter = original  # noqa: SLF001

    asyncio.run(main())
    assert seen == [None]


def test_a_token_that_lapsed_during_a_sleep_is_taken_up_again_at_the_next_call(machine: Machine) -> None:
    server = machine.process()
    before = _who(server, THREAD_A)
    machine.now[0] += 4000  # a sleep past the token's hour: no refresh was possible
    after = _who(server, THREAD_A)
    assert after["identity"] == before["identity"] and after["token"] != before["token"]
    starts = [c for c in machine.engine.ids_called("bind") if c[1] == "start"]
    assert len(starts) == 1 and starts[0][0] == before["identity"]
    assert len(machine.engine.ids_called("create_ephemeral")) == 1


def test_a_standalone_lease_recovers_from_a_lapse_without_a_thread(tmp_path: Path) -> None:
    """The review's S5: a process-owned identity used to lapse for good after a sleep over the token's life."""
    machine = Machine(tmp_path)
    facts = ProcessSession(session_id="16303603-01a6-4d9b-81ca-984bdd1d350a", name="example", host=HOST, pid=4001,
                           started_at=4_001_000, proc_start=T0)
    machine.procs.start(4001, T0, registry=False)
    lease = IdentityLease(client_factory=lambda: machine.engine, config_dir=tmp_path / "config", process_session=facts,
                          procs=machine.procs, clock=lambda: machine.now[0], client_version="1")
    heard: list[str | None] = []
    identity_lease.add_identity_listener(heard.append)
    try:
        assert lease.tick().pending_bound
        first = lease.identity
        machine.now[0] += 4000
        with capture_logs() as logs:
            assert lease.tick().pending_bound, "the lapse is recovered on the heartbeat that finds it"
            machine.now[0] += identity_lease.HEARTBEAT_S
            assert lease.tick().renewed
        warnings = [row for row in logs if row.get("event") == "identity_token_lapsed"]
        assert len(warnings) == 1
        assert warnings[0]["identity"] == first
        assert warnings[0]["consequence"] == identity_lease.TOKEN_LAPSED_NOTICE
        assert lease.bound and lease.identity == first and lease.process_record().token
        assert heard == [first, None, first]
    finally:
        identity_lease.remove_identity_listener(heard.append)


def test_a_lapse_the_engine_cannot_serve_is_retried_on_the_next_heartbeat(tmp_path: Path) -> None:
    from nexus.identity.bind_client import IdentityUnavailableError  # noqa: PLC0415 — only this row needs it

    machine = Machine(tmp_path)
    machine.procs.start(4001, T0, registry=False)
    facts = ProcessSession(session_id="16303603-01a6-4d9b-81ca-984bdd1d350a", name="example", host=HOST, pid=4001,
                           started_at=4_001_000, proc_start=T0)
    lease = IdentityLease(client_factory=lambda: machine.engine, config_dir=tmp_path / "config", process_session=facts,
                          procs=machine.procs, clock=lambda: machine.now[0], client_version="1")
    lease.tick()
    machine.now[0] += 4000
    machine.engine.refuse["bind"] = IdentityApiError(503, "down", "down", {})
    real = machine.engine.bind

    def flaky(*args, **kwargs):
        if args[1] == "start":
            raise IdentityUnavailableError("offline")
        return real(*args, **kwargs)

    machine.engine.bind = flaky  # type: ignore[method-assign]
    lease.tick()
    assert not lease.bound and lease.identity is not None, "kept for the retry, never a second identity beside it"
    machine.engine.bind = real  # type: ignore[method-assign]
    machine.now[0] += 60
    assert lease.tick().pending_bound and lease.bound


def test_a_standalone_lapse_the_engine_refuses_to_restart_binds_a_new_identity(tmp_path: Path) -> None:
    machine = Machine(tmp_path)
    machine.procs.start(4001, T0, registry=False)
    facts = ProcessSession(session_id="16303603-01a6-4d9b-81ca-984bdd1d350a", name="example", host=HOST, pid=4001,
                           started_at=4_001_000, proc_start=T0)
    lease = IdentityLease(client_factory=lambda: machine.engine, config_dir=tmp_path / "config", process_session=facts,
                          procs=machine.procs, clock=lambda: machine.now[0], client_version="1")
    heard: list[str | None] = []
    identity_lease.add_identity_listener(heard.append)
    try:
        lease.tick()
        first = lease.identity
        real = machine.engine.bind

        def refuse_start(*args, **kwargs):
            if args[1] == "start":
                raise IdentityApiError(409, "not_held", "the identity is ended", {})
            return real(*args, **kwargs)

        machine.engine.bind = refuse_start  # type: ignore[method-assign]
        machine.now[0] += 4000
        assert lease.tick().pending_bound
        assert lease.bound and lease.identity not in (None, first)
        assert heard == [first, None, lease.identity]
    finally:
        identity_lease.remove_identity_listener(heard.append)


def _standalone(machine: Machine, *, client_factory=None) -> IdentityLease:
    machine.procs.start(4001, T0, registry=False)
    facts = ProcessSession(session_id="16303603-01a6-4d9b-81ca-984bdd1d350a", name="example", host=HOST, pid=4001,
                           started_at=4_001_000, proc_start=T0)
    return IdentityLease(client_factory=client_factory or (lambda: machine.engine), config_dir=machine.tmp / "config",
                         process_session=facts, procs=machine.procs, clock=lambda: machine.now[0], client_version="1",
                         sleep=lambda s: None)


def test_a_thread_let_go_at_the_cap_is_closed_and_takes_its_own_identity_up_when_it_returns(machine: Machine, monkeypatch) -> None:
    """At MAX_THREADS the least recently used lease is shut down and its identity released (RDR-268 Step 8, Sam 2026-12-18),
    so another process can take it up at once (``test_codex_thread_release.py``), and this process, whose ``started_at`` per
    session is stable, takes it up again when the thread comes back: the same address, no second one (nexus-c6t9v.2.16). The
    calls that are still served keep their own identities throughout."""
    monkeypatch.setattr(thread_identity, "MAX_THREADS", 2)
    server = machine.process()
    third = "019e0000-cccc-7000-8000-000000000003"
    a = _who(server, THREAD_A)["identity"]
    b = _who(server, THREAD_B)["identity"]
    identities = thread_identity._IDENTITIES  # noqa: SLF001 — the registry the install made
    lease_a = identities.lease(THREAD_A)
    c = _who(server, third)["identity"]
    assert identities.lease(THREAD_A) is None and identities.lease(THREAD_B) is not None, "A was the least recently used"
    assert lease_a._closed and not lease_a.bound, "the evicted lease was shut down and no longer renews"  # noqa: SLF001
    assert machine.engine.records[a]["state"] == "unheld", "its identity is released for a resume, not ended"
    assert len({a, b, c}) == 3
    again = _who(server, THREAD_A)["identity"]
    assert again == a, "the same process: the thread's own identity, not a new one"
    assert len(machine.engine.ids_called("create_ephemeral")) == 3, "one per thread, none for the return"
    assert _who(server, third)["identity"] == c, "a thread that stayed in the cap keeps its identity"
    assert identities.lease(THREAD_B) is None, "B became the least recently used when A returned"


def test_a_lapsed_lease_that_was_superseded_is_not_recovered_by_a_heartbeat(tmp_path: Path) -> None:
    """A lease another process took over stays dropped: starting it again would put two servers on one identity."""
    machine = Machine(tmp_path)
    lease = _standalone(machine)
    lease.tick()
    machine.now[0] += 4000  # the token lapsed
    lease._token_lapsed = True  # noqa: SLF001 — the state a refresh that found the lapse leaves behind
    lease.superseded = True
    first = lease.identity
    before = len(machine.engine.ids_called("bind"))
    report = lease.tick()
    assert not report.pending_bound and lease.superseded and lease.identity == first
    assert len(machine.engine.ids_called("bind")) == before, "no start was sent for a superseded identity"


def test_a_call_waits_no_more_than_once_per_backoff_for_an_engine_that_is_down(tmp_path: Path) -> None:
    """With the engine down every call used to pay a connect attempt and queue behind the others on the tick lock."""
    from nexus.identity.bind_client import IdentityUnavailableError  # noqa: PLC0415 — only this row needs it

    machine = Machine(tmp_path)
    attempts = [0]
    down = [True]

    def factory():
        attempts[0] += 1
        if down[0]:
            raise IdentityUnavailableError("engine down")
        return machine.engine

    lease = _standalone(machine, client_factory=factory)
    for _ in range(10):
        lease.ensure_live()
    assert attempts[0] == 1, "ten calls in one moment made one attempt"
    machine.now[0] += identity_lease.ENSURE_RETRY_S + 1
    lease.ensure_live()
    assert attempts[0] == 2, "a later call tries again"
    down[0] = False
    machine.now[0] += identity_lease.ENSURE_RETRY_S + 1
    lease.ensure_live()
    assert lease.bound, "and binds as soon as the engine is back"
    calls = attempts[0]
    lease.ensure_live()
    assert attempts[0] == calls, "a lease that is live makes no attempt at all"


def test_calls_that_arrive_together_make_one_attempt_while_the_engine_is_down(tmp_path: Path) -> None:
    import threading  # noqa: PLC0415

    from nexus.identity.bind_client import IdentityUnavailableError  # noqa: PLC0415

    machine = Machine(tmp_path)
    attempts = [0]
    gate = threading.Event()

    def factory():
        attempts[0] += 1
        gate.wait(2)  # the first caller is slow to fail, so the others queue behind it
        raise IdentityUnavailableError("engine down")

    lease = _standalone(machine, client_factory=factory)
    workers = [threading.Thread(target=lease.ensure_live) for _ in range(6)]
    for worker in workers:
        worker.start()
    gate.set()
    for worker in workers:
        worker.join(5)
    assert attempts[0] == 1


class _FakeLease:
    """The part of a lease the registry touches."""

    bound = True

    def __init__(self, thread_id: str) -> None:
        self.thread_id, self.closed = thread_id, False
        self.identity = f"i-{thread_id}"

    def ensure_live(self) -> None:
        pass

    def due(self) -> bool:
        return False

    def tick(self) -> None:
        pass

    def shutdown(self, wait_for_claude: bool = True, release: bool = False) -> None:
        self.closed = True


def _thread(n: int) -> str:
    return f"019e0000-{n:04x}-7000-8000-{n:012x}"


def test_a_lease_asked_for_after_shutdown_is_never_built() -> None:
    """A lease built after the registry was shut down would never be shut down: nothing holds the registry any more."""
    built: list[str] = []

    def build(thread_id: str) -> _FakeLease:
        built.append(thread_id)
        return _FakeLease(thread_id)

    identities = thread_identity.ThreadIdentities(build, host="codex", build_scratch=FakeScratch, drain=lambda s, st: None)
    identities.shutdown()
    assert identities.ensure(THREAD_A) is None
    assert built == [] and identities.lease(THREAD_A) is None


def test_a_thread_with_a_call_in_flight_is_not_let_go_and_the_cap_holds_again_once_it_ends(machine: Machine) -> None:
    """The reviewer's scenario on a shared server: thread A's call stays open while 16 other threads are served one after
    another. A's lease record stays the same object throughout, and once A's call ends the cap holds."""
    server = machine.process()
    seen: dict[str, str] = {}

    @server.tool()
    async def hold() -> str:
        seen["before"] = token_header.current().identity
        started.set()
        await release_gate.wait()
        seen["after"] = token_header.current().identity
        return "done"

    async def scenario() -> None:
        global started, release_gate  # noqa: PLW0603 — the tool above reads them
        started, release_gate = asyncio.Event(), asyncio.Event()
        identities = thread_identity._IDENTITIES  # noqa: SLF001
        async with Client(server, mode="legacy") as client:
            slow = asyncio.ensure_future(client.call_tool("hold", {}, meta={"threadId": THREAD_A, "sessionId": THREAD_A}))
            await started.wait()
            lease_a = identities.lease(THREAD_A)
            assert lease_a is not None
            for n in range(1, 17):
                other = _thread(n)
                assert not (await client.call_tool("whoami", {}, meta={"threadId": other, "sessionId": other})).is_error
                assert identities.lease(THREAD_A) is lease_a, f"A was let go while its call was open (after {n} others)"
            release_gate.set()
            assert not (await slow).is_error
            assert identities.lease(THREAD_A) is lease_a, "A's identity stayed with it, though it is the oldest of 17"
            assert len(identities._leases) <= thread_identity.MAX_THREADS  # noqa: SLF001

    asyncio.run(scenario())
    assert seen["before"] == seen["after"], "a token lookup late in the call found another identity"
    assert len(thread_identity._IDENTITIES._leases) == thread_identity.MAX_THREADS  # noqa: SLF001


class _T1:
    """The part of a T1 store the subscription cache reads and writes."""

    def __init__(self) -> None:
        self.entries: list[dict] = []

    def list_entries(self) -> list[dict]:
        return list(self.entries)

    def put(self, content: str, tags: str) -> None:
        self.entries.append({"id": str(len(self.entries)), "content": content, "tags": tags})

    def delete(self, entry_id: str) -> None:
        self.entries = [e for e in self.entries if e["id"] != entry_id]


@pytest.fixture
def clean_subscription_cache():
    subscriptions.reset_cache()
    yield
    subscriptions.reset_cache()


def _cached(thread_id: str, t1: _T1 | None = None) -> subscriptions.SubscriptionSet:
    return subscriptions.get_or_load(t1 or _T1(), thread_identity.thread_session_id(thread_id), store_factory=lambda: None)


def _is_cached(thread_id: str) -> bool:
    return thread_identity.thread_session_id(thread_id) in subscriptions._CACHE  # noqa: SLF001


def test_a_subscription_set_is_kept_while_its_thread_has_a_call_in_flight(clean_subscription_cache) -> None:
    identities = thread_identity.ThreadIdentities(None, host="codex", build_scratch=FakeScratch, drain=lambda s, st: None)
    threads = [THREAD_A, *(_thread(n) for n in range(1, 17))]
    for thread_id in threads:
        _cached(thread_id)
        identities.pin(thread_id)
        identities.ensure(thread_id)
    assert all(_is_cached(t) for t in threads), "17 sets are held, every thread has a call in flight, and none was dropped"
    identities.unpin(THREAD_A)
    assert not _is_cached(THREAD_A), "once A's call ends, the set the cap held back is dropped"
    assert all(_is_cached(t) for t in threads[1:])


def test_the_idle_thread_goes_first_when_the_oldest_has_a_call_in_flight(clean_subscription_cache) -> None:
    identities = thread_identity.ThreadIdentities(None, host="codex", build_scratch=FakeScratch, drain=lambda s, st: None)
    identities.pin(THREAD_A)
    for thread_id in [THREAD_A, *(_thread(n) for n in range(1, 17))]:
        _cached(thread_id)
        identities.ensure(thread_id)
    assert _is_cached(THREAD_A) and not _is_cached(_thread(1)), "the oldest idle set went, not A's"


class _SlowLease(_FakeLease):
    """A lease whose shutdown waits: the release of an evicted thread, paused part way."""

    def __init__(self, thread_id: str, paused: threading.Event, go: threading.Event) -> None:
        super().__init__(thread_id)
        self._paused, self._go = paused, go

    def shutdown(self, wait_for_claude: bool = True, release: bool = False) -> None:
        self._paused.set()
        assert self._go.wait(10)
        super().shutdown(wait_for_claude, release)


def test_the_release_of_an_evicted_thread_never_drops_the_set_it_loaded_after_coming_back(
        monkeypatch: pytest.MonkeyPatch, clean_subscription_cache) -> None:
    """The reviewer's interleaving: idle thread A is let go and its lease shutdown pauses; A comes back and loads a
    subscription set of its own, with a change T1 does not hold yet; the paused release then runs. It tears down the
    set that went out, not the one A holds now, so the next call does not reload the old list from T1."""
    monkeypatch.setattr(thread_identity, "MAX_THREADS", 2)
    paused, go = threading.Event(), threading.Event()
    built: list[str] = []

    def build(thread_id: str) -> _FakeLease:
        built.append(thread_id)
        return _SlowLease(thread_id, paused, go) if thread_id == THREAD_A and built.count(THREAD_A) == 1 else _FakeLease(thread_id)

    identities = thread_identity.ThreadIdentities(build, host="codex", build_scratch=FakeScratch, drain=lambda s, st: None)
    t1 = _T1()
    outgoing = _cached(THREAD_A, t1)
    identities.ensure(THREAD_A)
    identities.ensure(_thread(1))
    evictor = threading.Thread(target=identities.ensure, args=(_thread(2),))  # A is the least recently used: it goes
    evictor.start()
    assert paused.wait(5), "A's lease shutdown is under way and has not finished"
    returned = _cached(THREAD_A, t1)  # A comes back: a call loads its set again
    assert returned is not outgoing
    returned.subscribe("board/changed-since-t1", templates=[])
    go.set()
    evictor.join(5)
    assert not evictor.is_alive()
    assert subscriptions._CACHE.get(thread_identity.thread_session_id(THREAD_A)) is returned, "the paused release dropped A's new set"  # noqa: SLF001
    assert outgoing._identity_listener is None  # noqa: SLF001 — the set that went out is torn down
    assert returned.board_topics() == ["board/changed-since-t1"]


def test_a_thread_leases_identity_changes_reach_only_its_own_threads_set(tmp_path: Path) -> None:
    """Letting one thread's lease go tells None to the sets listening for that thread, not to every other thread's set."""
    machine = Machine(tmp_path)
    facts = ProcessSession(session_id="16303603-01a6-4d9b-81ca-984bdd1d350a", name="example", host=HOST, pid=4001,
                           started_at=4_001_000, proc_start=T0)
    machine.procs.start(4001, T0, registry=False)
    lease = IdentityLease(client_factory=lambda: machine.engine, config_dir=tmp_path / "config", process_session=facts,
                          procs=machine.procs, clock=lambda: machine.now[0], client_version="1", notify_scope="thread-a")
    own: list[str | None] = []
    other: list[str | None] = []
    everyone: list[str | None] = []
    identity_lease.add_identity_listener(own.append, scope="thread-a")
    identity_lease.add_identity_listener(other.append, scope="thread-b")
    identity_lease.add_identity_listener(everyone.append)
    try:
        lease.tick()
        first = lease.identity
        lease.shutdown(wait_for_claude=False)
        assert own[0] == first and own[-1] is None, own
        assert everyone == own, "a listener with no scope hears every lease"
        assert other == [], "another thread's set was told this thread's lease let go"
        identity_lease._notify_identity("i99")  # noqa: SLF001 — the process's own lease has no scope: everyone hears it
        assert other == ["i99"]
    finally:
        for callback in (own.append, other.append, everyone.append):
            identity_lease.remove_identity_listener(callback)
    assert own.append not in identity_lease._LISTENER_SCOPES and other.append not in identity_lease._LISTENER_SCOPES  # noqa: SLF001


def _context(thread_id: str) -> object:
    from types import SimpleNamespace  # noqa: PLC0415

    return SimpleNamespace(params={"_meta": {"threadId": thread_id, "sessionId": thread_id}})


def _registry() -> thread_identity.ThreadIdentities:
    return thread_identity.ThreadIdentities(None, host="codex", build_scratch=FakeScratch, drain=lambda s, st: None)


def _idle(identities: thread_identity.ThreadIdentities) -> bool:
    return not identities._busy and not identities._active  # noqa: SLF001


def test_a_call_that_hangs_and_is_cancelled_leaves_no_pin_and_no_scratch_user() -> None:
    identities = _registry()
    started = asyncio.Event()

    async def hang(_ctx: object) -> str:
        assert identities._busy[THREAD_A] == 1 and identities._active  # noqa: SLF001 — pinned while it runs
        assert thread_identity.current_thread() == THREAD_A
        started.set()
        await asyncio.Event().wait()
        return "never"

    async def scenario() -> None:
        call = asyncio.ensure_future(thread_identity._bound_call(identities, _context(THREAD_A), hang))  # noqa: SLF001
        await started.wait()
        call.cancel()
        with pytest.raises(asyncio.CancelledError):
            await call
        assert thread_identity.current_thread() is None, "the call's thread was left in the context"

    asyncio.run(scenario())
    assert _idle(identities), (dict(identities._busy), dict(identities._active))  # noqa: SLF001


def test_a_call_that_raises_leaves_no_pin_and_no_scratch_user() -> None:
    identities = _registry()

    async def boom(_ctx: object) -> str:
        raise ValueError("the tool failed")

    async def scenario() -> None:
        for _ in range(2):
            with pytest.raises(ValueError, match="the tool failed"):
                await thread_identity._bound_call(identities, _context(THREAD_A), boom)  # noqa: SLF001

    asyncio.run(scenario())
    assert _idle(identities)


def test_a_thread_whose_lease_cannot_be_built_still_leaves_no_pin() -> None:
    def broken(_thread_id: str) -> None:
        raise RuntimeError("engine down")

    identities = thread_identity.ThreadIdentities(broken, host="codex", build_scratch=FakeScratch, drain=lambda s, st: None)

    async def ok(_ctx: object) -> str:
        return "served"

    assert asyncio.run(thread_identity._bound_call(identities, _context(THREAD_A), ok)) == "served"  # noqa: SLF001
    assert _idle(identities)


def test_a_slow_lease_build_does_not_stall_the_pin_of_another_thread() -> None:
    """pin and unpin run on the event loop; the registry lock must not be held across an engine call."""
    building, finish = threading.Event(), threading.Event()
    built: list[str] = []

    def slow(thread_id: str) -> _FakeLease:
        built.append(thread_id)
        building.set()
        assert finish.wait(10)
        return _FakeLease(thread_id)

    identities = thread_identity.ThreadIdentities(slow, host="codex", build_scratch=FakeScratch, drain=lambda s, st: None)
    first = threading.Thread(target=identities.ensure, args=(THREAD_A,))
    second = threading.Thread(target=identities.ensure, args=(THREAD_A,))  # the same thread again: it waits, never builds twice
    first.start()
    assert building.wait(5)
    second.start()
    other = threading.Thread(target=lambda: (identities.pin(THREAD_B), identities.unpin(THREAD_B)))
    other.start()
    other.join(2)
    stalled = other.is_alive()
    finish.set()
    first.join(5)
    second.join(5)
    other.join(5)
    assert not stalled, "pin of another thread waited for A's lease to be built"
    assert built == [THREAD_A], "two calls of one thread made two leases"
    assert identities.lease(THREAD_A) is not None


def test_a_lease_that_finishes_building_after_shutdown_is_shut_down_not_kept() -> None:
    building, finish = threading.Event(), threading.Event()
    made: list[_FakeLease] = []

    def slow(thread_id: str) -> _FakeLease:
        building.set()
        assert finish.wait(10)
        made.append(_FakeLease(thread_id))
        return made[0]

    identities = thread_identity.ThreadIdentities(slow, host="codex", build_scratch=FakeScratch, drain=lambda s, st: None)
    result: list[object] = []
    worker = threading.Thread(target=lambda: result.append(identities.ensure(THREAD_A)))
    worker.start()
    assert building.wait(5)
    identities.shutdown()
    finish.set()
    worker.join(5)
    assert result == [None] and made[0].closed and identities.lease(THREAD_A) is None


def test_mailbox_peek_returns_while_the_first_bind_is_stalled_and_recovers(monkeypatch) -> None:
    """GH-1711: the prompt deadline includes identity setup before the mailbox tool runs."""
    from types import SimpleNamespace  # noqa: PLC0415

    from nexus.mcp import mail_peek  # noqa: PLC0415

    finish = threading.Event()
    bind_calls: list[str] = []
    reference = "a" * 64

    def slow(thread_id: str) -> _FakeLease:
        assert finish.wait(5), "the test never released the bind"
        return _FakeLease(thread_id)

    identities = thread_identity.ThreadIdentities(slow, host="codex")
    ensure = identities.ensure

    def count_bind(thread_id: str) -> _FakeLease:
        bind_calls.append(thread_id)
        return ensure(thread_id)

    monkeypatch.setattr(identities, "ensure", count_bind)
    ctx = SimpleNamespace(params={"name": "mailbox_peek", "_meta": {"threadId": THREAD_A}})

    async def peek(_ctx: object) -> str:
        return mail_peek.peek(mail_peek.Deps(
            scope=lambda: THREAD_A,
            token=lambda: identities.lease(THREAD_A),
            capability=lambda _timeout: True,
            read=lambda _payload, _timeout: {"messages": [{
                "id": reference, "created_at": "2026-12-15T12:00:00Z", "from": "i12", "sender_session": None,
            }]},
            identity_of=lambda: lambda _session: "",
        ))

    async def scenario() -> None:
        try:
            responses = await asyncio.wait_for(asyncio.gather(
                thread_identity._bound_call(identities, ctx, peek),  # noqa: SLF001
                thread_identity._bound_call(identities, ctx, peek),  # noqa: SLF001
            ), timeout=1)
            assert responses == [mail_peek.response(mail_peek.NOTICE_UNCHECKED)] * 2
            assert bind_calls == [THREAD_A], "concurrent prompt hooks share one bind worker"
            assert identities._busy[THREAD_A] == 1  # noqa: SLF001 — only the still-running bind holds a pin
        finally:
            finish.set()
        monkeypatch.setattr(mail_peek, "READ_DEADLINE_S", 1.5)
        warm = await thread_identity._bound_call(identities, ctx, peek)  # noqa: SLF001
        assert mail_peek.REFERENCE_PREFIX + reference in warm

    mail_peek.reset_for_tests()
    monkeypatch.setattr(mail_peek, "READ_DEADLINE_S", 0.1)
    try:
        asyncio.run(scenario())
        assert _idle(identities)
    finally:
        identities.shutdown()
        mail_peek.reset_for_tests()


def test_a_failed_peek_bind_leaves_no_stale_entry_and_the_next_peek_binds_again() -> None:
    """GH-1711: a bind that raises releases its waiters, drops its in-flight entry and unpins, so the next peek of the
    thread starts a fresh bind instead of joining a finished one."""
    attempts: list[str] = []

    def build(thread_id: str) -> _FakeLease:
        attempts.append(thread_id)
        if len(attempts) == 1:
            raise RuntimeError("engine refused the bind")
        return _FakeLease(thread_id)

    identities = thread_identity.ThreadIdentities(build, host="codex")

    async def run() -> None:
        await identities.ensure_for_call(THREAD_A, time.monotonic() + 5)
        assert THREAD_A not in identities._peek_binds and identities.lease(THREAD_A) is None
        await identities.ensure_for_call(THREAD_A, time.monotonic() + 5)

    asyncio.run(run())
    assert attempts == [THREAD_A, THREAD_A], "the second peek joined the failed bind instead of binding again"
    assert identities.lease(THREAD_A) is not None and THREAD_A not in identities._peek_binds
    assert identities._busy[THREAD_A] == 0, "the failed bind left its pin"


def test_a_stalled_peek_bind_counts_toward_the_breaker_and_an_open_breaker_skips_the_bind_wait(monkeypatch) -> None:
    """GH-1711 review: a cold thread against a silent engine must reach the mailbox breaker like any other failure. Each
    prompt whose bind is still running at the deadline counts once; after BREAKER_FAILURES of them the breaker is open
    and the next prompt does not wait on the bind at all."""
    from types import SimpleNamespace  # noqa: PLC0415

    from nexus.mcp import mail_peek  # noqa: PLC0415

    finish = threading.Event()

    def stalled(thread_id: str) -> _FakeLease:
        assert finish.wait(10), "the test never released the bind"
        return _FakeLease(thread_id)

    identities = thread_identity.ThreadIdentities(stalled, host="codex")
    ctx = SimpleNamespace(params={"name": "mailbox_peek", "_meta": {"threadId": THREAD_A}})
    reads: list[object] = []

    async def peek(_ctx: object) -> str:
        return mail_peek.peek(mail_peek.Deps(
            scope=lambda: THREAD_A, token=lambda: identities.lease(THREAD_A), capability=lambda _t: True,
            read=lambda payload, _t: reads.append(payload) or {"messages": []}, identity_of=lambda: lambda _s: ""))

    async def scenario() -> list[float]:
        took: list[float] = []
        try:
            for _ in range(mail_peek.BREAKER_FAILURES + 1):
                start = time.monotonic()
                got = await thread_identity._bound_call(identities, ctx, peek)  # noqa: SLF001
                took.append(time.monotonic() - start)
                assert got == mail_peek.response(mail_peek.NOTICE_UNCHECKED)
        finally:
            finish.set()
        return took

    mail_peek.reset_for_tests()
    monkeypatch.setattr(mail_peek, "READ_DEADLINE_S", 0.5)
    try:
        took = asyncio.run(scenario())
        assert mail_peek._STATE.open_until > time.monotonic(), "three timed-out binds did not open the breaker"  # noqa: SLF001
        assert all(t >= 0.45 for t in took[:-1]), took
        assert took[-1] < 0.25, f"an open breaker still waited on the bind: {took}"
        assert reads == []
    finally:
        identities.shutdown()
        mail_peek.reset_for_tests()
