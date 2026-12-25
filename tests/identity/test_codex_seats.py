# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: client
# guards: nexus-5movx
"""Thread-only promotion and seat recovery. The stdio journey also exercises the data credential on a real engine."""
from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path

import pytest
from mcp.server.mcpserver import MCPServer

from nexus.identity.bind_client import IdentityApiError, IdentityClient
from nexus.mcp import identity_lease, thread_identity
from tests._mcp_inproc import call_tool
from tests.identity.codex_machine import THREAD_A, THREAD_B, Machine, release


@pytest.fixture
def machine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Machine]:
    machine = Machine(tmp_path)
    monkeypatch.setattr(IdentityClient, "from_config", lambda: machine.engine)
    try:
        yield machine
    finally:
        release(machine)


def _server(machine: Machine) -> MCPServer:
    server = machine.process()
    server.tool()(thread_identity.identity_promote)
    return server


def _who(server: MCPServer, thread: str) -> dict:
    result = call_tool(server, "whoami", meta={"threadId": thread})
    assert not result.is_error
    return json.loads(result.content[0].text)


@pytest.mark.parametrize("operation", ["initial", "resume", "lapse"])
def test_a_delayed_ephemeral_write_cannot_displace_a_named_mailbox(machine: Machine, operation: str) -> None:
    server = machine.process()
    sid = thread_identity.thread_session_id(THREAD_A)
    engine = machine.engine
    if operation != "initial":
        prior = _who(server, THREAD_A)
        if operation == "resume":
            machine.exit()
            server = machine.process()
        else:
            machine.now[0] += 4000
    winner = engine.create_ephemeral(display_name="winner", created_by="session", evidence={
        "session_id": sid, "host": "other", "pid": 9999, "started_at": 20})["id"]
    engine.promote(winner, "winner")
    if operation == "initial":
        def stale_session(key):
            raise IdentityApiError(404, "unknown_session", "not yet indexed")
        engine.session = stale_session
    if operation == "resume":
        engine.session = lambda key: {"identity": prior["identity"], "generation": 1, "current_generation": 1}
    assert _who(server, THREAD_A)["identity"] is None
    assert engine.sessions[sid] == (winner, 1)


def test_ephemeral_resume_keeps_a_mismatched_index_pending(machine: Machine) -> None:
    target = _who(machine.process(), THREAD_A)["identity"]
    machine.exit()
    machine.engine.records[target]["generation"] += 1
    assert _who(machine.process(), THREAD_A)["identity"] is None
    assert machine.engine.sessions[thread_identity.thread_session_id(THREAD_A)] == (target, 1)


def test_child_promotes_only_itself_with_its_own_token_even_when_sharing_a_tree(machine: Machine) -> None:
    server = _server(machine)
    parent = _who(server, THREAD_A)
    child = _who(server, THREAD_B)
    sent = []
    promote = machine.engine.promote

    def capture(identity, name, *, token):
        sent.append((identity, token.token, token.generation))
        return promote(identity, name, token=token)

    machine.engine.promote = capture
    meta = {"threadId": THREAD_B, "sessionId": THREAD_A}
    result = call_tool(server, "identity_promote", {"name": "child"}, meta=meta)
    assert not result.is_error, result.content
    assert sent == [(child["identity"], child["token"], child["generation"])]
    assert child["token"] not in str(result) and parent["token"] not in str(result)
    assert machine.engine.alias("child")["identity"] == child["identity"]
    assert machine.engine.show(parent["identity"])["kind"] == "ephemeral"
    assert call_tool(server, "identity_promote", {"name": "renamed"}, meta=meta).is_error
    assert len(sent) == 1


@pytest.mark.parametrize("argument", ["identity", "token", "token_file", "threadId"])
def test_a_caller_cannot_supply_a_target_or_credentials(machine: Machine, argument: str) -> None:
    server = _server(machine)
    other = _who(server, THREAD_B)
    result = call_tool(server, "identity_promote", {"name": "example", argument: other["identity"]},
                       meta={"threadId": THREAD_A})
    assert result.is_error
    assert not machine.engine.ids_called("promote")


@pytest.mark.parametrize("case", ["no-thread", "unbound", "stale", "wrong-index", "expired", "released", "moved",
                                   "host", "pid", "started_at"])
