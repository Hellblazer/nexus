# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: client
# guards: nexus-hxa24
"""A process-owned (Codex thread) identity lease at its edges: who may take an identity over, a refusal in the heartbeat, a
token that runs out, and the construction that refuses a lease with two owners. Tenant-free: a fake engine, a fake process
table, no network."""
from __future__ import annotations

import json
import threading
from pathlib import Path

import pytest
from mcp.server.mcpserver import MCPServer

from nexus.identity import token_contract, token_header
from nexus.identity.bind_client import IdentityApiError
from nexus.mcp import identity_lease, thread_identity
from nexus.mcp.identity_lease import IdentityLease, ProcessSession
from tests._mcp_inproc import call_tool
from tests.identity.codex_machine import THREAD_A, Machine, T0, release
from tests.identity.fakes import HOST

SESSION = "16303603-01a6-4d9b-81ca-984bdd1d350a"


@pytest.fixture
def machine(tmp_path: Path):
    machine = Machine(tmp_path)
    yield machine
    release(machine)


def _who(server: MCPServer, thread: str) -> dict:
    result = call_tool(server, "whoami", meta={"threadId": thread, "sessionId": thread})
    assert not result.is_error, result.content
    return json.loads(result.content[0].text)


def _lease(machine: Machine, tmp_path: Path, *, resumable: bool = False, pid: int = 4001) -> IdentityLease:
    machine.procs.start(pid, T0, registry=False)
    facts = ProcessSession(session_id=SESSION, name="example", host=HOST, pid=pid, started_at=pid * 1000, proc_start=T0,
                           resumable=resumable)
    return IdentityLease(client_factory=lambda: machine.engine, config_dir=tmp_path / "config", process_session=facts,
                         procs=machine.procs, clock=lambda: machine.now[0], client_version="1")


def _other_holder(pid: int, session_id: str) -> dict:
    return {"host": HOST, "pid": pid, "started_at": pid * 1000, "proc_start": T0, "session_id": session_id, "pane": None}


def _held_by_a_gone_process(machine: Machine) -> dict:
    """An identity of SESSION that a process which no longer runs (pid 9001) holds."""
    evidence = {"session_id": SESSION, "lease": "leased", **_other_holder(9001, SESSION)}
    view = machine.engine.create_ephemeral(display_name="example", created_by="session", evidence=evidence)
    machine.engine.bind(view["id"], "start", view["generation"], evidence)
    return machine.engine.show(view["id"])


# ── taking a thread's identity over: only from a holder that is gone ─────────────────────────────────────────────────────


def test_a_lapsed_thread_whose_identity_another_process_took_over_resumes_it_only_when_that_process_is_gone(
        machine: Machine) -> None:
    server = machine.process()
    before = _who(server, THREAD_A)
    machine.now[0] += 4000
    record = machine.engine.records[before["identity"]]
    record["generation"] += 1  # another process started this identity meanwhile
    machine.engine.sessions[record["holder"]["session_id"]] = (before["identity"], record["generation"])
    record["holder"] = _other_holder(9001, record["holder"]["session_id"])  # and it is not running
    after = _who(server, THREAD_A)
    assert after["identity"] == before["identity"], "a holder the check finds gone is taken over"
    resumes = [c for c in machine.engine.ids_called("bind") if c[1] == "resume"]
    assert len(resumes) == 1 and resumes[0][3]["holder_gone"]["pid"] == 9001, "with its verdict, as the SessionStart hook does"
    assert len(machine.engine.ids_called("create_ephemeral")) == 1


