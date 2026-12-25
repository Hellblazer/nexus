# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: client
# guards: nexus-c6t9v.2.16; src/nexus/mcp/thread_identity.py; src/nexus/mcp/identity_lease.py; src/nexus/mcp/mail_peek.py; src/nexus/tuple_directory.py; src/nexus/mcp/subscriptions.py
"""After a reconnect a Codex thread replies from its ACTIVE mailbox, against a real engine (RDR-268 Step 8, Open Question 3).

Two single-process shapes. A rebind keeps the address (``test_codex_rebind_engine.py``): the token and generation change and
every reply, the ``mailbox/<identity>`` subscription and the prompt-time mail read must use the new ones. A thread whose
identity the engine no longer holds (ended, with no holder) binds a NEW address: replies are addressed from the new mailbox, the old id is refused as
a ``from_address``, the subscription follows, and the mail left at the old address is not shown (268-research-15: it is
neither recovered nor forwarded; it stays where it is). An identity a running process HOLDS is never replaced: the newcomer
waits, with a notice naming the holder, and takes up the same identity once the holder is gone (option C, nexus-c6t9v.2.16). A
thread let go for the cap RELEASES its identity (Sam 2026-12-18, board ask rdr268-held-thread): another process takes the same
identity up at once, with its mail, and the thread that returns to the same process takes it up again; the release is sent
from a worker and tried again while the engine cannot be reached; on an engine that refuses it for good the identity stays
open and held, and another process waits as it does for any live holder. A row reads the engine only after the process's
release workers have settled (``_Live.settled``). A released identity the engine has since removed is not taken up: the
returning thread binds a new one (nexus-fban1).

The rows reuse the machinery of ``test_codex_rebind_engine.py`` and are run by tests/identity/test_identity_engine_journeys.py
on its one tenant (``NX_ROWS=codex_address_recheck_engine`` runs these alone). Each row has a thread of its own.
"""
from __future__ import annotations

import itertools
import json
from collections.abc import Iterator
from contextlib import contextmanager
from types import SimpleNamespace
from typing import Any

import pytest
from mcp.server.mcpserver import MCPServer

from nexus import tuple_directory
from nexus import mcp_infra
from nexus.identity import token_header
from nexus.identity.bind_client import SCOPE_TENANT, IdentityApiError, IdentityClient
from nexus.mcp import core, identity_lease, subscriptions, thread_identity
from nexus.mcp import mail_peek as mp
from tests import _tenant_pool
from tests._mcp_inproc import call_tool
from tests.identity.conftest import World
from tests.identity.test_codex_rebind_engine import _codex, _Codex, _Flaky

TREE = "019e2222-aaaa-7000-8000-0000000{n:05d}"


def _thread(n: int) -> str:
    return TREE.format(n=n)


class _Reads:
    """The owner-only reads of a row, as the peek makes them: the body each one carried."""

    def __init__(self, codex: _Codex) -> None:
        self.payloads: list[dict] = []
        real = codex._read  # noqa: SLF001
        codex._read = lambda payload, timeout: (self.payloads.append(dict(payload)), real(payload, timeout))[1]  # type: ignore[method-assign]


@contextmanager
def _addressed(world: World) -> Iterator[tuple[_Codex, _Reads]]:
    """The row's Codex machinery under ``NX_MCP_HOST=codex``, with ``mailbox_send`` writing to the row's engine."""
    with _codex(world) as codex, pytest.MonkeyPatch.context() as monkeypatch:
        monkeypatch.setenv("NX_MCP_HOST", "codex")
        monkeypatch.setattr(core, "_t2_index_write", lambda fn, op="": fn(SimpleNamespace(tuples=codex.store)))
        monkeypatch.setattr(core, "identity_alias_lookup", lambda: None)
        monkeypatch.setattr(core, "identity_session_lookup", lambda: None)
        yield codex, _Reads(codex)


