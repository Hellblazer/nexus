# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: client
# guards: nexus-c6t9v.3.10; src/nexus/mcp/mail_peek.py; src/nexus/mcp/identity_lease.py; src/nexus/identity/token_header.py
"""The prompt that meets an engine-only token refusal rebinds and reads again inside its deadline (RDR-268 Open Question 1,
nexus-c6t9v.3.10). Tenant-free: a fake engine, a fake process table, the fixed clock of ``Machine``, no network.

The engine's refusal of a token its lease still believes in used to cost one prompt (the fixed notice, then a rebind at the
next call). The refused read now marks the lease, starts the identity again and reads once more with the new token, all in
the worker the deadline already bounds. Also here: the backward clock step that owes a refresh, and the mark a refused
request leaves through ``token_header`` (a send or a claim, which only the read used to do)."""
from __future__ import annotations

import json
import threading
from pathlib import Path

import pytest
from mcp.server.mcpserver import MCPServer

from nexus.identity import token_header
from nexus.identity.bind_client import IdentityApiError
from nexus.mcp import identity_lease, thread_identity
from nexus.mcp import mail_peek as mp
from nexus.mcp.identity_lease import IdentityLease, ProcessSession
from tests._mcp_inproc import call_tool
from tests.identity.codex_machine import THREAD_A, Machine, T0, release
from tests.identity.fakes import HOST

REF = "a" * 64
MAIL = {"id": REF, "created_at": "2026-12-18T10:00:00.000001Z", "from": "i12", "sender_session": None}


class _Everything:
    """A set that holds every token: an engine that keeps refusing, whatever it was given."""

    def __contains__(self, item: object) -> bool:
        return True


@pytest.fixture
def machine(tmp_path: Path, monkeypatch):
    mp.reset_for_tests()
    machine = Machine(tmp_path)
    machine.mail.append(dict(MAIL))
    yield machine
    release(machine)
    mp.reset_for_tests()


def _who(server: MCPServer) -> dict:
    result = call_tool(server, "whoami", meta={"threadId": THREAD_A, "sessionId": THREAD_A})
    assert not result.is_error, result.content
    return json.loads(result.content[0].text)


def _peek(server: MCPServer) -> str:
    result = call_tool(server, "peek_engine", meta={"threadId": THREAD_A, "sessionId": THREAD_A})
    assert not result.is_error, result.content
    text = result.content[0].text if result.content else ""
    return json.loads(text)["hookSpecificOutput"]["additionalContext"] if text else ""


def _lease() -> IdentityLease:
    return thread_identity._IDENTITIES.lease(THREAD_A)  # noqa: SLF001


def _starts(machine: Machine) -> int:
    return len([c for c in machine.engine.ids_called("bind") if c[1] == "start"])


def test_the_prompt_that_meets_the_refusal_rebinds_and_delivers_the_waiting_mail(machine: Machine) -> None:
    server = machine.process()
    before = _who(server)
    machine.refused_tokens.add(before["token"])
    shown = _peek(server)
    assert shown.count(mp.REFERENCE_PREFIX) == 1 and REF in shown, shown
    assert mp.NOTICE_UNCHECKED not in shown
    after = _who(server)
    assert after["identity"] == before["identity"] and after["token"] != before["token"], "the same address, a new token"
    assert machine.read_tokens == [before["token"], after["token"]], "one refused read, one read with the new token"
    assert _starts(machine) == 1 and len(machine.engine.ids_called("create_ephemeral")) == 1
    assert _peek(server) == "", "the reference was shown once: the cursor moved past it"


def test_an_engine_that_keeps_refusing_costs_one_more_read_and_the_notice_not_a_loop(machine: Machine) -> None:
    server = machine.process()
    before = _who(server)
    machine.refused_tokens = _Everything()
    assert _peek(server) == mp.NOTICE_UNCHECKED
    assert len(machine.read_tokens) == 2 and machine.read_tokens[0] == before["token"] and machine.read_tokens[1] != before["token"]
    assert _starts(machine) == 1
    # the next prompt is inside the lease's back-off window: its refusal marks the lease, nothing starts, nothing is re-read
    assert _peek(server) == mp.NOTICE_UNCHECKED
    assert len(machine.read_tokens) == 3 and _starts(machine) == 1


def test_a_rebind_that_leaves_the_token_as_it_was_makes_no_second_read(machine: Machine) -> None:
    server = machine.process()
    before = _who(server)
    real = machine.engine.bind

    def refuse_start(identity, event, generation, evidence=None, **kwargs):
        if event == "start":
            raise IdentityApiError(503, "unavailable", "the engine cannot start it now", {})
        return real(identity, event, generation, evidence, **kwargs)

    machine.engine.bind = refuse_start  # type: ignore[method-assign]
    machine.refused_tokens.add(before["token"])
    assert _peek(server) == mp.NOTICE_UNCHECKED
    assert machine.read_tokens == [before["token"]], "no new token, no second read"