def test_a_lapsed_thread_whose_identity_a_running_process_took_over_waits_unbound_and_takes_it_up_when_that_process_is_gone(
        machine: Machine) -> None:
    """RDR-268 Open Question 3, the two-process case (nexus-c6t9v.2.16, option C): a running holder keeps the identity. The
    lease that meets the engine's 409 ``held`` names the holder, mints no second identity and asks again at the back-off; once
    the holder is gone it takes the same identity up."""
    server = machine.process()
    before = _who(server, THREAD_A)
    machine.now[0] += 4000
    record = machine.engine.records[before["identity"]]
    record["generation"] += 1
    machine.engine.sessions[record["holder"]["session_id"]] = (before["identity"], record["generation"])
    record["holder"] = _other_holder(9001, record["holder"]["session_id"])
    machine.procs.start(9001, T0, registry=False)  # the other process runs
    assert _who(server, THREAD_A) == {"identity": None}, "a running holder keeps what it holds"
    assert record["holder"]["pid"] == 9001 and record["state"] == "live"
    assert not [c for c in machine.engine.ids_called("bind") if c[1] == "resume" and c[3].get("holder_gone")]
    assert len(machine.engine.ids_called("create_ephemeral")) == 1, "no second identity beside the held one"
    lease = thread_identity._IDENTITIES.lease(THREAD_A)  # noqa: SLF001
    assert lease.held_by_text == "pid 9001", "the lease says who holds it"
    asked = len(machine.engine.ids_called("bind"))
    assert _who(server, THREAD_A) == {"identity": None} and len(machine.engine.ids_called("bind")) == asked, "one ask per back-off"
    machine.procs.stop(9001)
    machine.now[0] += identity_lease.ENSURE_RETRY_S + 1
    after = _who(server, THREAD_A)
    assert after["identity"] == before["identity"], "the holder is gone: the same identity, not a new one"
    assert len(machine.engine.ids_called("create_ephemeral")) == 1 and lease.held_by_text == ""


def test_a_lapsed_thread_whose_identity_the_engine_has_no_index_entry_for_still_binds_a_new_one(machine: Machine) -> None:
    """The wait is for a held identity only: an index with no entry for the session (a 404) binds as it always did."""
    server = machine.process()
    before = _who(server, THREAD_A)
    machine.now[0] += 4000
    real = machine.engine.bind

    def refuse_start(identity, event, generation, evidence=None, **kwargs):
        if event == "start":
            raise IdentityApiError(404, "unknown_identity", "the engine has no such identity", {})
        return real(identity, event, generation, evidence, **kwargs)

    machine.engine.bind = refuse_start  # type: ignore[method-assign]
    machine.engine.sessions.clear()
    after = _who(server, THREAD_A)
    assert after["identity"] not in (None, before["identity"]), "nothing holds the old identity and nothing indexes it"
    assert len(machine.engine.ids_called("create_ephemeral")) == 2


def test_a_thread_whose_identity_is_removed_between_the_index_read_and_the_record_read_binds_on_the_next_attempt(
        machine: Machine) -> None:
    """Retention can tombstone a released identity (nexus-fban1) after ``session()`` named it and before ``show()`` reads
    it. That attempt takes the 404 and binds nothing; the next one finds no index entry and binds a new identity."""
    server = machine.process()
    before = _who(server, THREAD_A)["identity"]
    machine.exit()
    record = machine.engine.records[before]
    record["state"], record["holder"] = "unheld", None                       # released: nobody holds it
    real, reads = machine.engine.show, []

    def removed_as_it_is_read(identity: str) -> dict:
        reads.append(identity)
        if identity == before and identity in machine.engine.records:
            machine.engine.remove(identity)
        return real(identity)

    machine.engine.show = removed_as_it_is_read  # type: ignore[method-assign]
    server = machine.process()
    assert _who(server, THREAD_A) == {"identity": None}, "the attempt that meets the removal binds nothing"
    assert reads == [before] and before not in machine.engine.records
    assert len(machine.engine.ids_called("create_ephemeral")) == 1
    machine.now[0] += identity_lease.ENSURE_RETRY_S + 1
    after = _who(server, THREAD_A)["identity"]
    assert after not in (None, before)
    assert machine.engine.sessions[thread_identity.thread_session_id(THREAD_A)][0] == after
    assert reads == [before], "the removed identity is not asked about again"


def test_a_session_started_in_one_process_presents_one_started_at_for_every_lease_it_makes() -> None:
    """The engine reads host, pid and ``started_at`` as one holder: a thread let go for the cap and let back in is this
    process again, and a thread's own started_at differs from another thread's."""
    first = identity_lease.process_session("codex", SESSION, name="a")
    again = identity_lease.process_session("codex", SESSION, name="a")
    other = identity_lease.process_session("codex", "26303603-01a6-4d9b-81ca-984bdd1d350a", name="b")
    assert first is not None and again is not None and other is not None
    assert first.started_at == again.started_at != other.started_at