def _probe(server: MCPServer, reply_to: str) -> None:
    """The reply surfaces of a thread's call: the default sender, a reply's ``from``, the ``from_address`` check, and the
    real ``mailbox_send`` tool function."""

    @server.tool()
    def addr() -> str:
        out: dict[str, Any] = {}
        try:
            out["sender"] = tuple_directory.resolve_default_sender()
        except tuple_directory.DirectoryResolutionError as exc:
            out["sender_error"] = str(exc)
        try:
            reply = tuple_directory.default_reply_from({"subspace": f"mailbox/{reply_to}", "dims": {}},
                                                      tuple_directory.resolve_default_sender)
            out["reply_from"] = reply["dims"]["from"]
        except tuple_directory.DirectoryResolutionError as exc:
            out["reply_error"] = str(exc)
        return json.dumps(out)

    @server.tool()
    def own(address: str) -> str:
        try:
            return json.dumps({"ok": tuple_directory.check_from_address_is_own(address)})
        except tuple_directory.DirectoryResolutionError as exc:
            return json.dumps({"error": str(exc)})

    @server.tool()
    def send(body: str, from_address: str | None = None) -> str:
        return json.dumps(core.mailbox_send(reply_to, body=body, from_address=from_address))

    @server.tool()
    def box(set_id: str) -> str:
        """The subscription mailbox of the call's thread, as the listing tools read it."""
        return json.dumps({"mailbox": _SETS[set_id].identity_mailbox, "set": _SETS[set_id].identity})


_SETS: dict[str, subscriptions.SubscriptionSet] = {}
_REPLIES = itertools.count(1)


@contextmanager
def _follower(thread: str) -> Iterator[subscriptions.SubscriptionSet]:
    """The thread's subscription set, following its lease as ``subscriptions.get_or_load`` makes it."""
    subs = subscriptions.SubscriptionSet(session_id=thread_identity.thread_session_id(thread))
    subscriptions._follow_identity(subs)  # noqa: SLF001
    _SETS[thread] = subs
    try:
        yield subs
    finally:
        subscriptions.reset_cache()
        identity_lease.remove_identity_listener(subs._identity_listener) if subs._identity_listener else None  # noqa: SLF001
        _SETS.pop(thread, None)


def _call(server: MCPServer, thread: str, tool: str, **args: Any) -> dict:
    result = call_tool(server, tool, args or None, meta={"threadId": thread, "sessionId": thread})
    assert not result.is_error, result.content
    return json.loads(result.content[0].text)


def _stamped(codex: _Codex, address: str, body: str) -> dict:
    """The mailbox row the engine holds at *address* whose body is *body*."""
    found = [r for r in codex.store.rd(f"mailbox/{address}", {"to": address}, n=20) if r.body == body]
    assert len(found) == 1, f"{len(found)} rows with that body at {address}"
    return found[0].dims


def _replies_come_from(codex: _Codex, server: MCPServer, thread: str, active: str, stale: str | None) -> None:
    """Every reply surface of the thread's call names *active*; *stale*, when given, is refused as a ``from_address``."""
    said = _call(server, thread, "addr")
    assert said == {"sender": active, "reply_from": active}, said
    assert _call(server, thread, "own", address=active) == {"ok": active}
    if stale is not None:
        refused = _call(server, thread, "own", address=stale)
        assert "error" in refused and stale in refused["error"] and active in refused["error"], refused
        refused_send = _call(server, thread, "send", body=f"stale-{thread[-5:]}", from_address=stale)
        assert "error" in refused_send and "tuple_id" not in refused_send, refused_send
    body = f"reply-{thread[-5:]}-{next(_REPLIES)}"
    sent = _call(server, thread, "send", body=body)
    assert sent["from"] == active and sent["to"] == codex.sender, sent
    assert _stamped(codex, sent["to"], body)["from"] == active, "the engine holds the reply as sent from the active mailbox"


def _peek(server: MCPServer, thread: str) -> str:
    """What the thread's next prompt is told (``_Codex.peek`` for a thread of the row's own)."""
    result = call_tool(server, "mailbox_peek", meta={"threadId": thread, "sessionId": thread})
    assert not result.is_error, result.content
    text = result.content[0].text if result.content else ""
    return json.loads(text)["hookSpecificOutput"]["additionalContext"] if text else ""