def test_missing_or_stale_authority_cannot_promote(machine: Machine, case: str) -> None:
    server = _server(machine)
    me = _who(server, THREAD_A)
    sid = thread_identity.thread_session_id(THREAD_A)
    meta = {"threadId": THREAD_A}
    if case == "no-thread":
        meta = {}
    elif case == "unbound":
        machine.no_lease.add(THREAD_B)
        meta = {"threadId": THREAD_B, "sessionId": THREAD_A}
    elif case == "stale":
        machine.engine.records[me["identity"]]["generation"] += 1
    elif case == "moved":
        machine.engine.records[me["identity"]]["holder"]["session_id"] = thread_identity.thread_session_id(THREAD_B)
    elif case in ("host", "pid", "started_at"):
        machine.engine.records[me["identity"]]["holder"][case] = "other" if case == "host" else 9876
    elif case == "wrong-index":
        machine.engine.sessions[sid] = (_who(server, THREAD_B)["identity"], me["generation"])
    elif case == "expired":
        lease = thread_identity._IDENTITIES.lease(THREAD_A)  # noqa: SLF001
        lease.token_expires_at = 1
        lease.ensure_live = lambda: None  # expiry between middleware and dispatch
    else:
        machine.engine.records[me["identity"]]["state"] = "unheld"
    result = call_tool(server, "identity_promote", {"name": "example"}, meta=meta)
    assert result.is_error and me["token"] not in str(result)
    assert not machine.engine.ids_called("promote")


def test_engine_refusal_is_sanitized_and_never_retried_without_the_token(machine: Machine) -> None:
    server = _server(machine)
    me = _who(server, THREAD_A)
    attempts = []

    def refuse(identity, name, *, token):
        attempts.append(token.token)
        raise IdentityApiError(403, "identity_token_required", "secret " + token.token)

    machine.engine.promote = refuse
    result = call_tool(server, "identity_promote", {"name": "example"}, meta={"threadId": THREAD_A})
    assert result.is_error and me["token"] not in str(result)
    assert attempts == [me["token"]]


@pytest.mark.parametrize("released", [False, True])
def test_token_recovery_after_sleep_respects_a_seat_release(machine: Machine, released: bool) -> None:
    server = machine.process()
    me = _who(server, THREAD_A)
    target = me["identity"]
    machine.engine.promote(target, "example")
    if released:
        machine.engine.bind(target, "release", me["generation"], machine.engine.show(target)["holder"])
    heard: list[str | None] = []
    identity_lease.add_identity_listener(heard.append)
    try:
        machine.now[0] += 4000
        again = _who(server, THREAD_A)
    finally:
        identity_lease.remove_identity_listener(heard.append)
    assert heard == [None, again["identity"]] and again["identity"] is not None
    if released:
        assert machine.engine.show(target)["state"] == "unheld"
        assert again["identity"] != target
    else:
        assert again["identity"] == target and again["token"] != me["token"]


@pytest.mark.parametrize("reserved", [True, False])
def test_a_lapsed_remote_seat_waits_for_the_engine_reservation(machine: Machine, reserved: bool) -> None:
    target = _who(machine.process(), THREAD_A)["identity"]
    machine.engine.promote(target, "example")
    machine.exit()
    rec = machine.engine.records[target]
    rec.update(state="lapsed", reserved_until=machine.engine.now() + (60 if reserved else -60))
    rec["holder"]["host"] = "remote"
    assert _who(machine.process(), THREAD_A)["identity"] == (None if reserved else target)
    assert machine.engine.session(thread_identity.thread_session_id(THREAD_A))["identity"] == target


def test_a_changed_generation_after_sleep_notifies_subscribers_once(machine: Machine) -> None:
    server = machine.process()
    me = _who(server, THREAD_A)
    target = me["identity"]
    machine.engine.promote(target, "example")
    rec = machine.engine.records[target]
    machine.engine.bind(target, "takeover", me["generation"], {**rec["holder"], "pid": 9500})
    heard = []
    identity_lease.add_identity_listener(heard.append)
    try:
        machine.now[0] += 4000
        again = _who(server, THREAD_A)
    finally:
        identity_lease.remove_identity_listener(heard.append)
    assert again["generation"] > me["generation"] and heard == [None, target]