def test_a_resume_that_loses_a_generation_race_is_tried_once_more_with_the_new_generation(machine: Machine, tmp_path: Path) -> None:
    lease = _lease(machine, tmp_path, resumable=True)
    first = _held_by_a_gone_process(machine)
    real, raced = machine.engine.bind, []

    def race(identity, event, generation, evidence=None, **kwargs):
        if event == "resume" and not raced:
            raced.append(generation)
            machine.engine.records[identity]["generation"] += 1  # someone else bound it between show and bind
            machine.engine.sessions[SESSION] = (identity, generation + 1)
        return real(identity, event, generation, evidence, **kwargs)

    machine.engine.bind = race  # type: ignore[method-assign]
    assert lease.tick().pending_bound and lease.identity == first["id"]
    assert len(raced) == 1 and lease.generation == raced[0] + 2, "bound at the generation that the race left"


def test_a_resume_the_engine_refuses_as_a_holder_mismatch_waits_and_makes_no_second_identity(machine: Machine, tmp_path: Path) -> None:
    """Two newcomers reach the identity after its holder died: the verdict one of them carries names a process that is no
    longer the holder (409 ``holder_mismatch``, the rival took it first). The loser waits, naming the rival; it does not
    make a second identity next to a live one (nexus-c6t9v.2.16 fix round 1)."""
    lease = _lease(machine, tmp_path, resumable=True)
    first = _held_by_a_gone_process(machine)
    real, rival = machine.engine.bind, _other_holder(9002, SESSION)

    def mismatch(identity, event, generation, evidence=None, **kwargs):
        if event == "resume":
            raise IdentityApiError(409, "holder_mismatch", "the verdict names a process that is not the holder", {"holder": rival})
        return real(identity, event, generation, evidence, **kwargs)

    machine.engine.bind = mismatch  # type: ignore[method-assign]
    report = lease.tick()
    assert not report.pending_bound and not lease.bound and lease.held_by_text == "pid 9002", report
    assert len(machine.engine.ids_called("create_ephemeral")) == 1, "no second identity beside the one a rival is taking"
    machine.engine.bind = real  # type: ignore[method-assign]
    assert first["id"] == machine.engine.sessions[SESSION][0]


def test_a_resume_that_loses_the_generation_race_twice_waits_and_makes_no_second_identity(machine: Machine, tmp_path: Path) -> None:
    """The second compare-and-set loses as well: someone else keeps binding the identity. The lease waits (the holder is not
    named: the engine's answer names none) and makes no second identity."""
    lease = _lease(machine, tmp_path, resumable=True)
    _held_by_a_gone_process(machine)
    real = machine.engine.bind

    def race(identity, event, generation, evidence=None, **kwargs):
        if event == "resume":
            machine.engine.records[identity]["generation"] += 1   # bound again between the show and each bind
        return real(identity, event, generation, evidence, **kwargs)

    machine.engine.bind = race  # type: ignore[method-assign]
    report = lease.tick()
    assert not report.pending_bound and not lease.bound, report
    assert len(machine.engine.ids_called("create_ephemeral")) == 1, "no second identity"
    assert len([c for c in machine.engine.ids_called("bind") if c[1] == "resume"]) == 2, "the compare-and-set was tried twice"


def test_a_held_answer_is_forgotten_when_the_next_attempt_cannot_reach_the_engine(machine: Machine, tmp_path: Path) -> None:
    """``held_by_text`` says who held the identity at the LAST answer: an outage mid-wait must not leave a stale holder in the
    notice."""
    lease = _lease(machine, tmp_path, resumable=True)
    _held_by_a_gone_process(machine)
    real = machine.engine.bind
    machine.procs.start(9001, T0, registry=False)                  # the holder runs: the resume is answered ``held``
    assert not lease.tick().pending_bound and lease.held_by_text == "pid 9001"

    def down(identity, event, generation, evidence=None, **kwargs):
        raise IdentityApiError(500, "boom", "engine error", {})

    machine.engine.bind = down  # type: ignore[method-assign]
    machine.now[0] += identity_lease.ENSURE_RETRY_S + 1
    assert lease.tick().error and lease.held_by_text == "", "the last answer was not ``held``"
    machine.engine.bind = real  # type: ignore[method-assign]