def _start(codex: _Codex, pid: int, thread: str) -> tuple[MCPServer, dict]:
    server = codex.process(pid)
    _probe(server, codex.sender)
    return server, _call(server, thread, "whoami")


def row_a_restart_that_rebinds_the_same_address_replies_from_it_with_the_fresh_token(world: World) -> None:
    """nexus-c6t9v.2.16 (a): the new process takes the identity up again at generation + 1 with a new token; the default
    sender, a reply's ``from``, the ``from_address`` check and a send all name that address, and the prompt-time read (which
    needs the fresh token) shows the mail that waited."""
    thread = _thread(1)
    with _addressed(world) as (codex, reads):
        first, before = _start(codex, 5101, thread)
        _replies_come_from(codex, first, thread, before["identity"], None)
        sent = codex.send(before["identity"], "waiting")
        codex.exit(5101)
        second, after = _start(codex, 5102, thread)
        assert after["identity"] == before["identity"] and after["generation"] == before["generation"] + 1
        assert after["token"] != before["token"]
        _replies_come_from(codex, second, thread, before["identity"], None)
        shown = _peek(second, thread)
        assert shown.count(mp.REFERENCE_PREFIX) == 1 and sent in shown, shown
        assert reads.payloads and "since" not in reads.payloads[-1], "a restart starts the read from the top: the cursor went with the process"


def row_a_lapse_that_rebinds_the_same_address_in_process_keeps_replies_and_the_subscription_on_it(world: World) -> None:
    """nexus-c6t9v.2.16 (a), in process: a sleep past the token's life starts the identity again at the same address with a
    new token; the subscription set heard of the lapse and of the rebind and ends on the same mailbox, and replies use it."""
    thread = _thread(2)
    with _addressed(world) as (codex, _reads), _follower(thread) as subs:
        server, before = _start(codex, 5201, thread)
        _replies_come_from(codex, server, thread, before["identity"], None)
        assert subs.identity == before["identity"]
        world.now += 4000
        sent = codex.send(before["identity"], "during-the-lapse")
        shown = _peek(server, thread)                       # the next prompt rebinds first
        assert shown.count(mp.REFERENCE_PREFIX) == 1 and sent in shown, shown
        after = _call(server, thread, "whoami")
        assert after["identity"] == before["identity"] and after["token"] != before["token"]
        _replies_come_from(codex, server, thread, before["identity"], None)
        assert subs.identity == before["identity"]
        assert _call(server, thread, "box", set_id=thread) == {"mailbox": f"mailbox/{before['identity']}", "set": before["identity"]}


def _end_in_engine(world: World, before: dict) -> None:
    """The engine no longer holds the thread's identity: its binding ended (a reaped or retired seat), with no holder."""
    world.data_client.bind(before["identity"], "end", before["generation"])
    assert world.identity(before["identity"])["state"] == "ended"


def row_a_thread_whose_identity_the_engine_ended_binds_a_new_address_and_replies_from_it(world: World) -> None:
    """nexus-c6t9v.2.16 (b): the thread's identity ended while no process held it, so the next process cannot take it up and
    binds a new one (no live holder: nothing is being split). Replies, the subscription and the prompt-time read use the
    new address, the old id is refused as a ``from_address``, and the mail left at the old address is not shown, not
    forwarded and not consumed (268-research-15). Mail sent to the new address is shown."""
    thread = _thread(3)
    with _addressed(world) as (codex, _reads):
        first, before = _start(codex, 5301, thread)
        old_mail = codex.send(before["identity"], "left-at-the-old-address")
        codex.exit(5301)
        _end_in_engine(world, before)
        with _follower(thread) as subs:
            second, after = _start(codex, 5302, thread)
            old, new = before["identity"], after["identity"]
            assert new and new != old, "the thread holds a new address"
            assert world.events(old) == ["start", "end"], "the old identity was not revived or bound again"
            _replies_come_from(codex, second, thread, new, old)
            assert subs.identity == new, "the subscription set followed to the new mailbox"
            assert _call(second, thread, "box", set_id=thread) == {"mailbox": f"mailbox/{new}", "set": new}
            assert _peek(second, thread) == "", "nothing waits at the new address, and the old mail is not shown"
            fresh = codex.send(new, "at-the-new-address")
            shown = _peek(second, thread)
            assert shown.count(mp.REFERENCE_PREFIX) == 1 and fresh in shown and old_mail not in shown, shown
            left = codex.store.rd(f"mailbox/{old}", {"to": old}, n=5)
            assert [r.id for r in left] == [old_mail], "the old mail stays where it was left: not forwarded, not consumed"


