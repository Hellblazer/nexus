# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: client
# guards: nexus-c6t9v.2.20; nexus-c6t9v.2.21; src/nexus/mcp/thread_identity.py; src/nexus/mcp/identity_lease.py
"""A Codex thread's mail across a restart and across a lease lapse, against a real engine (RDR-268 Open Questions 1 and 3).

Each row runs a real ``MCPServer`` with the Codex thread middleware (``thread_identity.install``), the data credential the
managed install holds (``world.data_client``), a fixed process table and the row's clock, and reads mail through the
``mailbox_peek`` tool, which takes the call thread's own identity token to the engine's owner-only route. The in-memory
twins are ``test_codex_thread_identity.py``; these rows add what a fake engine cannot say: that the engine accepts the
resume and the in-process restart with the data credential, and that mail left at the address is read with the new token.

The rows hold no test and mint no tenant: they are run by tests/identity/test_identity_engine_journeys.py, on the one
tenant of the identity journeys (``NX_ROWS=codex_rebind_engine`` runs these alone). The heartbeat thread is parked
(``POLL_S``), so a lapse is recovered where the decision puts it, at the next call, or by the tick a row runs by hand.
"""
from __future__ import annotations

import json
import os
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager

import pytest
from mcp.server.mcpserver import MCPServer
from structlog.testing import capture_logs

from nexus.db.t2.http_tuple_store import HttpTupleStore
from nexus import mcp_infra
from nexus.identity import token_header
from nexus.identity.bind_client import IdentityApiError, IdentityUnavailableError
from nexus.mcp import identity_lease, subscriptions, thread_identity
from nexus.mcp import mail_peek as mp
from nexus.mcp.identity_lease import TOKEN_LAPSED_NOTICE, IdentityLease, ProcessSession
from tests._mcp_inproc import call_tool
from tests.identity.codex_machine import FakeScratch
from tests.identity.conftest import T0, VERSION, World

THREAD = "019e1111-aaaa-7000-8000-00000000c001"
CANARY = "RDR268_REBIND_BODY_CANARY_do_not_surface"


class _Flaky:
    """The row's data client, with a switch that makes the engine unreachable for a lapsed identity's start: it counts the
    attempts, so a row can say how many a run of prompts made. ``release_error`` makes a ``release`` answer with that error,
    as an engine before the route does (RDR-268 Step 8): the lease then keeps the identity open. ``release_outages`` makes the
    next that many ``release`` attempts fail as an unreachable engine does: the release is tried again until it lands."""

    def __init__(self, client) -> None:
        self._client = client
        self.down = False
        self.starts = 0
        self.release_error: Exception | None = None
        self.release_outages = 0     # release attempts the engine cannot be reached for before it answers again

    def bind_ephemeral_thread(self, identity, event, *args, **kwargs):
        if event == "release" and self.release_error is not None:
            raise self.release_error
        if event == "release" and self.release_outages > 0:
            self.release_outages -= 1
            raise IdentityUnavailableError("the engine cannot be reached")
        if event == "start":
            self.starts += 1
            if self.down:
                raise IdentityUnavailableError("the engine cannot be reached")
        return self._client.bind_ephemeral_thread(identity, event, *args, **kwargs)

    def __getattr__(self, name):
        return getattr(self._client, name)