def test_a_resume_the_engine_refuses_for_another_reason_is_an_error_not_a_new_identity(machine: Machine, tmp_path: Path) -> None:
    lease = _lease(machine, tmp_path, resumable=True)
    first = _held_by_a_gone_process(machine)
    real = machine.engine.bind

    def broken(identity, event, generation, evidence=None, **kwargs):
        if event == "resume":
            raise IdentityApiError(500, "boom", "engine error", {})
        return real(identity, event, generation, evidence, **kwargs)

    machine.engine.bind = broken  # type: ignore[method-assign]
    report = lease.tick()
    assert not report.pending_bound and not lease.bound and report.error and "boom" in report.error
    assert len(machine.engine.ids_called("create_ephemeral")) == 1, "no second identity beside the one that could not be taken"


def test_a_session_lookup_that_fails_is_not_read_as_an_unknown_session(machine: Machine, tmp_path: Path) -> None:
    lease = _lease(machine, tmp_path, resumable=True)

    def broken(session_id: str):
        raise IdentityApiError(500, "boom", "engine error", {})

    machine.engine.session = broken  # type: ignore[method-assign]
    lease.tick()
    assert not lease.bound and not machine.engine.ids_called("create_ephemeral")


# ── the heartbeat ──────────────────────────────────────────────────────────────────────────────────────────────────────


def test_a_seat_nobody_holds_any_more_ends_a_process_owned_lease_and_tells_its_listeners(machine: Machine, tmp_path: Path) -> None:
    lease = _lease(machine, tmp_path)
    heard: list[str | None] = []
    identity_lease.add_identity_listener(heard.append)
    try:
        lease.tick()
        identity = lease.identity
        machine.engine.refuse["renew"] = IdentityApiError(409, "not_held", "the identity is lapsed", {"state": "lapsed"})
        machine.now[0] += identity_lease.HEARTBEAT_S + 1
        assert lease.tick().superseded
        assert lease.superseded and heard == [identity, None]
    finally:
        identity_lease.remove_identity_listener(heard.append)


def test_a_refresh_the_engine_refuses_for_want_of_a_token_lapses_the_lease_once_and_tells_its_listeners(
        machine: Machine, tmp_path: Path) -> None:
    lease = _lease(machine, tmp_path)
    heard: list[str | None] = []
    identity_lease.add_identity_listener(heard.append)
    try:
        lease.tick()
        identity = lease.identity
        real = machine.engine.bind
        refused: list[str] = []

        def refuse_refresh(identity_, event, generation, evidence=None, **kwargs):
            if event == "refresh":
                refused.append(event)
                raise IdentityApiError(403, token_contract.TOKEN_REQUIRED_CODE, "a live identity token is required", {})
            return real(identity_, event, generation, evidence, **kwargs)

        machine.engine.bind = refuse_refresh  # type: ignore[method-assign]
        machine.now[0] += 3500  # the token is still usable but due for a refresh
        lease.tick()
        assert refused == ["refresh"] and heard[:2] == [identity, None], "told at the lapse (and again once it is restarted)"
        machine.engine.bind = real  # type: ignore[method-assign]
        machine.now[0] += 1
        lease.tick()
        assert heard.count(None) == 1, "told once, not on every heartbeat"
    finally:
        identity_lease.remove_identity_listener(heard.append)


def test_a_token_the_engine_hands_out_already_expired_is_held_as_lapsed(machine: Machine, tmp_path: Path) -> None:
    lease = _lease(machine, tmp_path)
    real = machine.engine.create_ephemeral

    def stale(**kwargs):
        view = real(**kwargs)
        view["identity_token_expires_in_seconds"] = 0
        view["identity_token"] = "x"
        return view

    machine.engine.create_ephemeral = stale  # type: ignore[method-assign]
    lease.tick()
    assert lease.identity is not None and lease._token_lapsed  # noqa: SLF001
    assert not machine.engine.ids_called("refresh"), "no refresh is sent with a token the engine would read as none"