class _Live:
    """One of several live processes on a row's host. ``thread_identity.install`` keeps its registry and its token header
    in module state, which the next process's install replaces; this holds the state of one process and puts it back
    before a call on its server, so two servers run side by side."""

    _STATE = ((thread_identity, "_IDENTITIES"), (token_header, "_LEASE_OWNER"), (token_header, "_PROCESS_RECORD"),
              (token_header, "_ON_REFUSED"), (subscriptions, "_CALL_IDENTITY"), (mcp_infra, "_t1_call_provider"))

    def __init__(self, server: MCPServer) -> None:
        self.server = server
        self.state = [getattr(owner, name) for owner, name in self._STATE]

    def activate(self) -> _Live:
        for (owner, name), value in zip(self._STATE, self.state, strict=True):
            setattr(owner, name, value)
        return self

    def call(self, thread: str, tool: str, **args: Any) -> dict:
        return _call(self.activate().server, thread, tool, **args)

    def peek(self, thread: str) -> str:
        return _peek(self.activate().server, thread)

    def settled(self) -> None:
        """Wait for the release workers of this process: an eviction sends its release from a worker, so a row reads the
        engine only after they have settled."""
        assert self.activate().state[0].wait_releases(30), "the release workers settled"


def _counting_creates(codex: _Codex) -> list[str]:
    """Count initial, replacement and legacy creates so a fallback cannot hide a duplicate."""
    made: list[str] = []

    def counting(real):
        def create(*args: Any, **kwargs: Any) -> dict:
            view = real(*args, **kwargs)
            made.append(view["id"])
            return view
        return create

    for method in ("create_thread", "replace_thread", "create_ephemeral"):
        setattr(codex.client, method, counting(getattr(codex.client, method)))
    return made


def _two_processes(codex: _Codex, thread: str) -> tuple[_Live, dict, _Live, dict]:
    """A holds the thread's identity; B, a second process for the same thread, starts while A runs."""
    first, held = _start(codex, 5601, thread)
    a = _Live(first)
    second, none = _start(codex, 5602, thread)
    return a, held, _Live(second), none


def row_a_second_process_on_a_held_thread_binds_nothing_and_takes_the_identity_up_when_the_holder_is_gone(world: World) -> None:
    """nexus-c6t9v.2.16, option C (the two-process case): A is live and holds the thread's identity; B starts for the same
    thread. B shows the notice that names A's pid, its replies are refused (no address), and the engine makes no second
    identity. Mail is sent to the held address; A exits; B's next prompt takes up the SAME identity and shows that mail."""
    thread = _thread(6)
    with _addressed(world) as (codex, _reads):
        made = _counting_creates(codex)
        a, held, b, none = _two_processes(codex, thread)
        i1 = held["identity"]
        assert i1 and none == {"identity": None}, "B has no identity while A holds it"
        assert b.peek(thread) == mp.NOTICE_HELD.format(who="pid 5601"), "B's prompt names the holder"
        said = b.call(thread, "addr")
        assert "No active MCP session identity" in said["sender_error"] and "reply_from" not in said, said
        refused = b.call(thread, "send", body="from-b")
        assert "No active MCP session identity" in refused["error"] and "tuple_id" not in refused, refused
        assert codex.store.rd(f"mailbox/{codex.sender}", {"to": codex.sender}, n=5) == [], "nothing was sent from B"
        sent = codex.send(i1, "waiting-for-the-holder")
        assert made == [i1] and world.events(i1) == ["start"], "no second identity, and B bound nothing"
        a.activate()
        codex.exit(5601)                                                 # A's process ends: the check finds it gone
        world.now += identity_lease.ENSURE_RETRY_S + 1
        shown = b.peek(thread)
        assert shown.count(mp.REFERENCE_PREFIX) == 1 and sent in shown, f"B's next prompt shows the mail that waited: {shown}"
        after = b.call(thread, "whoami")
        assert after["identity"] == i1 and after["generation"] == held["generation"] + 1 and after["token"] != held["token"]
        assert b.call(thread, "addr") == {"sender": i1, "reply_from": i1}
        assert made == [i1], "no second identity was ever created"
        assert world.events(i1) == ["start", "resume"]
        assert world.client.session(thread_identity.thread_session_id(thread))["identity"] == i1