class _Codex:
    """The Codex MCP processes of one row, on its host: ``process(pid)`` starts one, ``exit(pid)`` ends it."""

    def __init__(self, world: World) -> None:
        self.world = world
        self.store = HttpTupleStore(base_url=world.base_url, tenant="default", _token=os.environ["NX_SERVICE_TOKEN"])
        self.sender = world.seat("sender")
        self.leases: list[IdentityLease] = []
        self.client = _Flaky(world.data_client)
        #: One thread a row: an identity left open by another row (held on that row's host) is not this row's to wait for
        self.thread = f"{THREAD}-{world.tag}" if world.tag else THREAD

    def process(self, pid: int) -> MCPServer:
        world = self.world
        world.procs.start(pid, T0, started_at=pid * 1000, registry=False)

        def build(thread_id: str) -> IdentityLease:
            facts = ProcessSession(session_id=thread_identity.thread_session_id(thread_id), name=f"codex-{thread_id[:8]}",
                                   host=world.host, pid=pid, proc_start=T0, resumable=True,
                                   started_at=identity_lease.started_at_for(thread_identity.thread_session_id(thread_id)))
            lease = IdentityLease(client_factory=lambda: self.client, config_dir=world.config_dir,
                                  process_session=facts, procs=world.procs, clock=lambda: world.now, client_version=VERSION,
                                  sleep=lambda s: None, notify_scope=facts.session_id)  # as ``_build_lease`` scopes it
            self.leases.append(lease)
            return lease

        deps = mp.Deps(scope=lambda: f"thread:{thread_identity.current_thread()}", token=token_header.verified_current,
                       capability=lambda timeout: True,
                       read=self._read,
                       identity_of=lambda: (lambda session: ""), held_by=thread_identity.held_by,
                       no_identity=thread_identity.no_identity)
        server = MCPServer("probe")

        @server.tool()
        def whoami() -> str:
            record = token_header.current()
            return json.dumps({"identity": record.identity, "generation": record.generation, "token": record.token}
                              if record else {"identity": None})

        @server.tool()
        def mailbox_peek() -> str:
            return mp.peek(deps)

        @server.tool()
        def claim(address: str) -> str:
            """Consume the oldest message at *address*, under the call thread's token (a mailbox claim is fenced)."""
            row, claim_id = self.store.in_(f"mailbox/{address}", {"to": address}, claimant=address, lease_s=30)
            self.store.ack(claim_id, address)
            return json.dumps({"id": row.id, "body": row.body})

        thread_identity.install(server, host="codex", build=build, build_scratch=FakeScratch,
                                drain=lambda session_id, store: store.close())
        return server

    def _read(self, payload: dict, timeout: float):
        """The owner-only read, one round trip below the store's self-heal: this row's store is pinned to the test engine, so
        its own 401 handling would raise a RuntimeError, where production's data-token store hands the caller the
        ``HTTPStatusError`` of a 401 that a re-mint did not cure."""
        return self.store._request_once("POST", "/v1/tuples/mailbox_peek", json=payload, timeout=timeout)

    def exit(self, pid: int) -> None:
        """The process ends: its lease lets go and leaves the identity open; its memory (the peek cursors) goes with it."""
        thread_identity.shutdown()
        token_header.reset_for_tests()
        mp.reset_for_tests()
        self.world.procs.stop(pid)

    def send(self, address: str, nonce: str) -> str:
        """Send a message to *address*; the tuple id the engine gave it."""
        return self.store.out(f"mailbox/{address}", {"to": address}, {"from": self.sender, "kind": "t"}, f"{CANARY} {nonce}",
                       nonce=f"{self.world.tag}-{nonce}")

    def who(self, server: MCPServer) -> dict:
        result = call_tool(server, "whoami", meta={"threadId": self.thread, "sessionId": self.thread})
        assert not result.is_error, result.content
        return json.loads(result.content[0].text)

    def claim(self, server: MCPServer, address: str) -> dict:
        result = call_tool(server, "claim", {"address": address}, meta={"threadId": self.thread, "sessionId": self.thread})
        assert not result.is_error, result.content
        return json.loads(result.content[0].text)

    def peek(self, server: MCPServer) -> str:
        """What the next prompt's hook is told: the references the owner-only read returned, or the fixed notice."""
        result = call_tool(server, "mailbox_peek", meta={"threadId": self.thread, "sessionId": self.thread})
        assert not result.is_error, result.content
        text = result.content[0].text if result.content else ""
        return json.loads(text)["hookSpecificOutput"]["additionalContext"] if text else ""


@contextmanager
def _codex(world: World, deadline: float | None = 10.0) -> Iterator[_Codex]:
    """*deadline* is the prompt's read deadline for the row: 10 s, so a slow box does not turn a rebind inside the budget into
    the notice, or None for the product's own (``mail_peek.READ_DEADLINE_S``), which only the row that measures it uses."""
    world.now = time.time()
    with pytest.MonkeyPatch.context() as monkeypatch:
        monkeypatch.setattr(thread_identity, "POLL_S", 3600.0)       # no heartbeat thread: the row drives the lease
        if deadline is not None:
            monkeypatch.setattr(mp, "READ_DEADLINE_S", deadline)
        # install and shutdown set these to None or False, not to what they were: the context puts the earlier values back
        for owner, name in ((thread_identity, "_IDENTITIES"), (token_header, "_LEASE_OWNER"), (token_header, "_PROCESS_RECORD"),
                            (token_header, "_ON_REFUSED"), (subscriptions, "_CALL_IDENTITY"), (mcp_infra, "_t1_call_provider")):
            monkeypatch.setattr(owner, name, getattr(owner, name))
        mp.reset_for_tests()
        token_header.reset_for_tests()
        try:
            yield _Codex(world)
        finally:
            thread_identity.shutdown()
            mp.reset_for_tests()
            token_header.reset_for_tests()