def test_a_holder_that_is_not_a_live_binding_is_never_judged_gone(machine: Machine, tmp_path: Path) -> None:
    lease = _lease(machine, tmp_path)
    facts = lease._process_session  # noqa: SLF001
    assert lease._holder_gone({"holder": None, "state": "live"}, facts) is None  # noqa: SLF001
    assert lease._holder_gone({"holder": _other_holder(9002, SESSION), "state": "ended"}, facts) is None  # noqa: SLF001
    assert lease._holder_gone({"holder": _other_holder(9002, SESSION), "state": "live"}, facts)["pid"] == 9002  # noqa: SLF001


def test_a_lapse_the_engine_will_not_restart_with_another_error_is_raised_not_swallowed(machine: Machine, tmp_path: Path) -> None:
    lease = _lease(machine, tmp_path)
    lease.tick()
    machine.now[0] += 4000
    real = machine.engine.bind

    def refuse_start(identity, event, generation, evidence=None, **kwargs):
        if event == "start":
            raise IdentityApiError(500, "boom", "engine error", {})
        return real(identity, event, generation, evidence, **kwargs)

    machine.engine.bind = refuse_start  # type: ignore[method-assign]
    report = lease.tick()
    assert report.error and "boom" in report.error and lease.identity is not None


def test_a_lapse_before_any_identity_was_bound_has_nothing_to_restart(machine: Machine, tmp_path: Path) -> None:
    lease = _lease(machine, tmp_path)
    assert lease._recover_lapse() is False  # noqa: SLF001


# ── construction, listeners and the process facts ──────────────────────────────────────────────────────────────────────


def test_a_lease_has_exactly_one_owner() -> None:
    facts = ProcessSession(session_id=SESSION, name="x", host=HOST, pid=1, started_at=2, proc_start=T0)
    common = {"client_factory": lambda: None, "config_dir": Path("."), "client_version": "1"}
    with pytest.raises(ValueError, match="exactly one"):
        IdentityLease(**common)
    with pytest.raises(ValueError, match="exactly one"):
        IdentityLease(claude_pid=5, process_session=facts, **common)


def test_a_listener_added_while_a_lease_is_bound_hears_of_its_identity_at_once(machine: Machine, tmp_path: Path, monkeypatch) -> None:
    lease = _lease(machine, tmp_path)
    lease.tick()
    monkeypatch.setattr(identity_lease, "_LEASE", lease)
    heard: list[str | None] = []
    identity_lease.add_identity_listener(heard.append)
    identity_lease.remove_identity_listener(heard.append)
    assert heard == [lease.identity]
    monkeypatch.setattr(identity_lease, "_LEASE", None)
    identity_lease.add_identity_listener(heard.append)
    identity_lease.remove_identity_listener(heard.append)
    assert heard == [lease.identity], "with no lease there is nothing to hear"


def test_a_refresh_answered_identity_token_required_starts_a_codex_identity_again_in_the_same_tick(
        machine: Machine, tmp_path: Path) -> None:
    """RDR-268 Open Question 1 (nexus-c6t9v.2.21). A Claude-owned lease stops refreshing at this 403 and waits for the next
    SessionStart bind (``test_bind_refresh_token.py``); a process-owned one has no hook, so the lapse leads to a start of the
    same identity from the same process, with no token, and a fresh token at the same address."""
    from structlog.testing import capture_logs  # noqa: PLC0415

    lease = _lease(machine, tmp_path)
    heard: list[str | None] = []
    identity_lease.add_identity_listener(heard.append)
    try:
        assert lease.tick().pending_bound
        first, token = lease.identity, lease.token
        real, refreshes = machine.engine.bind, []

        def refuse_refresh(identity, event, generation, evidence=None, **kwargs):
            if event == "refresh":
                refreshes.append(identity)
                raise IdentityApiError(403, "identity_token_required", "the token has expired", {})
            return real(identity, event, generation, evidence, **kwargs)

        machine.engine.bind = refuse_refresh  # type: ignore[method-assign]
        machine.now[0] += 700  # under 3000 s of the hour left: a refresh is due
        with capture_logs() as logs:
            report = lease.tick()
        assert len([e for e in logs if e.get("consequence") == identity_lease.TOKEN_LAPSED_NOTICE]) == 1
        assert report.pending_bound and lease.bound and lease.identity == first and lease.token != token
        assert len(refreshes) == 1 and [c[1] for c in machine.engine.ids_called("bind")] == ["start"], (
            "one refused refresh, then one start of the same identity")
        assert len(machine.engine.ids_called("create_ephemeral")) == 1
        assert heard == [first, None, first], "the mailbox listeners heard of the lapse and of the recovery"
        machine.now[0] += identity_lease.HEARTBEAT_S
        assert lease.tick().renewed and lease.bound
    finally:
        identity_lease.remove_identity_listener(heard.append)