def row_a_holder_that_stopped_renewing_but_whose_process_runs_is_not_taken_over(world: World) -> None:
    """nexus-c6t9v.2.16, a hung holder: A's process runs and its renewals stop, so the engine lapses the identity, and then
    its 10-minute reservation passes. B finds the pid alive (no verdict that it is gone) and the host the same, so the engine
    never frees the identity to it: B waits until A's process is gone. Pins what the engine does today. The same wait is what
    a thread LET GO FOR THE CAP meets on an engine that refuses the release (the last row): its identity stays open and held
    by the live pid that let it go, though that process no longer serves the thread."""
    thread = _thread(7)
    with _addressed(world) as (codex, _reads):
        made = _counting_creates(codex)
        a, held, b, _none = _two_processes(codex, thread)
        i1 = held["identity"]
        for seconds in (400, 2000):                                      # lapsed (300 s), then past the reservation (900 s)
            world.lapse(i1, seconds)
            world.now += identity_lease.ENSURE_RETRY_S + 1
            assert b.peek(thread) == mp.NOTICE_HELD.format(who="pid 5601"), f"still held after {seconds} s without a renewal"
        assert world.identity(i1)["state"] in ("live", "lapsed") and made == [i1]
        a.activate()
        codex.exit(5601)
        world.now += identity_lease.ENSURE_RETRY_S + 1
        b.peek(thread)
        assert b.call(thread, "whoami")["identity"] == i1, "the holder's process is gone: B takes the identity up"
        assert made == [i1]


def row_a_thread_let_go_for_the_cap_that_returns_takes_up_its_own_identity_with_its_mail(world: World) -> None:
    """nexus-c6t9v.2.16, the eviction path: a thread let go for the cap releases its identity. The thread that returns is
    this process again (one ``started_at`` per session), so it takes the same identity up at the next generation: no second
    address, replies from it, and the mail that waited is shown."""
    thread, other = _thread(8), _thread(9)
    with _addressed(world) as (codex, _reads), pytest.MonkeyPatch.context() as monkeypatch:
        monkeypatch.setattr(thread_identity, "MAX_THREADS", 1)
        made = _counting_creates(codex)
        server, before = _start(codex, 5701, thread)
        assert _call(server, other, "whoami")["identity"] not in (None, before["identity"]), "another thread takes the slot"
        assert thread_identity._IDENTITIES.wait_releases(30), "the release worker settled"  # noqa: SLF001
        assert world.identity(before["identity"])["state"] == "unheld", "the eviction released it"
        sent = codex.send(before["identity"], "while-let-go")
        after = _call(server, thread, "whoami")
        assert after["identity"] == before["identity"] and after["generation"] == before["generation"] + 1, after
        assert made == [before["identity"], _call(server, other, "whoami")["identity"]], "none was made for the return"
        _replies_come_from(codex, server, thread, before["identity"], None)
        shown = _peek(server, thread)
        assert shown.count(mp.REFERENCE_PREFIX) == 1 and sent in shown, shown


