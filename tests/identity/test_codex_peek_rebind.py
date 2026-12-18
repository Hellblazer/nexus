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
    assert machine.refusals == [{"error": "unauthorized"}], "the refusal carried the engine's own 401 body"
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
    """The prompt's clock is frozen (``Deps.clock``), so its deadline arithmetic cannot race the speed of the box: the only
    thing that ends the wait is the worker being blocked in the engine's start, which it is until the test releases it. The
    frozen clock also leaves the worker time for its second read once released, which a real clock would not (a rebind that
    outlasted the deadline has no time left): the worker rebinds and reads, and its answer goes nowhere."""
    monkeypatch.setattr(mp, "READ_DEADLINE_S", 0.05)
    machine.peek_clock = lambda: 1000.0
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
    assert _starts(machine) == 0 and machine.read_tokens == [before["token"]], "the worker is still inside the engine's start"
    hold.set()
    assert machine.answered.wait(5), "the worker finished the rebind and read again with the new token"
    # before any later call could have done it for the worker: it rebound (a start was made) and read with the new token
    assert _starts(machine) == 1 and len(machine.read_tokens) == 2 and machine.read_tokens[1] != before["token"]
    assert not _lease()._suspect  # noqa: SLF001
    assert mp._STATE.cursors == {}, "the worker's answer is dropped with the prompt: no cursor moved, no mail consumed"  # noqa: SLF001
    after = _who(server)
    assert after["identity"] == before["identity"] and after["token"] == machine.read_tokens[1]
    shown = _peek(server)
    assert shown.count(mp.REFERENCE_PREFIX) == 1 and REF in shown, "the mail the late prompt could not show is shown now"
    assert machine.read_tokens[-1] == after["token"] and _starts(machine) == 1


def _unauthorized() -> Exception:
    import httpx  # noqa: PLC0415

    request = httpx.Request("POST", "http://engine.test/v1/tuples/mailbox_peek")
    return httpx.HTTPStatusError("401", request=request, response=httpx.Response(401, request=request))


def test_a_rebind_that_used_the_whole_deadline_makes_no_second_read_and_a_quick_one_does(monkeypatch) -> None:
    """On the real clock: the read's timeout is the budget, the rebind spends it, nothing is left for another read."""
    reads: list[float] = []

    def read(payload, timeout):
        reads.append(timeout)
        if len(reads) == 1:
            raise _unauthorized()
        return {"messages": []}

    gate = threading.Event()
    monkeypatch.setattr(mp, "_rebound_token", lambda held: (gate.wait(0.08), "tok-new")[1])      # takes longer than the budget
    with pytest.raises(Exception, match="401"):
        mp._read_noting_refusal(read, {}, 0.05, "tok-old")  # noqa: SLF001
    assert len(reads) == 1, "the budget was spent by the rebind: no second read"
    reads.clear()
    monkeypatch.setattr(mp, "_rebound_token", lambda held: "tok-new")
    assert mp._read_noting_refusal(read, {}, 5.0, "tok-old") == {"messages": []}  # noqa: SLF001
    assert len(reads) == 2 and reads[1] <= 5.0, "a quick rebind leaves the rest of the budget for one more read"


def test_a_start_that_binds_a_new_identity_gives_no_token_to_read_with(machine: Machine) -> None:
    """Mail waits at the old address: a read of the new, empty mailbox with the old cursor would say nothing and move the
    cursor off the old mail, so the rebind that changed the identity gives nothing and the notice stands."""
    server = machine.process()
    before = _who(server)
    real = machine.engine.bind

    def refuse_start(identity, event, generation, evidence=None, **kwargs):
        if event == "start":
            raise IdentityApiError(404, "unknown_identity", "the engine has no such identity", {})
        return real(identity, event, generation, evidence, **kwargs)

    machine.engine.bind = refuse_start  # type: ignore[method-assign]
    lease = _lease()
    real_bind_process = lease._bind_process  # noqa: SLF001

    def new_identity() -> bool:
        with lease._lock:  # noqa: SLF001
            lease.identity, lease.generation, lease.token = "i999", 1, "tok-new-identity"
            lease.token_expires_at = machine.now[0] + 3600
        return True

    lease._bind_process = new_identity  # type: ignore[method-assign]  # noqa: SLF001 — the 404 fallback binds another identity
    machine.refused_tokens.add(before["token"])
    assert _peek(server) == mp.NOTICE_UNCHECKED
    assert lease.identity == "i999", "the lease did bind another identity"
    assert machine.read_tokens == [before["token"]], "no read to the new identity's mailbox with the old cursor"
    lease._bind_process = real_bind_process  # type: ignore[method-assign]  # noqa: SLF001