def _peek_fails(server: MCPServer, **failure) -> str:
    """One prompt's mailbox read against an engine that fails as *failure* says (``codex_machine.Machine.process``)."""
    result = call_tool(server, "peek_fails", failure, meta={"threadId": THREAD_A, "sessionId": THREAD_A})
    assert not result.is_error, result.content
    text = result.content[0].text if result.content else ""
    return json.loads(text)["hookSpecificOutput"]["additionalContext"] if text else ""


def _lease_of(thread: str) -> IdentityLease:
    return thread_identity._IDENTITIES.lease(thread)  # noqa: SLF001 — the registry the install made


@pytest.fixture
def peek_state():
    from nexus.mcp import mail_peek  # noqa: PLC0415

    mail_peek.reset_for_tests()
    yield mail_peek
    mail_peek.reset_for_tests()


@pytest.fixture
def noted(monkeypatch):
    """Set once the read's failure has been put to the lease, whichever thread did it and whatever it decided."""
    done = threading.Event()
    real = thread_identity.suspect_current

    def wrapped(*args, **kwargs):
        try:
            return real(*args, **kwargs)
        finally:
            done.set()

    monkeypatch.setattr(thread_identity, "suspect_current", wrapped)
    return done


@pytest.fixture
def rebound(monkeypatch):
    """Set once the read's worker has finished the lease's start again (``thread_identity.rebind_current`` returned)."""
    done = threading.Event()
    real = thread_identity.rebind_current

    def wrapped(*args, **kwargs):
        try:
            return real(*args, **kwargs)
        finally:
            done.set()

    monkeypatch.setattr(thread_identity, "rebind_current", wrapped)
    return done


@pytest.mark.parametrize("failure, marks", [
    ({"status": 401}, True),
    ({"status": 403, "error": "identity_token_required"}, True),
    ({"status": 403, "error": "not_owner"}, False),
    ({"status": 403}, False),
    ({"status": 500}, False),
    ({"kind": "timeout"}, False),
    ({"kind": "value"}, False),
], ids=["401", "403-token-required", "403-other-code", "403-no-code", "500", "timeout", "value-error"])
def test_only_the_engines_refusal_of_a_token_marks_the_lease(machine: Machine, peek_state, failure: dict, marks: bool) -> None:
    """A 401 (its body is a bare ``unauthorized``, so any 401 counts) and a 403 ``identity_token_required`` mean the engine
    refused this lease's token; a scope refusal or edge 403, a server error, a timeout and a bad answer do not."""
    server = machine.process()
    _who(server, THREAD_A)
    assert _peek_fails(server, **failure) == peek_state.NOTICE_UNCHECKED
    assert _lease_of(THREAD_A)._suspect is marks  # noqa: SLF001


def test_a_refusal_that_arrives_after_the_read_deadline_still_marks_the_lease(
        machine: Machine, peek_state, noted: threading.Event, rebound: threading.Event, monkeypatch) -> None:
    """In production a 401 runs the store's re-mint ladder inside the read's bounded wait; a ladder that overruns leaves the
    caller with a ``TimeoutError`` and the real refusal in the worker. The worker tells the lease, not the caller."""
    monkeypatch.setattr(peek_state, "READ_DEADLINE_S", 0.3)
    server = machine.process()
    before = _who(server, THREAD_A)
    assert _peek_fails(server, status=401, late=True) == peek_state.NOTICE_UNCHECKED, "the prompt did not wait for it"
    assert not _lease_of(THREAD_A)._suspect  # noqa: SLF001
    machine.gate.set()
    assert noted.wait(5), "the late refusal was never put to the lease"
    assert rebound.wait(5), "and the worker started the identity again (nexus-c6t9v.3.10), with no call of the thread's to do it"
    assert not _lease_of(THREAD_A)._suspect and _lease_of(THREAD_A).token != before["token"]  # noqa: SLF001 — before any later call
    after = _who(server, THREAD_A)
    assert after["identity"] == before["identity"] and after["token"] != before["token"], "the late refusal reached the lease"