def _remove_in_engine(world: World, identity: str) -> None:
    """What the engine's retention does to a released identity: its row is deleted, and its binding and session-index rows
    go with it. No route does it (purge refuses an unheld identity, retention takes 30 days), so the row is deleted."""
    proc = _tenant_pool.psql(world.state, "DELETE FROM nexus.identity_records WHERE tenant_id = :'tenant' AND id = :'id' "
                             "RETURNING id;", tenant=world.tenant, id=identity)
    assert proc.returncode == 0 and identity in proc.stdout, f"could not remove {identity}: {proc.stderr} {proc.stdout}"
    with pytest.raises(IdentityApiError) as gone:
        world.client.show(identity)
    assert (gone.value.status, gone.value.code) == (404, "unknown_identity")


def row_a_thread_whose_released_identity_was_removed_comes_back_with_a_new_one_that_sends_and_receives(world: World) -> None:
    """nexus-fban1: a thread let go for the cap releases its identity, and the engine removes a released identity 30 days
    later. The thread that returns to the same server finds no index entry for its session, takes that as nothing to take
    up and binds a new identity: it sends as it, the old id is refused, the subscription follows, and mail sent to the new
    address is shown and claimed."""
    thread, other = _thread(18), _thread(19)
    with _addressed(world) as (codex, _reads), pytest.MonkeyPatch.context() as monkeypatch, _follower(thread) as subs:
        monkeypatch.setattr(thread_identity, "MAX_THREADS", 1)
        made = _counting_creates(codex)
        server, before = _start(codex, 5901, thread)
        old = before["identity"]
        seen = codex.send(old, "read-before-the-eviction")
        assert seen in _peek(server, thread)
        _replies_come_from(codex, server, thread, old, None)
        kept = _call(server, other, "whoami")["identity"]
        assert thread_identity._IDENTITIES.wait_releases(30), "the release worker settled"  # noqa: SLF001
        assert world.identity(old)["state"] == "unheld", "the eviction released it"

        _remove_in_engine(world, old)
        sid = thread_identity.thread_session_id(thread)
        with pytest.raises(IdentityApiError) as unindexed:
            world.client.session(sid)
        assert unindexed.value.status == 404

        new = _call(server, thread, "whoami")["identity"]
        assert new and new not in (old, kept), "the returning thread holds a new identity"
        assert made == [old, kept, new] and world.events(new) == ["start"]
        assert world.client.session(sid)["identity"] == new
        assert subs.identity == new, f"the subscription set followed to the new mailbox: {subs.identity} {old} {new}"
        _replies_come_from(codex, server, thread, new, old)
        assert _peek(server, thread) == "", "nothing waits at the new address yet"
        fresh = codex.send(new, "after-the-removal")
        shown = _peek(server, thread)
        assert shown.count(mp.REFERENCE_PREFIX) == 1 and fresh in shown, shown
        assert _call(server, thread, "claim", address=new)["id"] == fresh, "and it can consume it, as the mailbox's owner"


def _taken_up_at_once(world: World, thread: str, other: str, pids: tuple[int, int], *, tenant_client: bool) -> None:
    """The body of the two release rows. *tenant_client* makes the processes' engine client the one a local install builds
    (``IdentityClient.from_config`` over the static service token: the tenant credential, which sends no identity token);
    otherwise it is the managed data credential of a cloud install."""
    with _addressed(world) as (codex, _reads), pytest.MonkeyPatch.context() as monkeypatch:
        monkeypatch.setattr(thread_identity, "MAX_THREADS", 1)
        if tenant_client:
            codex.client = _Flaky(IdentityClient.from_config())
            assert codex.client._client.scope == SCOPE_TENANT, "the client of a local install holds the tenant credential"  # noqa: SLF001
        made = _counting_creates(codex)
        first, held = _start(codex, pids[0], thread)
        i1 = held["identity"]
        a = _Live(first)
        sent = codex.send(i1, "queued-before-the-eviction")
        kept = a.call(other, "whoami")["identity"]
        assert kept not in (None, i1), "A serves another thread: the cap lets T go"
        a.settled()
        assert world.identity(i1)["state"] == "unheld" and world.identity(i1).get("holder") is None, "T's identity is released"
        second, got = _start(codex, pids[1], thread)
        b = _Live(second)
        assert got["identity"] == i1 and got["generation"] == held["generation"] + 1 and got["token"] != held["token"], got
        shown = b.peek(thread)
        assert mp.NOTICE_HELD.format(who=f"pid {pids[0]}") not in shown, "B is not told to wait"
        assert shown.count(mp.REFERENCE_PREFIX) == 1 and sent in shown, f"the mail queued before the eviction is B's: {shown}"
        assert b.call(thread, "addr") == {"sender": i1, "reply_from": i1}, "the same address"
        assert made == [i1, kept], "no second identity for T"
        assert world.events(i1) == ["start", "release", "resume"]
        assert world.client.session(thread_identity.thread_session_id(thread))["identity"] == i1
        assert a.call(other, "whoami")["identity"] == kept, "A, still running, serves its other thread as before"