class _StubLease:
    """What ``rebind_current`` reads of a lease: ``ensure_live`` moves it to the identity and token a test names."""

    def __init__(self, identity: str, token: str, *, after: tuple[str, str], bound: bool = True) -> None:
        self.identity, self.token, self.bound, self._after = identity, token, bound, after
        self.ensured = 0

    def ensure_live(self) -> None:
        self.ensured += 1
        self.identity, self.token = self._after


@pytest.mark.parametrize("after, bound, gives", [
    (("i1", "tok-new"), True, "tok-new"),
    (("i1", "tok-old"), True, None),          # the token did not change: the 5 s window, or a start the engine refused
    (("i2", "tok-new"), True, None),          # another identity: not the mailbox the cursor belongs to
    (("i1", "tok-new"), False, None),         # not bound after all
], ids=["same-identity-new-token", "same-token", "new-identity", "unbound"])
def test_rebind_current_gives_a_token_only_for_the_same_identity_with_a_new_one(monkeypatch, after, bound, gives) -> None:
    lease = _StubLease("i1", "tok-old", after=after, bound=bound)
    monkeypatch.setattr(thread_identity, "_call_lease", lambda: lease)
    assert thread_identity.rebind_current("tok-old") == gives
    assert lease.ensured == 1


def test_a_call_with_no_lease_and_a_claude_owned_lease_have_nothing_to_rebind(machine: Machine, tmp_path: Path, monkeypatch) -> None:
    """Outside a call the rebind is a no-op; for a Claude-owned lease (``process_session`` None) ``ensure_live`` returns at once,
    so the token is the one held and no token comes back."""
    from nexus.identity.token_file import TokenFile, token_path, write_token_file  # noqa: PLC0415

    assert thread_identity.rebind_current("tok") is None, "outside any call"
    machine.procs.start(100, T0, started_at=100_000, session_id="sid-1")
    identity = machine.engine.stage(kind="seat", name="alpha", state="live", generation=1,
                                    holder={"host": HOST, "pid": 100, "started_at": 100_000, "proc_start": T0,
                                            "session_id": "sid-1", "pane": None})
    claude = IdentityLease(client_factory=lambda: machine.engine, config_dir=tmp_path / "config", claude_pid=100,
                           procs=machine.procs, clock=lambda: machine.now[0], client_version="1", sleep=lambda s: None,
                           monotonic=lambda: machine.now[0])
    write_token_file(token_path(tmp_path / "config" / "identity", 100, 100_000),
                     TokenFile(identity=identity, generation=1, token="tok-0", expires_at=machine.now[0] + 3_600,
                               session_id="sid-1", pid=100, started_at=100_000, proc_start=T0))
    assert claude.tick().adopted and claude.bound
    claude.suspect("tok-0")
    monkeypatch.setattr(thread_identity, "_call_lease", lambda: claude)
    before = len(machine.engine.calls)
    assert thread_identity.rebind_current("tok-0") is None
    assert len(machine.engine.calls) == before, "a Claude-owned lease starts nothing"


# ── a refusal that outlives the data-credential re-mint marks the lease too (token_header) ──────────────────────────────


def _refusing_tool(machine: Machine):
    server = machine.process()

    @server.tool()
    def refused(token: str) -> str:
        """What a store does when a 401 on a request that carried *token* outlived its one re-mint and retry."""
        import httpx  # noqa: PLC0415

        request = httpx.Request("POST", "http://engine.test/v1/tuples/in", headers={token_header.token_contract.IDENTITY_TOKEN_HEADER: token})
        token_header.note_refusal_survived(httpx.Response(401, request=request))
        return "{}"

    return server


def _refuse(server: MCPServer, token: str) -> None:
    result = call_tool(server, "refused", {"token": token}, meta={"threadId": THREAD_A, "sessionId": THREAD_A})
    assert not result.is_error, result.content


def test_a_surviving_401_on_a_claim_marks_the_calling_threads_lease(machine: Machine) -> None:
    server = _refusing_tool(machine)
    before = _who(server)
    _refuse(server, before["token"])
    assert _lease()._suspect  # noqa: SLF001
    assert _starts(machine) == 0, "the mark starts nothing; the next call's ensure_live does"
    after = _who(server)
    assert after["identity"] == before["identity"] and after["token"] != before["token"] and _starts(machine) == 1


def test_a_401_for_a_token_the_lease_no_longer_holds_marks_nothing(machine: Machine) -> None:
    server = _refusing_tool(machine)
    _who(server)
    _refuse(server, "tok-an-older-one")
    assert not _lease()._suspect  # noqa: SLF001