def test_a_refusal_of_an_older_token_does_not_mark_a_lease_that_was_rebound_since(
        machine: Machine, peek_state, noted: threading.Event, monkeypatch) -> None:
    monkeypatch.setattr(peek_state, "READ_DEADLINE_S", 0.3)
    server = machine.process()
    before = _who(server, THREAD_A)
    assert _peek_fails(server, status=401, late=True) == peek_state.NOTICE_UNCHECKED   # the read went out with before's token
    machine.now[0] += 4000
    after = _who(server, THREAD_A)                                                     # a sleep lapsed it and it was rebound
    assert after["token"] != before["token"]
    machine.gate.set()
    assert noted.wait(5)
    assert not _lease_of(THREAD_A)._suspect, "the refusal was for a token this lease no longer holds"  # noqa: SLF001
    lease = _lease_of(THREAD_A)
    lease.suspect(after["token"])
    assert lease._suspect, "a refusal of the token it holds does mark it"  # noqa: SLF001


def test_a_start_refused_after_a_mark_leaves_the_lease_lapsed_and_retries_by_the_back_off(
        machine: Machine, peek_state) -> None:
    server = machine.process()
    before = _who(server, THREAD_A)
    real, starts = machine.engine.bind, []

    def refuse_start(identity, event, generation, evidence=None, **kwargs):
        if event == "start":
            starts.append(identity)
            raise IdentityApiError(503, "unavailable", "the engine cannot start it now", {})
        return real(identity, event, generation, evidence, **kwargs)

    machine.engine.bind = refuse_start  # type: ignore[method-assign]
    _peek_fails(server, status=401)
    assert _who(server, THREAD_A) == {"identity": None} and len(starts) == 1, "lapsed, and tried once"
    for _ in range(3):
        _who(server, THREAD_A)
    assert len(starts) == 1, "calls inside the window do not ask again"
    machine.now[0] += identity_lease.ENSURE_RETRY_S + 1
    _who(server, THREAD_A)
    assert len(starts) == 2, "a later call tries again"
    assert len(machine.engine.ids_called("create_ephemeral")) == 1, "no second identity beside the lapsed one"
    machine.engine.bind = real  # type: ignore[method-assign]
    machine.now[0] += identity_lease.ENSURE_RETRY_S + 1
    after = _who(server, THREAD_A)
    assert after["identity"] == before["identity"] and after["token"] != before["token"]


@pytest.mark.parametrize("status, code", [(404, "unknown_identity"), (409, "not_held")])
def test_a_start_the_engine_answers_404_or_409_after_a_mark_goes_down_the_existing_lapse_path(
        machine: Machine, peek_state, status: int, code: str) -> None:
    """The mark adds no recovery of its own: a start the engine will not take (the identity ended or was reaped meanwhile)
    is the lapse path of ``_recover_lapse``, which binds again through ``_bind_process`` and lets the listeners know."""
    server = machine.process()
    before = _who(server, THREAD_A)
    real = machine.engine.bind

    def refuse_start(identity, event, generation, evidence=None, **kwargs):
        if event == "start":
            raise IdentityApiError(status, code, "the engine will not start it", {})
        return real(identity, event, generation, evidence, **kwargs)

    machine.engine.bind = refuse_start  # type: ignore[method-assign]
    heard: list[str | None] = []
    identity_lease.add_identity_listener(heard.append)
    try:
        _peek_fails(server, status=401)
        after = _who(server, THREAD_A)
    finally:
        identity_lease.remove_identity_listener(heard.append)
    assert after["identity"] == before["identity"] and after["token"] != before["token"], (
        "the process still holds the identity, so the bind that follows resumes it: no second identity, a new token")
    assert [c[1] for c in machine.engine.ids_called("bind")] == ["resume"]
    assert len(machine.engine.ids_called("create_ephemeral")) == 1
    assert heard == [None, before["identity"]], "the listeners heard of the lapse and then of the identity"