def row_a_thread_let_go_for_the_cap_in_a_live_process_is_taken_up_at_once_by_another_process_with_its_address_and_mail(
        world: World) -> None:
    """nexus-c6t9v.2.16, the engine release route (Sam 2026-12-18, board ask rdr268-held-thread), with the managed data
    credential of a cloud install: A lets the thread go at the cap and stays alive; the eviction sends ``release`` with A's own
    token, so B, a second process serving the thread, binds the SAME identity at once: no wait, no held notice, no second
    identity, and the mail queued before the eviction is shown to B. A keeps serving its other thread."""
    _taken_up_at_once(world, _thread(10), _thread(11), (5801, 5802), tenant_client=False)


def row_a_thread_let_go_for_the_cap_is_taken_up_at_once_with_the_tenant_credential_of_a_local_install(world: World) -> None:
    """The same, as local mode runs it: the processes' client is ``IdentityClient.from_config`` over the static service token
    (the tenant credential), which sends the release with the holder's process and no identity token."""
    _taken_up_at_once(world, _thread(14), _thread(15), (5821, 5822), tenant_client=True)


def row_a_thread_let_go_for_the_cap_on_an_engine_that_refuses_the_release_keeps_another_process_waiting_until_that_process_exits(
        world: World) -> None:
    """nexus-c6t9v.2.16, the fallback (the variant the release route replaced; an engine before the route answers a data
    credential's ``release`` with a 403): A lets the thread go at the cap and stays alive, the release is refused, so the
    thread's identity stays open and held by A's live pid, though A no longer serves it. B serves the thread and waits with the
    notice that names A's pid; no second identity is made. When A exits, B takes up the same identity."""
    thread, other = _thread(12), _thread(13)
    with _addressed(world) as (codex, _reads), pytest.MonkeyPatch.context() as monkeypatch:
        monkeypatch.setattr(thread_identity, "MAX_THREADS", 1)
        codex.client.release_error = IdentityApiError(403, "forbidden", "a 'data' credential may not send the 'release' event")
        made = _counting_creates(codex)
        first, held = _start(codex, 5811, thread)
        a = _Live(first)
        assert a.call(other, "whoami")["identity"] not in (None, held["identity"]), "A serves another thread: the cap lets T go"
        a.settled()
        assert world.identity(held["identity"])["state"] == "live", "the release was refused: T's identity is left open, held by A's pid"
        second, none = _start(codex, 5812, thread)
        b = _Live(second)
        assert none == {"identity": None}
        assert b.peek(thread) == mp.NOTICE_HELD.format(who="pid 5811"), "B is told who holds it, though A no longer serves T"
        assert len(made) == 2 and made[0] == held["identity"], "no second identity for T"
        a.activate()
        codex.exit(5811)
        world.now += identity_lease.ENSURE_RETRY_S + 1
        b.peek(thread)
        assert b.call(thread, "whoami")["identity"] == held["identity"], "A is gone: B takes up the same identity"
        assert len(made) == 2


