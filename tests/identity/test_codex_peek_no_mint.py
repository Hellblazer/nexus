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

import pytest
from mcp.server.mcpserver import MCPServer

from nexus.identity.bind_client import IdentityUnavailableError
from nexus.mcp import identity_lease, thread_identity
from nexus.mcp import mail_peek as mp
from nexus.mcp.identity_lease import IdentityLease, ProcessSession
from tests._mcp_inproc import call_tool
from tests.identity.codex_machine import THREAD_A, Machine, T0, release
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


def _call(server: MCPServer, tool: str) -> str:
    result = call_tool(server, tool, meta={"threadId": THREAD_A, "sessionId": THREAD_A})
    assert not result.is_error, result.content
    return result.content[0].text if result.content else ""


def _who(server: MCPServer) -> dict:
    return json.loads(_call(server, "whoami"))


def _look(server: MCPServer) -> str:
    """What the prompt hook is told: the added context, "" for nothing to say."""
    text = _call(server, "mailbox_peek")
    return json.loads(text)["hookSpecificOutput"]["additionalContext"] if text else ""


def _lease() -> IdentityLease:
    return thread_identity._IDENTITIES.lease(THREAD_A)  # noqa: SLF001 — the registry the install made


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
    assert _lease().due() or _lease().bound, "a resumed lease is renewed like any other"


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


def test_a_look_creates_no_replacement_even_for_a_thread_that_has_called_a_tool(machine: Machine) -> None:
    server = machine.process()
    old = _who(server)["identity"]
    _end(machine, old)
    machine.now[0] += 4000                           # past the token's life: the look meets the lapse first
    assert _look(server) == ""
    assert _creates(machine) == 1 and not _lease().bound
    assert _who(server)["identity"] not in (None, old) and _creates(machine) == 2, "the next tool call replaces it"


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
    asking, answer = threading.Event(), threading.Event()
    real = machine.engine.session

    def slow(session_id: str):
        if not asking.is_set():
            asking.set()
            assert answer.wait(5)
        return real(session_id)

    monkeypatch.setattr(machine.engine, "session", slow)
    with identity_lease.resume_only():
        lease = IdentityLease(client_factory=lambda: machine.engine, config_dir=machine.tmp / "config", procs=machine.procs,
                              clock=lambda: machine.now[0], client_version="1",
                              process_session=ProcessSession(session_id=SID, name="codex-019e0000", host=HOST, pid=4001,
                                                             started_at=4_001_000, proc_start=T0, resumable=True))

    def look() -> None:
        with identity_lease.resume_only():
            lease.ensure_live()

    looking = threading.Thread(target=look)
    looking.start()
    assert asking.wait(5)
    calling = threading.Thread(target=lease.ensure_live)
    calling.start()
    answer.set()
    looking.join(5)
    calling.join(5)
    assert lease.bound and _creates(machine) == 1
    lease.shutdown(wait_for_claude=False)