def test_repeated_refusals_of_a_live_token_make_one_start_per_back_off_window(machine: Machine) -> None:
    """RDR-268 Open Question 1 (nexus-c6t9v.2.21): a 401 on the mailbox read marks the thread's lease suspect and the next
    call starts the identity again (since nexus-c6t9v.3.10 the refused prompt itself, then the first call after each window), once per
    ``ENSURE_RETRY_S``, so an engine that keeps refusing is not asked at every prompt."""
    from tests._mcp_inproc import call_tool  # noqa: PLC0415

    server = machine.process()
    before = _who(server, THREAD_A)

    def starts() -> int:
        return len([c for c in machine.engine.ids_called("bind") if c[1] == "start"])

    def refused() -> str:
        return _peek_fails(server)

    from nexus.mcp import mail_peek  # noqa: PLC0415

    mail_peek.reset_for_tests()
    assert refused() == mail_peek.NOTICE_UNCHECKED and starts() == 1, (
        "the prompt that meets the refusal starts the identity again (nexus-c6t9v.3.10), reads once more and meets another")
    assert refused() == mail_peek.NOTICE_UNCHECKED and starts() == 1, "the next prompt is inside the window: it only says so"
    for _ in range(3):
        _who(server, THREAD_A)
        assert starts() == 1, "a suspect lease inside the window waits"
    machine.now[0] += identity_lease.ENSURE_RETRY_S + 1
    _who(server, THREAD_A)
    assert starts() == 2, "a later call tries again"
    after = _who(server, THREAD_A)
    assert after["identity"] == before["identity"] and after["token"] != before["token"]
    assert len(machine.engine.ids_called("create_ephemeral")) == 1
    mail_peek.reset_for_tests()


def test_a_claude_owned_lease_is_not_made_suspect_by_a_refusal(tmp_path: Path) -> None:
    """The signal reaches process-owned leases only: a Claude-owned lease binds again through its SessionStart hook, and
    a refusal of its token leaves it renewing and refreshing as before."""
    from nexus.identity.token_file import TokenFile, token_path, write_token_file  # noqa: PLC0415

    machine = Machine(tmp_path)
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
    lease.suspect()
    assert lease._ready() and not lease._suspect, "nothing was marked"  # noqa: SLF001
    before = len(machine.engine.calls)
    lease.ensure_live()
    assert len(machine.engine.calls) == before, "a ready lease is not touched, by ensure_live or by any signal"
    machine.now[0] += identity_lease.HEARTBEAT_S
    report = lease.tick()
    assert report.renewed and lease.bound and lease.token == "tok-0"
    assert not [c for c in machine.engine.ids_called("bind") if c[1] in ("start", "resume")]


def test_a_process_whose_os_start_time_is_unreadable_has_no_session(monkeypatch) -> None:
    class _Procs:
        host = HOST

        def os_start(self, pid: int) -> None:
            return None

    monkeypatch.setattr(identity_lease, "Processes", _Procs)
    assert identity_lease.process_session("codex", SESSION, name="x") is None


def test_the_standalone_start_makes_no_lease_when_the_process_start_is_unreadable(monkeypatch) -> None:
    monkeypatch.setattr(identity_lease, "_LEASE", None)
    monkeypatch.setattr(identity_lease, "_THREAD", None)
    monkeypatch.setattr(identity_lease, "process_session", lambda *a, **k: None)
    monkeypatch.setenv("NX_MCP_HOST", "example")
    monkeypatch.setenv("NX_SESSION_ID", SESSION)
    monkeypatch.delenv("NX_IDENTITY_LEASE", raising=False)
    monkeypatch.delenv("NX_IDENTITY_BIND", raising=False)
    assert identity_lease.start() is None and identity_lease._LEASE is None  # noqa: SLF001
    token_header.reset_for_tests()
