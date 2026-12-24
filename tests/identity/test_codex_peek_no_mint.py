# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: client
# guards: nexus-fban1; src/nexus/mcp/thread_identity.py; src/nexus/mcp/identity_lease.py; src/nexus/mcp/mail_peek.py
"""A Codex thread's prompt-time mail look never creates an identity (RDR-268, nexus-fban1).

The Codex plugin's ``UserPromptSubmit`` hook calls ``mailbox_peek`` before every prompt. Each one-shot ``codex exec`` run is a
new thread, so a look that bound like any other call left one identity per run behind. A thread binds on its first nexus tool
call; a look takes up only the identity the thread's session already has, live, and otherwise says nothing. Tenant-free: the
fake engine, the fake process table and the fixed clock of ``Machine``."""
from __future__ import annotations

import json
import threading
from pathlib import Path

import anyio
import pytest
from mcp import Client
from mcp.server.mcpserver import MCPServer

from nexus.identity.bind_client import IdentityUnavailableError
from nexus.mcp import identity_lease, thread_identity
from nexus.mcp import mail_peek as mp
from nexus.mcp.identity_lease import IdentityLease, ProcessSession
from tests._mcp_inproc import call_tool
from tests.identity.codex_machine import THREAD_A, THREAD_B, Machine, T0, release
from tests.identity.fakes import HOST

REF = "a" * 64
MAIL = {"id": REF, "created_at": "2026-12-24T10:00:00.000001Z", "from": "i12", "sender_session": None}
SID = thread_identity.thread_session_id(THREAD_A)