def test_a_surviving_401_outside_an_mcp_call_marks_nothing_and_an_unowned_process_has_no_observer(machine: Machine) -> None:
    import httpx  # noqa: PLC0415

    server = _refusing_tool(machine)
    before = _who(server)
    header = token_header.token_contract.IDENTITY_TOKEN_HEADER
    survived = httpx.Response(401, request=httpx.Request("POST", "http://engine.test/x", headers={header: before["token"]}))
    token_header.note_refusal_survived(survived)                                  # no call is being served here
    assert not _lease()._suspect  # noqa: SLF001
    release(machine)
    assert token_header._ON_REFUSED is None, "a process that is no lease owner (a Claude CLI client) holds no observer"  # noqa: SLF001
    token_header.note_refusal_survived(survived)
    token_header.set_lease_owner(False, on_refused=lambda token: pytest.fail("a non-owner is never observed"))
    assert token_header._ON_REFUSED is None  # noqa: SLF001
    token_header.note_refusal_survived(survived)


def test_the_standalone_lease_start_after_the_thread_install_keeps_the_observer_and_a_start_before_it_gets_it(
        machine: Machine) -> None:
    """``identity_lease.start`` calls ``set_lease_owner(True, process_record=...)`` with no observer, before or after the
    thread registry's install. In either order the observer is the registry's."""
    server = machine.process()                                          # the install
    _who(server)
    assert token_header._ON_REFUSED is thread_identity.suspect_current  # noqa: SLF001
    token_header.set_lease_owner(True, process_record=thread_identity.dispatch(None))        # what start() does afterwards
    assert token_header._ON_REFUSED is thread_identity.suspect_current, "kept: not cleared by a later owner call"  # noqa: SLF001
    release(machine)
    assert token_header._ON_REFUSED is None
    token_header.set_lease_owner(True, process_record=thread_identity.dispatch(None))        # start() first, with no observer
    assert token_header._ON_REFUSED is None
    token_header.set_lease_owner(True, process_record=thread_identity.dispatch(None), on_refused=thread_identity.suspect_current)
    assert token_header._ON_REFUSED is thread_identity.suspect_current, "then the install gives it"  # noqa: SLF001
    token_header.set_lease_owner(False)
    assert token_header._ON_REFUSED is None


# ── the wall clock stepped back ──────────────────────────────────────────────────────────────────────────────────────────


def _lease_at(machine: Machine, tmp_path: Path) -> IdentityLease:
    machine.procs.start(4501, T0, registry=False)
    facts = ProcessSession(session_id="16303603-01a6-4d9b-81ca-984bdd1d350a", name="example", host=HOST, pid=4501,
                           started_at=4_501_000, proc_start=T0, resumable=True)
    return IdentityLease(client_factory=lambda: machine.engine, config_dir=tmp_path / "config", process_session=facts,
                         procs=machine.procs, clock=lambda: machine.now[0], client_version="1", sleep=lambda s: None)


def _refreshes(machine: Machine) -> int:
    return len([c for c in machine.engine.ids_called("bind") if c[1] == "refresh"])


def test_a_wall_clock_stepped_backwards_owes_a_process_owned_lease_a_refresh_at_the_next_tick(machine: Machine, tmp_path: Path) -> None:
    lease = _lease_at(machine, tmp_path)
    lease.ensure_live()
    assert lease.bound
    machine.now[0] += identity_lease.HEARTBEAT_S + 1
    lease.tick()
    assert _refreshes(machine) == 0, "a forward step of one heartbeat owes no refresh: the token is young"
    machine.now[0] -= 500
    report = lease.tick()
    assert report.renewed and _refreshes(machine) == 1, "the step back made the renewal and the refresh due on this tick"
    assert not lease._wake_pending  # noqa: SLF001 — done with it


def test_a_wall_clock_stepped_backwards_leaves_a_claude_owned_lease_on_its_own_schedule(machine: Machine, tmp_path: Path) -> None:
    from nexus.identity.token_file import TokenFile, token_path, write_token_file  # noqa: PLC0415

    machine.procs.start(100, T0, started_at=100_000, session_id="sid-1")
    identity = machine.engine.stage(kind="seat", name="alpha", state="live", generation=1,
                                    holder={"host": HOST, "pid": 100, "started_at": 100_000, "proc_start": T0,
                                            "session_id": "sid-1", "pane": None})
    lease = IdentityLease(client_factory=lambda: machine.engine, config_dir=tmp_path / "config", claude_pid=100,
                          procs=machine.procs, clock=lambda: machine.now[0], client_version="1", sleep=lambda s: None,
                          monotonic=lambda: machine.now[0])
    write_token_file(token_path(tmp_path / "config" / "identity", 100, 100_000),
                     TokenFile(identity=identity, generation=1, token="tok-0", expires_at=machine.now[0] + 3_600,
                               session_id="sid-1", pid=100, started_at=100_000, proc_start=T0))
    assert lease.tick().adopted and lease.bound
    machine.now[0] += identity_lease.HEARTBEAT_S + 1
    lease.tick()
    machine.now[0] -= 500
    report = lease.tick()
    assert report.renewed, "the renewal is due at once, as it always was"
    assert not lease._wake_pending and _refreshes(machine) == 0, "but no refresh is owed: the Claude lease keeps its schedule"  # noqa: SLF001