def test_lapsed_seat_reports_the_new_holder_until_it_exits(machine: Machine) -> None:
    server = machine.process()
    me = _who(server, THREAD_A)
    target = me["identity"]
    machine.engine.promote(target, "example")
    holder = machine.engine.show(target)["holder"]
    machine.procs.start(9500, holder["proc_start"], registry=False)
    machine.engine.bind(target, "takeover", me["generation"], {**holder, "pid": 9500})
    machine.now[0] += 4000
    assert _who(server, THREAD_A)["identity"] is None
    lease = thread_identity._IDENTITIES.lease(THREAD_A)  # noqa: SLF001
    assert lease.held_by_text == "pid 9500"
    machine.procs.stop(9500)
    lease.tick()
    assert lease.held_by_text == ""
    assert _who(server, THREAD_A)["identity"] == target


def test_a_live_holder_keeps_the_seat_index_until_it_exits(machine: Machine) -> None:
    me = _who(machine.process(), THREAD_A)
    machine.engine.promote(me["identity"], "example")
    thread_identity.shutdown()  # registry is gone, but the process still runs
    server = machine.process()
    assert _who(server, THREAD_A)["identity"] is None
    sid = thread_identity.thread_session_id(THREAD_A)
    assert machine.engine.session(sid)["identity"] == me["identity"]
    machine.procs.stop(4001)
    machine.now[0] += 90
    assert _who(server, THREAD_A)["identity"] == me["identity"]


@pytest.mark.parametrize("case", ["restart", "held", "released", "moved", "new-generation", "race"])
def test_resume_requires_the_current_seat_binding_for_this_thread(machine: Machine, case: str) -> None:
    me = _who(machine.process(), THREAD_A)
    target = me["identity"]
    machine.engine.promote(target, "example")
    machine.exit()
    rec = machine.engine.records[target]
    if case == "held":
        rec["holder"]["pid"] = 8001
        machine.procs.start(8001, rec["holder"]["proc_start"], registry=False)
    elif case == "released":
        rec.update(state="unheld", holder=None)
    elif case == "moved":
        rec["holder"]["session_id"] = thread_identity.thread_session_id(THREAD_B)
    elif case == "new-generation":
        rec["generation"] += 1
    elif case == "race":
        bind = machine.engine.bind

        def race(identity, event, generation, evidence, **kwargs):
            if event == "resume":
                rec["generation"] += 1
            return bind(identity, event, generation, evidence, **kwargs)

        machine.engine.bind = race
    again = _who(machine.process(), THREAD_A)
    resumes = [c for c in machine.engine.ids_called("bind") if c[1] == "resume"]
    if case == "restart":
        assert again["identity"] == target and again["generation"] > me["generation"]
        assert again["token"] != me["token"] and resumes[0][3]["holder_gone"]
    elif case in ("held", "new-generation", "race"):
        assert again["identity"] is None and len(resumes) == (1 if case == "race" else 0)
        assert machine.engine.session(thread_identity.thread_session_id(THREAD_A))["identity"] == target
    else:
        assert again["identity"] not in (None, target) and not resumes
    assert machine.engine.alias("example")["identity"] == target


@pytest.mark.parametrize("change", ["release", "session", "concurrent", "host", "index"])
def test_thread_resume_rechecks_the_owner_under_contention(machine: Machine, change: str) -> None:
    target = _who(machine.process(), THREAD_A)["identity"]
    machine.engine.promote(target, "example")
    machine.exit()
    sid = thread_identity.thread_session_id(THREAD_A)
    rec = machine.engine.records[target]
    bind, show, session = machine.engine.bind, machine.engine.show, machine.engine.session

    def during_bind(identity, event, generation, evidence, **kwargs):
        if event == "resume":
            if change == "release":
                bind(identity, "release", generation, rec["holder"])
            elif change == "session":
                rec["holder"]["session_id"] = "other"
        return bind(identity, event, generation, evidence, **kwargs)

    def during_show(identity):
        if change == "concurrent" and rec["generation"] == 1:
            machine.procs.start(8888, rec["holder"]["proc_start"], registry=False)
            bind(identity, "resume", 1, {**rec["holder"], "pid": 8888, "holder_gone": dict(rec["holder"])})
        return show(identity)

    if change == "host":
        rec["holder"].update(host="elsewhere", pid=4002)
    if change == "index":
        machine.engine.session = lambda key: {**session(key), "current_generation": 9}
    machine.engine.bind = during_bind
    machine.engine.show = during_show
    assert _who(machine.process(), THREAD_A)["identity"] is None
    assert session(sid)["identity"] == target
    assert len(machine.engine.ids_called("create_ephemeral")) == 1
    if change == "release":
        assert rec["state"] == "unheld"
    if change == "session":
        assert rec["holder"]["session_id"] == "other"