@pytest.fixture
def machine(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(thread_identity, "POLL_S", 3600.0)   # no heartbeat thread: a test ticks the lease itself
    mp.reset_for_tests()
    machine = Machine(tmp_path)
    yield machine
    release(machine)
    mp.reset_for_tests()


def _meta(thread: str) -> dict:
    return {"threadId": thread, "sessionId": thread}


def _call(server: MCPServer, tool: str, thread: str = THREAD_A) -> str:
    result = call_tool(server, tool, meta=_meta(thread))
    assert not result.is_error, result.content
    return result.content[0].text if result.content else ""


def _who(server: MCPServer, thread: str = THREAD_A) -> dict:
    return json.loads(_call(server, "whoami", thread))


def _look(server: MCPServer, thread: str = THREAD_A) -> str:
    """What the prompt hook is told: the added context, "" for nothing to say."""
    text = _call(server, "mailbox_peek", thread)
    return json.loads(text)["hookSpecificOutput"]["additionalContext"] if text else ""


def _lease(thread: str = THREAD_A) -> IdentityLease | None:
    return thread_identity._IDENTITIES.lease(thread)  # noqa: SLF001 — the registry the install made


class _OneBeat:
    """Stands in for the heartbeat thread's stop event: one wait that says go on, then stop."""

    def __init__(self) -> None:
        self.waits = 0

    def wait(self, _timeout: float) -> bool:
        self.waits += 1
        return self.waits > 1


def _heartbeat(monkeypatch) -> None:
    """One beat of the registry's own heartbeat loop, on this thread: what the heartbeat thread does every ``POLL_S``."""
    identities = thread_identity._IDENTITIES  # noqa: SLF001
    beat = _OneBeat()
    with monkeypatch.context() as patch:
        patch.setattr(identities, "_stop", beat)
        identities._run()  # noqa: SLF001
    assert beat.waits == 2, "the loop body ran once"


class _WaitSeen:
    """One of a lease's locks, recording that somebody had to wait for it."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.waiting = threading.Event()

    def __enter__(self) -> None:
        if not self._lock.acquire(blocking=False):
            self.waiting.set()
            self._lock.acquire()

    def __exit__(self, *exc: object) -> None:
        self._lock.release()

    def acquire(self, blocking: bool = True, timeout: float = -1) -> bool:
        return self._lock.acquire(blocking, timeout)   # the shutdown's bounded take of the tick lock

    def release(self) -> None:
        self._lock.release()


def _born_of_a_look(machine: Machine) -> IdentityLease:
    """The thread's lease as a look builds it, on its own: no registry and no heartbeat thread."""
    with identity_lease.resume_only():
        return IdentityLease(client_factory=lambda: machine.engine, config_dir=machine.tmp / "config", procs=machine.procs,
                             clock=lambda: machine.now[0], client_version="1",
                             process_session=ProcessSession(session_id=SID, name="codex-019e0000", host=HOST, pid=4001,
                                                            started_at=4_001_000, proc_start=T0, resumable=True))


def _look_at(lease: IdentityLease) -> None:
    with identity_lease.resume_only():
        lease.ensure_live()


def _unreachable_index(machine: Machine, monkeypatch) -> list[str]:
    """The session index cannot be reached; the list grows by one at each attempt."""
    asked: list[str] = []

    def unreachable(session_id: str):
        asked.append(session_id)
        raise IdentityUnavailableError("the engine cannot be reached")

    monkeypatch.setattr(machine.engine, "session", unreachable)
    return asked


def _slow_index(machine: Machine, monkeypatch) -> tuple[threading.Event, threading.Event]:
    """Hold the first session-index lookup until the second event is set; the first is set when it has started."""
    asking, answer = threading.Event(), threading.Event()
    real = machine.engine.session

    def slow(session_id: str):
        if not asking.is_set():
            asking.set()
            assert answer.wait(10)
        return real(session_id)

    monkeypatch.setattr(machine.engine, "session", slow)
    return asking, answer


def _creates(machine: Machine) -> int:
    """Identities the engine was asked to make (the fake's ``create_thread`` and ``replace_thread`` both land here)."""
    return len(machine.engine.ids_called("create_ephemeral"))


def test_a_look_at_a_thread_with_no_identity_says_nothing_and_creates_none(machine: Machine) -> None:
    server = machine.process()
    machine.mail.append(dict(MAIL))
    assert [_look(server) for _ in range(3)] == ["", "", ""], "no mail, not the could-not-check notice"
    assert _creates(machine) == 0 and machine.engine.records == {} and machine.engine.sessions == {}
    assert machine.read_tokens == [], "there is no mailbox to read"


def test_a_heartbeat_never_creates_the_identity_a_look_did_not(machine: Machine) -> None:
    """The look leaves a lease in the registry, which the heartbeat thread ticks when it is due."""
    server = machine.process()
    _look(server)
    lease = _lease()
    assert not lease.due(), "nothing to keep alive: the heartbeat does not ask"
    machine.now[0] += 10 * identity_lease.HEARTBEAT_S
    assert not lease.due()
    lease.tick()   # what the heartbeat runs, were it to run
    assert _creates(machine) == 0 and not lease.bound


def test_the_first_tool_call_right_after_a_look_creates_the_identity_once(machine: Machine) -> None:
    """The look's answer sets no retry back-off: the clock does not move here, so a back-off would leave the call unbound."""
    server = machine.process()
    _look(server)
    first = _who(server)
    assert first["identity"], "the first real call binds at once"
    assert _who(server)["identity"] == first["identity"] and _creates(machine) == 1
    machine.mail.append(dict(MAIL))
    shown = _look(server)
    assert shown.count(mp.REFERENCE_PREFIX) == 1 and REF in shown, "a thread that has its identity gets its mail"


def test_a_look_in_a_new_process_takes_the_threads_identity_up_and_shows_its_mail(machine: Machine) -> None:
    before = _who(machine.process())
    machine.exit(4001)
    machine.mail.append(dict(MAIL))
    server = machine.process()
    shown = _look(server)
    assert shown.count(mp.REFERENCE_PREFIX) == 1 and REF in shown, shown
    assert _who(server)["identity"] == before["identity"] and _creates(machine) == 1


def test_an_identity_a_look_took_up_is_renewed_like_any_other(machine: Machine) -> None:
    before = _who(machine.process())
    machine.exit(4001)
    server = machine.process()
    assert _look(server) == ""                       # taken up by the look alone: no tool call in this process
    assert _lease().bound and _lease().identity == before["identity"]
    machine.now[0] += identity_lease.HEARTBEAT_S + 1
    assert _lease().due(), "the heartbeat keeps what a look took up"


def test_a_look_that_found_nothing_looks_again_at_the_next_prompt(machine: Machine) -> None:
    server = machine.process()
    assert _look(server) == ""
    theirs = machine.engine.create_thread("codex-other", {"session_id": SID, "host": HOST, "pid": 999, "started_at": 999,
                                                          "proc_start": T0})   # another process bound it, and is gone
    machine.mail.append(dict(MAIL))
    shown = _look(server)
    assert shown.count(mp.REFERENCE_PREFIX) == 1, shown
    assert _who(server)["identity"] == theirs["id"] and _creates(machine) == 1, "taken up, none created here"


def _end(machine: Machine, identity: str) -> None:
    machine.engine.records[identity].update(state="ended", holder=None)


def _release_seat(machine: Machine, identity: str) -> None:
    machine.engine.promote(identity, "a-seat")
    machine.engine.records[identity].update(state="unheld", holder=None)


@pytest.mark.parametrize("let_go", [_end, _release_seat], ids=["ended-identity", "released-seat"])
def test_a_look_never_replaces_the_identity_the_session_index_still_names(machine: Machine, let_go) -> None:
    old = _who(machine.process())["identity"]
    machine.exit(4001)
    let_go(machine, old)
    server = machine.process()
    assert _look(server) == ""
    assert not _lease().due()
    _lease().tick()
    assert _creates(machine) == 1 and not _lease().bound, "neither the look nor a heartbeat replaces it"
    fresh = _who(server)["identity"]
    assert fresh not in (None, old) and _creates(machine) == 2, "the first real call replaces it, as before"


def test_a_lease_born_of_a_look_whose_identity_ends_under_it_creates_no_replacement(machine: Machine) -> None:
    """The in-process recovery of a lapsed token falls back to a fresh bind when the engine will not start the identity again."""
    old = _who(machine.process())["identity"]
    machine.exit(4001)
    server = machine.process()
    assert _look(server) == ""                       # resumed, no mail
    assert _lease().bound and _lease().identity == old
    _end(machine, old)
    machine.now[0] += 4000                           # past the token's life
    assert _look(server) == ""
    _lease().tick()
    assert _creates(machine) == 1 and not _lease().bound


def test_a_look_creates_no_replacement_even_for_a_thread_that_has_called_a_tool(machine: Machine, monkeypatch) -> None:
    server = machine.process()
    old = _who(server)["identity"]
    _end(machine, old)
    machine.now[0] += 4000                           # past the token's life: the look meets the lapse first
    assert _look(server) == ""
    assert _creates(machine) == 1 and not _lease().bound
    machine.now[0] += 2 * identity_lease.HEARTBEAT_S
    assert not _lease().due(), "the look found nothing to take up: the heartbeat does not ask"
    _heartbeat(monkeypatch)
    _lease().tick()   # a heartbeat that had already passed due() when the look ran
    assert _creates(machine) == 1 and not _lease().bound, "only another tool call replaces it"
    assert _who(server)["identity"] not in (None, old) and _creates(machine) == 2, "the next tool call replaces it"


def test_a_lease_that_cannot_be_resumed_is_not_held_back_by_a_look(machine: Machine) -> None:
    with identity_lease.resume_only():
        lease = IdentityLease(client_factory=lambda: machine.engine, config_dir=machine.tmp / "config", procs=machine.procs,
                              clock=lambda: machine.now[0], client_version="1",
                              process_session=ProcessSession(session_id=SID, name="codex-019e0000", host=HOST, pid=4001,
                                                             started_at=4_001_000, proc_start=T0, resumable=False))
        lease.ensure_live()
    assert lease.bound and _creates(machine) == 1
    lease.shutdown(wait_for_claude=False)


def test_threads_that_were_only_looked_at_take_no_identity_slot(machine: Machine, monkeypatch) -> None:
    """A ``codex exec`` run or a prompt-only thread holds nothing to release, so it must not push a working thread out."""
    monkeypatch.setattr(thread_identity, "MAX_THREADS", 2)
    server = machine.process()
    first, second = _who(server, THREAD_A)["identity"], _who(server, THREAD_B)["identity"]
    looked = [f"019e0000-cccc-7000-8000-00000000000{n}" for n in range(1, 5)]
    for thread in looked:
        assert _look(server, thread) == ""
    assert thread_identity._IDENTITIES.wait_releases()  # noqa: SLF001
    assert _lease(THREAD_A) is not None and _lease(THREAD_B) is not None, "the two threads that work keep their leases"
    assert {machine.engine.records[first]["state"], machine.engine.records[second]["state"]} == {"live"}
    assert {THREAD_A, THREAD_B} <= set(thread_identity._IDENTITIES._served), "and their subscription sets"  # noqa: SLF001
    assert sum(_lease(thread) is not None for thread in looked) <= 2, "looked-at threads are bounded too"
    assert _creates(machine) == 2


def test_an_engine_that_cannot_be_asked_keeps_the_could_not_check_notice(machine: Machine, monkeypatch) -> None:
    server = machine.process()
    real = machine.engine.session

    def unreachable(session_id: str):
        raise IdentityUnavailableError("the engine cannot be reached")

    monkeypatch.setattr(machine.engine, "session", unreachable)
    assert _look(server) == mp.NOTICE_UNCHECKED, "not known to have no identity"
    monkeypatch.setattr(machine.engine, "session", real)
    machine.now[0] += identity_lease.ENSURE_RETRY_S + 1
    assert _look(server) == ""
    assert _creates(machine) == 0


def test_a_tool_call_that_arrives_while_a_looks_lookup_is_in_flight_still_creates_the_identity(machine: Machine, monkeypatch) -> None:
    """The look and the call share the thread's lease. The call asks for the identity while the look is still asking the index."""
    asking, answer = _slow_index(machine, monkeypatch)
    lease = _born_of_a_look(machine)
    queued = lease._ensure_lock = _WaitSeen()  # noqa: SLF001
    looking = threading.Thread(target=_look_at, args=(lease,))
    looking.start()
    assert asking.wait(5)
    calling = threading.Thread(target=lease.ensure_live)
    calling.start()
    assert queued.waiting.wait(5), "the call is queued behind the look before the look answers"
    answer.set()
    looking.join(5)
    calling.join(5)
    assert lease.bound and _creates(machine) == 1
    lease.shutdown(wait_for_claude=False)


@pytest.mark.parametrize("a_look_failed", [True, False], ids=["after-a-failed-look", "before-the-looks-first-tick"])
def test_a_heartbeat_in_flight_does_not_take_back_what_a_tool_call_asked_for(machine: Machine, monkeypatch, a_look_failed: bool) -> None:
    """The heartbeat of a lease born of a look ticks it while it still has nothing: after a look whose lookup failed, or before
    the look's own first tick. A call that arrives while that tick is asking the index must still bind."""
    lease = _born_of_a_look(machine)
    if a_look_failed:
        with monkeypatch.context() as patch:
            _unreachable_index(machine, patch)
            _look_at(lease)
        assert not lease.bound
        machine.now[0] += identity_lease.ENSURE_RETRY_S + 1
    asking, answer = _slow_index(machine, monkeypatch)
    queued = lease._tick_lock = _WaitSeen()  # noqa: SLF001
    beating = threading.Thread(target=lease.tick)
    beating.start()
    assert asking.wait(5)
    calling = threading.Thread(target=lease.ensure_live)
    calling.start()
    assert queued.waiting.wait(5), "the call is waiting for the heartbeat's tick"
    answer.set()
    beating.join(5)
    calling.join(5)
    assert lease.bound and _creates(machine) == 1
    lease.shutdown(wait_for_claude=False)


def test_a_tool_call_does_not_wait_out_the_back_off_a_failed_look_set(machine: Machine, monkeypatch) -> None:
    server = machine.process()
    with monkeypatch.context() as patch:
        asked = _unreachable_index(machine, patch)
        assert [_look(server), _look(server)] == [mp.NOTICE_UNCHECKED] * 2
        assert len(asked) == 1, "another prompt does wait it out"
    assert _who(server)["identity"], "the tool call asks at once"
    assert _creates(machine) == 1


def test_a_tool_call_that_fails_after_a_failed_look_backs_off_the_next_one(machine: Machine, monkeypatch) -> None:
    server = machine.process()
    asked = _unreachable_index(machine, monkeypatch)
    _look(server)
    assert [_who(server)["identity"], _who(server)["identity"]] == [None, None]
    assert len(asked) == 2, "one attempt for the prompt and one for the first call; the second call waits"


def test_a_tool_call_queued_behind_a_look_that_fails_still_tries(machine: Machine, monkeypatch) -> None:
    asking, answer = threading.Event(), threading.Event()
    real = machine.engine.session

    def fails_first(session_id: str):
        if not asking.is_set():
            asking.set()
            assert answer.wait(10)
            raise IdentityUnavailableError("the engine cannot be reached")
        return real(session_id)

    monkeypatch.setattr(machine.engine, "session", fails_first)
    lease = _born_of_a_look(machine)
    queued = lease._ensure_lock = _WaitSeen()  # noqa: SLF001
    looking = threading.Thread(target=_look_at, args=(lease,))
    looking.start()
    assert asking.wait(5)
    calling = threading.Thread(target=lease.ensure_live)
    calling.start()
    assert queued.waiting.wait(5)
    answer.set()
    looking.join(5)
    calling.join(5)
    assert lease.bound and _creates(machine) == 1
    lease.shutdown(wait_for_claude=False)


def test_a_tool_call_through_the_server_while_the_prompts_look_is_in_flight_gets_an_identity(machine: Machine, monkeypatch) -> None:
    """Both requests on one client and one event loop, as Codex sends them: the call must bind for itself, and not take the
    look's bind in progress, which creates nothing, as its own."""
    built: list[_WaitSeen] = []
    real_init = IdentityLease.__init__

    def init(lease: IdentityLease, *args, **kwargs) -> None:
        real_init(lease, *args, **kwargs)
        lease._ensure_lock = _WaitSeen()  # noqa: SLF001
        built.append(lease._ensure_lock)  # noqa: SLF001

    monkeypatch.setattr(IdentityLease, "__init__", init)
    server = machine.process()
    asking, answer = _slow_index(machine, monkeypatch)
    got: dict[str, str] = {}

    async def request(client: Client, tool: str) -> None:
        result = await client.call_tool(tool, {}, meta=_meta(THREAD_A))
        got[tool] = result.content[0].text if result.content else ""

    async def drive() -> None:
        async with Client(server, mode="legacy") as client, anyio.create_task_group() as group:
            group.start_soon(request, client, "mailbox_peek")
            assert await anyio.to_thread.run_sync(asking.wait, 5)
            group.start_soon(request, client, "whoami")
            # a call that bound for itself queues on the lease; one that took the look's bind never does
            await anyio.to_thread.run_sync(built[0].waiting.wait, 2)
            answer.set()

    anyio.run(drive)
    assert json.loads(got["whoami"])["identity"], "the call that arrived during the look is bound"
    assert _creates(machine) == 1