def row_a_thread_let_go_for_the_cap_while_the_engine_is_down_is_released_when_it_answers_and_taken_up_at_once_by_another_process(
        world: World) -> None:
    """nexus-c6t9v.2.16, fix round 1: the engine cannot be reached when the cap lets the thread go. The release is tried again
    from its worker, the evicted lease renewing in between, until the engine answers; B, a second process serving the
    thread, then takes the SAME identity up at once, with no verdict and no second identity."""
    thread, other = _thread(16), _thread(17)
    with _addressed(world) as (codex, _reads), pytest.MonkeyPatch.context() as monkeypatch:
        monkeypatch.setattr(thread_identity, "MAX_THREADS", 1)
        monkeypatch.setattr(thread_identity, "RELEASE_RETRY_S", (0.01,))
        codex.client.release_outages = 3
        made = _counting_creates(codex)
        first, held = _start(codex, 5831, thread)
        i1 = held["identity"]
        a = _Live(first)
        sent = codex.send(i1, "queued-before-the-outage")
        kept = a.call(other, "whoami")["identity"]
        assert kept not in (None, i1), "A serves another thread: the cap lets T go"
        a.settled()
        assert codex.client.release_outages == 0, "the release was refused three times and sent again"
        assert world.identity(i1)["state"] == "unheld" and world.identity(i1).get("holder") is None, "released on the retry"
        second, got = _start(codex, 5832, thread)
        b = _Live(second)
        assert got["identity"] == i1 and got["generation"] == held["generation"] + 1, got
        shown = b.peek(thread)
        assert mp.NOTICE_HELD.format(who="pid 5831") not in shown, "B is not told to wait"
        assert shown.count(mp.REFERENCE_PREFIX) == 1 and sent in shown, shown
        assert made == [i1, kept], "no second identity for T"
        assert world.events(i1) == ["start", "release", "resume"]


def row_named_seat_eviction_with_tenant_credential_keeps_the_mailbox(world: World) -> None:
    thread, other = _thread(40), _thread(41)
    with _addressed(world) as (codex, _reads), pytest.MonkeyPatch.context() as monkeypatch:
        monkeypatch.setattr(thread_identity, "MAX_THREADS", 1)
        codex.client = _Flaky(IdentityClient.from_config())
        assert codex.client._client.scope == SCOPE_TENANT  # noqa: SLF001
        server, before = _start(codex, 5791, thread)
        target = before["identity"]
        name = world.q("named")
        world.client.promote(target, name)
        assert _call(server, other, "whoami")["identity"] not in (None, target)
        assert thread_identity._IDENTITIES.wait_releases(30)  # noqa: SLF001
        assert world.identity(target)["state"] == "live"
        assert "release" not in world.events(target)
        sent = codex.send(target, "waiting while evicted")
        assert _call(server, thread, "whoami")["identity"] == target == world.client.alias(name)["identity"]
        assert sent in _peek(server, thread)


ROWS = (
    row_named_seat_eviction_with_tenant_credential_keeps_the_mailbox,
    row_a_restart_that_rebinds_the_same_address_replies_from_it_with_the_fresh_token,
    row_a_lapse_that_rebinds_the_same_address_in_process_keeps_replies_and_the_subscription_on_it,
    row_a_thread_whose_identity_the_engine_ended_binds_a_new_address_and_replies_from_it,
    row_a_second_process_on_a_held_thread_binds_nothing_and_takes_the_identity_up_when_the_holder_is_gone,
    row_a_holder_that_stopped_renewing_but_whose_process_runs_is_not_taken_over,
    row_a_thread_let_go_for_the_cap_that_returns_takes_up_its_own_identity_with_its_mail,
    row_a_thread_whose_released_identity_was_removed_comes_back_with_a_new_one_that_sends_and_receives,
    row_a_thread_let_go_for_the_cap_in_a_live_process_is_taken_up_at_once_by_another_process_with_its_address_and_mail,
    row_a_thread_let_go_for_the_cap_is_taken_up_at_once_with_the_tenant_credential_of_a_local_install,
    row_a_thread_let_go_for_the_cap_on_an_engine_that_refuses_the_release_keeps_another_process_waiting_until_that_process_exits,
    row_a_thread_let_go_for_the_cap_while_the_engine_is_down_is_released_when_it_answers_and_taken_up_at_once_by_another_process,
)