def _expire_in_engine(world: World, identity: str) -> None:
    """Expire the identity's token row in the engine's table; the lease holds its own, unexpired expiry time (what a sleep
    does to the engine's clock and not to a lease whose clock stood still)."""
    from tests import _tenant_pool  # noqa: PLC0415

    proc = _tenant_pool.psql(
        world.state,
        "UPDATE nexus.identity_tokens SET created_at = now() - interval '2 hours', expires_at = now() - interval '1 second' "
        "WHERE tenant_id = :'tenant' AND identity_id = :'id' RETURNING identity_id;", tenant=world.tenant, id=identity)
    assert proc.returncode == 0 and identity in proc.stdout, f"no token row to expire for {identity}: {proc.stderr} {proc.stdout}"


def row_mail_left_at_a_threads_address_before_a_restart_is_reached_after_the_rebind(world: World) -> None:
    """nexus-c6t9v.2.20 (1): the managed data credential resumes the thread's identity, and the new token reads the mail
    that was waiting at the old process's address."""
    with _codex(world) as codex:
        first = codex.process(4101)
        before = codex.who(first)
        assert before["identity"] and before["token"]
        sent = codex.send(before["identity"], "before-restart")
        codex.exit(4101)
        assert world.identity(before["identity"])["state"] == "live", "the exit leaves the thread's identity open"

        second = codex.process(4102)
        after = codex.who(second)
        assert after["identity"] == before["identity"], "the restarted process binds the same address"
        assert after["generation"] == before["generation"] + 1 and after["token"] != before["token"]
        shown = codex.peek(second)
        assert shown.count(mp.REFERENCE_PREFIX) == 1 and CANARY not in shown, shown
        assert sent in shown, f"the message the engine accepted ({sent}) is the one shown: {shown}"
        assert "resume" in world.events(before["identity"]) and world.events(before["identity"]).count("start") == 1, (
            "taken up again, not bound anew")
        assert world.client.session(thread_identity.thread_session_id(codex.thread))["identity"] == before["identity"]


def row_mail_sent_between_the_old_process_and_the_new_one_is_delivered_after_the_rebind(world: World) -> None:
    """nexus-c6t9v.2.20 (2): a send during the gap, with no process bound, lands at the address and is read after the rebind."""
    with _codex(world) as codex:
        first = codex.process(4201)
        identity = codex.who(first)["identity"]
        codex.exit(4201)

        sent = codex.send(identity, "in-the-gap")                          # the old process is gone and the new one is not started
        assert world.identity(identity)["state"] == "live", "the gap is seconds: far short of the engine's 300 s lapse"
        gap = codex.store.rd(f"mailbox/{identity}", {"to": identity}, n=5)
        assert [m.body for m in gap] == [f"{CANARY} in-the-gap"], "the engine holds the message while nothing is bound"

        second = codex.process(4202)
        assert codex.who(second)["identity"] == identity
        shown = codex.peek(second)
        assert shown.count(mp.REFERENCE_PREFIX) == 1 and CANARY not in shown, shown
        assert sent in shown, f"the message the engine accepted ({sent}) is the one shown: {shown}"


def row_a_lease_clock_past_the_token_expiry_rebinds_at_the_next_prompt_and_delivers_the_mail_sent_during_the_lapse(
        world: World) -> None:
    """nexus-c6t9v.2.21 (1): a sleep past the token's life (the lease's clock stepped, 268-research-22 C4s) leaves the thread
    without a usable token; the next prompt rebinds in this process, at the same address, and reads what arrived meanwhile."""
    with _codex(world) as codex:
        server = codex.process(4301)
        before = codex.who(server)
        lease = codex.leases[0]
        world.now += 4000                                           # past the hour the engine gave the token
        sent = codex.send(before["identity"], "during-the-lapse")
        assert not lease._live_token(), "the lease's token is past its life"  # noqa: SLF001
        shown = codex.peek(server)                                  # the next prompt: it rebinds first, then reads
        assert shown.count(mp.REFERENCE_PREFIX) == 1, shown
        assert sent in shown, f"the message the engine accepted ({sent}) is the one shown: {shown}"
        after = codex.who(server)
        assert after["identity"] == before["identity"] and after["token"] != before["token"]
        assert after["generation"] == before["generation"], "the same process starts its own identity again"
        assert lease.bound and codex.leases == [lease], "no second lease and no second identity"