def test_a_rebind_slower_than_the_deadline_shows_the_notice_loses_no_mail_and_the_next_prompt_delivers(
        machine: Machine, monkeypatch) -> None:
    monkeypatch.setattr(mp, "READ_DEADLINE_S", 0.3)
    server = machine.process()
    before = _who(server)
    hold = threading.Event()
    real = machine.engine.bind

    def slow_start(identity, event, generation, evidence=None, **kwargs):
        if event == "start":
            hold.wait(5)
        return real(identity, event, generation, evidence, **kwargs)

    machine.engine.bind = slow_start  # type: ignore[method-assign]
    machine.refused_tokens.add(before["token"])
    assert _peek(server) == mp.NOTICE_UNCHECKED, "the rebind did not fit the deadline"
    assert mp._STATE.cursors == {}, "the prompt moved no cursor"  # noqa: SLF001
    hold.set()
    after = _who(server)                       # waits on the lease's own lock for the worker's rebind to finish
    assert after["identity"] == before["identity"] and after["token"] != before["token"], "the rebind completed in the worker"
    assert machine.read_tokens == [before["token"]], "past its deadline the worker made no second read"
    shown = _peek(server)
    assert shown.count(mp.REFERENCE_PREFIX) == 1 and REF in shown, "the mail the late prompt could not read is there"
    assert machine.read_tokens[-1] == after["token"] and _starts(machine) == 1


def test_a_call_that_names_no_thread_has_no_lease_to_rebind(machine: Machine) -> None:
    """Outside a thread's call, and for a lease that is not process-owned, the rebind is a no-op that gives no token."""
    server = machine.process()
    _who(server)
    assert thread_identity.rebind_current("tok") is None, "outside any call"
    before = len(machine.engine.calls)
    mp._rebound_token("tok")  # noqa: SLF001
    assert len(machine.engine.calls) == before


# ── a refused send or claim marks the lease too (token_header) ───────────────────────────────────────────────────────────


def _refusing_tool(machine: Machine):
    server = machine.process()

    @server.tool()
    def refused(token: str) -> str:
        """What a fenced request does when the engine answers it 401 with *token* attached."""
        again = token_header.retry_headers_after_401({token_header.token_contract.IDENTITY_TOKEN_HEADER: token}, "/v1/tuples/in")
        return json.dumps({"resend": again})

    return server


def _refuse(server: MCPServer, token: str) -> dict:
    result = call_tool(server, "refused", {"token": token}, meta={"threadId": THREAD_A, "sessionId": THREAD_A})
    assert not result.is_error, result.content
    return json.loads(result.content[0].text)


def test_a_401_on_a_claim_marks_the_calling_threads_lease_and_resends_nothing(machine: Machine) -> None:
    server = _refusing_tool(machine)
    before = _who(server)
    assert _refuse(server, before["token"]) == {"resend": None}, "mark only: a fenced request is never resent without its token"
    assert _lease()._suspect  # noqa: SLF001
    assert _starts(machine) == 0, "the mark starts nothing; the next call's ensure_live does"
    after = _who(server)
    assert after["identity"] == before["identity"] and after["token"] != before["token"] and _starts(machine) == 1


def test_a_401_for_a_token_the_lease_no_longer_holds_marks_nothing(machine: Machine) -> None:
    server = _refusing_tool(machine)
    _who(server)
    _refuse(server, "tok-an-older-one")
    assert not _lease()._suspect  # noqa: SLF001


def test_a_401_outside_an_mcp_call_marks_nothing_and_an_unowned_process_has_no_observer(machine: Machine) -> None:
    server = _refusing_tool(machine)
    before = _who(server)
    header = token_header.token_contract.IDENTITY_TOKEN_HEADER
    token_header.retry_headers_after_401({header: before["token"]}, "/v1/tuples/in")     # no call is being served here
    assert not _lease()._suspect  # noqa: SLF001
    release(machine)
    assert token_header._ON_REFUSED is None, "a process that is no lease owner (a Claude CLI client) holds no observer"  # noqa: SLF001
    assert token_header.retry_headers_after_401({header: "tok"}, "/v1/tuples/in") is None
    token_header.set_lease_owner(False, on_refused=lambda token: pytest.fail("a non-owner is never observed"))
    assert token_header._ON_REFUSED is None  # noqa: SLF001
    assert token_header.retry_headers_after_401({header: "tok"}, "/v1/tuples/in") is None


# ── the wall clock stepped back ──────────────────────────────────────────────────────────────────────────────────────────


def test_a_wall_clock_stepped_backwards_owes_the_token_a_refresh_at_the_next_tick(machine: Machine, tmp_path: Path) -> None:
    machine.procs.start(4501, T0, registry=False)
    facts = ProcessSession(session_id="16303603-01a6-4d9b-81ca-984bdd1d350a", name="example", host=HOST, pid=4501,
                           started_at=4_501_000, proc_start=T0, resumable=True)
    lease = IdentityLease(client_factory=lambda: machine.engine, config_dir=tmp_path / "config", process_session=facts,
                          procs=machine.procs, clock=lambda: machine.now[0], client_version="1", sleep=lambda s: None)
    lease.ensure_live()
    assert lease.bound

    def refreshes() -> int:
        return len([c for c in machine.engine.ids_called("bind") if c[1] == "refresh"])

    machine.now[0] += identity_lease.HEARTBEAT_S + 1
    lease.tick()
    assert refreshes() == 0, "a forward step of one heartbeat owes no refresh: the token is young"
    machine.now[0] -= 500
    report = lease.tick()
    assert report.renewed and refreshes() == 1, "the step back made the renewal and the refresh due on this tick"
    assert not lease._wake_pending  # noqa: SLF001 — done with it