def row_a_scheduled_refresh_the_engine_answers_403_under_the_data_credential_is_recovered_in_the_tick_that_finds_it(
        world: World) -> None:
    """nexus-c6t9v.2.21 (2), the heartbeat's half: the engine expires the token and the lease does not know. Its scheduled
    refresh answers 403 ``identity_token_required`` (268-research-22 C4d: the lease then stopped for good); the same tick
    starts the identity again with no token, at the same address, and the next prompt reads the mail sent meanwhile. The
    tick is run by hand after the clock step; the prompt-driven half is the row below."""
    with _codex(world) as codex:
        server = codex.process(4401)
        before = codex.who(server)
        lease = codex.leases[0]
        _expire_in_engine(world, before["identity"])
        sent = codex.send(before["identity"], "during-the-lapse")
        world.now += 700                                            # under 3000 s of the hour left: a refresh is due
        with capture_logs() as logs:
            report = lease.tick()
        said = [e for e in logs if e.get("consequence") == TOKEN_LAPSED_NOTICE]
        assert len(said) == 1, f"the refresh must have met the engine's 403: {logs}"
        assert report.pending_bound and lease.bound, f"the lapse is recovered in the tick that found it: {report} {logs}"
        shown = codex.peek(server)
        assert shown.count(mp.REFERENCE_PREFIX) == 1, shown
        assert sent in shown, f"the message the engine accepted ({sent}) is the one shown: {shown}"
        after = codex.who(server)
        assert after["identity"] == before["identity"] and after["token"] != before["token"]
        assert codex.leases == [lease] and world.identity(before["identity"])["state"] == "live"


def row_an_engine_only_token_expiry_is_rebound_and_read_again_by_the_prompt_that_meets_it_and_delivers(
        world: World) -> None:
    """nexus-c6t9v.2.21 (2) and nexus-c6t9v.3.10: the engine expires the token and the lease does not know. The prompt that
    meets the refusal marks the lease, starts the identity again at the same address and reads once more with the new token,
    so the very prompt that was refused delivers the mail that waited, with no notice. The read deadline here is 10 s: the
    next row measures the product's own."""
    with _codex(world) as codex:
        server = codex.process(4601)
        before = codex.who(server)
        lease = codex.leases[0]
        _expire_in_engine(world, before["identity"])
        sent = codex.send(before["identity"], "during-the-lapse")
        shown = codex.peek(server)                                  # no tick, no clock step: the refusal alone
        assert mp.NOTICE_UNCHECKED not in shown, "the refused prompt was answered, not told mail could not be checked"
        assert shown.count(mp.REFERENCE_PREFIX) == 1 and CANARY not in shown, shown
        assert sent in shown, f"the message the engine accepted ({sent}) is the one shown: {shown}"
        after = codex.who(server)
        assert after["identity"] == before["identity"] and after["token"] != before["token"]
        assert after["generation"] == before["generation"] and codex.leases == [lease] and lease.bound
        assert world.events(before["identity"]).count("start") == 2, "the one bind and the one start again, no more"
        assert codex.peek(server) == "", "shown once: the cursor moved past it"
        taken = codex.claim(server, before["identity"])
        assert taken["id"] == sent and CANARY in taken["body"], "the new token consumes the message, not only lists it"


def row_the_refused_prompt_at_the_products_own_read_deadline_delivers_or_shows_the_notice_and_the_next_one_delivers(
        world: World) -> None:
    """nexus-c6t9v.3.10: the same refusal as the row above at ``mail_peek.READ_DEADLINE_S`` as shipped (1.5 s), so the fit is
    measured and not assumed. Either outcome passes, and the elapsed time of the refused prompt is written to the journey output
    (``REBIND_ROW_ELAPSED``). A prompt that misses shows the fixed notice, its worker finishes the rebind, and the prompt after
    it delivers."""
    with _codex(world, deadline=None) as codex:
        assert mp.READ_DEADLINE_S == 1.5, "the product's own deadline, not a row's"
        server = codex.process(4701)
        before = codex.who(server)
        lease = codex.leases[0]
        _expire_in_engine(world, before["identity"])
        sent = codex.send(before["identity"], "during-the-lapse")
        started = time.monotonic()
        first = codex.peek(server)
        elapsed = time.monotonic() - started
        delivered = first.count(mp.REFERENCE_PREFIX) == 1 and sent in first
        assert delivered or first == mp.NOTICE_UNCHECKED, f"a refused prompt shows the mail or the one notice, nothing else: {first}"
        sys.stdout.write(f"REBIND_ROW_ELAPSED seconds={elapsed:.3f} deadline={mp.READ_DEADLINE_S} "
                         f"outcome={'delivered' if delivered else 'notice'}\n")
        if not delivered:
            codex.who(server)                      # waits on the lease's lock until the worker's rebind has finished
            second = codex.peek(server)
            assert second.count(mp.REFERENCE_PREFIX) == 1 and sent in second, f"the next prompt delivers: {second}"
        after = codex.who(server)
        assert after["identity"] == before["identity"] and after["token"] != before["token"] and codex.leases == [lease]
        assert world.events(before["identity"]).count("start") == 2, "the refusal was real: one bind, one start again"


def row_a_rebind_that_fails_leaves_the_notice_and_is_tried_again_at_a_later_prompt_without_a_tight_loop(world: World) -> None:
    """nexus-c6t9v.2.21 (3): while the start cannot be made, each prompt says mail could not be checked and the lease asks the
    engine once per back-off, not once per prompt; the first prompt after the engine is back rebinds and reads the mail."""
    with _codex(world) as codex:
        server = codex.process(4501)
        before = codex.who(server)
        sent = codex.send(before["identity"], "during-the-lapse")
        world.now += 4000
        codex.client.down = True
        starts = codex.client.starts
        for _ in range(4):
            assert codex.peek(server) == mp.NOTICE_UNCHECKED, "the fixed line, while the identity cannot be started"
        assert codex.client.starts == starts + 1, "four prompts in one moment made one attempt"
        world.now += identity_lease.ENSURE_RETRY_S + 1
        assert codex.peek(server) == mp.NOTICE_UNCHECKED
        assert codex.client.starts == starts + 2, "a later prompt tries again"
        codex.client.down = False
        world.now += identity_lease.ENSURE_RETRY_S + 1
        shown = codex.peek(server)
        assert shown.count(mp.REFERENCE_PREFIX) == 1, shown
        assert sent in shown, f"the message the engine accepted ({sent}) is the one shown: {shown}"
        assert codex.who(server)["identity"] == before["identity"] and codex.leases[0].bound


def row_a_prompt_makes_no_identity_and_takes_up_the_one_a_tool_call_made(world: World) -> None:
    """nexus-fban1: the prompt's mail look on a thread the engine has never seen leaves the session index empty; the first
    tool call binds; after a restart a look, before any tool call, takes the identity up and reads its mail."""
    with _codex(world) as codex:
        sid = thread_identity.thread_session_id(codex.thread)
        first = codex.process(4801)
        assert [codex.peek(first), codex.peek(first)] == ["", ""]
        with pytest.raises(IdentityApiError) as unknown:
            world.client.session(sid)
        assert unknown.value.status == 404, "the looks made nothing"

        identity = codex.who(first)["identity"]
        assert identity and world.client.session(sid)["identity"] == identity
        sent = codex.send(identity, "after-the-first-call")
        codex.exit(4801)

        second = codex.process(4802)
        shown = codex.peek(second)
        assert shown.count(mp.REFERENCE_PREFIX) == 1 and sent in shown, shown
        assert codex.who(second)["identity"] == identity
        assert world.events(identity).count("start") == 1, "taken up again, not bound anew"


ROWS = (
    row_a_prompt_makes_no_identity_and_takes_up_the_one_a_tool_call_made,
    row_mail_left_at_a_threads_address_before_a_restart_is_reached_after_the_rebind,
    row_mail_sent_between_the_old_process_and_the_new_one_is_delivered_after_the_rebind,
    row_a_lease_clock_past_the_token_expiry_rebinds_at_the_next_prompt_and_delivers_the_mail_sent_during_the_lapse,
    row_a_scheduled_refresh_the_engine_answers_403_under_the_data_credential_is_recovered_in_the_tick_that_finds_it,
    row_an_engine_only_token_expiry_is_rebound_and_read_again_by_the_prompt_that_meets_it_and_delivers,
    row_the_refused_prompt_at_the_products_own_read_deadline_delivers_or_shows_the_notice_and_the_next_one_delivers,
    row_a_rebind_that_fails_leaves_the_notice_and_is_tried_again_at_a_later_prompt_without_a_tight_loop,
)
