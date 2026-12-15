# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: client
# guards: nexus-hxa24; src/nexus/mcp/thread_identity.py
"""Under Codex a thread tree shares one T1 (nexus-hxa24, fix round 5).

Codex sends ``_meta.threadId`` (the calling thread) and ``_meta.sessionId`` (the root thread's id, shared by every
``spawn_agent`` descendant) on each ``tools/call``. T1 scratch is scoped by ``sessionId``, so a spawned child reads and
writes the notes of its parent, the contract an Agent-tool sub-agent has under Claude. Identity, mailbox and subscription
set stay per ``threadId``. A store that is let go is drained to T2 (flagged rows) before it is closed. Tenant-free, except
the one row that drains into a real T2.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import os
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from mcp import Client
from mcp.server.mcpserver import MCPServer

from nexus.mcp import identity_lease, subscriptions, thread_identity
from tests._mcp_inproc import call_tool
from tests._settle import settle
from tests.identity.codex_machine import THREAD_A, THREAD_B, THREAD_C, FakeScratch, Machine, release

sid = thread_identity.thread_session_id


@pytest.fixture
def machine(tmp_path: Path):
    machine = Machine(tmp_path)
    yield machine
    release(machine)


def _meta(thread: str, session: str | None) -> dict:
    return {"threadId": thread, "sessionId": session} if session else {"threadId": thread}


def _scope(server: MCPServer, thread: str, session: str | None = None) -> dict:
    result = call_tool(server, "scratch_scope", meta=_meta(thread, session))
    assert not result.is_error, result.content
    return json.loads(result.content[0].text)


def _who(server: MCPServer, thread: str, session: str | None = None) -> dict:
    result = call_tool(server, "whoami", meta=_meta(thread, session))
    assert not result.is_error, result.content
    return json.loads(result.content[0].text)


# ── item 1: the scope of a call ─────────────────────────────────────────────────────────────────────────────────────────


def test_a_spawned_child_shares_its_roots_scratch_and_keeps_its_own_identity(machine: Machine) -> None:
    server = machine.process()
    root = _scope(server, THREAD_A, THREAD_A)
    child = _scope(server, THREAD_C, THREAD_A)
    assert child["scratch"] == root["scratch"] == sid(THREAD_A) and child["store"] == root["store"], "one T1 for the tree"
    assert [s.session_id for s in machine.scratch_built] == [sid(THREAD_A)], "made once, for the root's session"
    assert child["tree"] == root["tree"] == sid(THREAD_A)
    assert child["session"] == sid(THREAD_C) != root["session"] == sid(THREAD_A), "the subscription set is the thread's"
    root_who, child_who = _who(server, THREAD_A, THREAD_A), _who(server, THREAD_C, THREAD_A)
    assert root_who["identity"] and child_who["identity"] not in (None, root_who["identity"]), "the child's own identity"


def test_two_unrelated_roots_do_not_share_scratch(machine: Machine) -> None:
    server = machine.process()
    a, b = _scope(server, THREAD_A, THREAD_A), _scope(server, THREAD_B, THREAD_B)
    assert a["scratch"] == sid(THREAD_A) and b["scratch"] == sid(THREAD_B) and a["store"] != b["store"]
    child_of_b = _scope(server, THREAD_C, THREAD_B)
    assert child_of_b["store"] == b["store"] != a["store"]


def test_a_child_that_calls_before_its_root_makes_the_trees_store_once(machine: Machine) -> None:
    server = machine.process()
    child = _scope(server, THREAD_C, THREAD_A)
    root = _scope(server, THREAD_A, THREAD_A)
    assert child["store"] == root["store"] and [s.session_id for s in machine.scratch_built] == [sid(THREAD_A)]


def test_a_hook_initiated_call_carries_only_a_thread_id_and_is_scoped_by_it(machine: Machine) -> None:
    server = machine.process()
    assert _scope(server, THREAD_A)["store"] == _scope(server, THREAD_A, THREAD_A)["store"]
    assert _scope(server, THREAD_B)["scratch"] == sid(THREAD_B)


def test_a_session_id_that_is_not_an_id_falls_back_to_the_thread(machine: Machine) -> None:
    server = machine.process()
    assert _scope(server, THREAD_A, "x")["scratch"] == sid(THREAD_A)
    assert _scope(server, THREAD_B, "a b/../c d e f g")["scratch"] == sid(THREAD_B)


def test_the_tree_of_a_request_is_its_session_id_else_its_thread_id() -> None:
    assert thread_identity.tree_of({"_meta": {"threadId": THREAD_C, "sessionId": THREAD_A}}) == THREAD_A
    assert thread_identity.tree_of({"_meta": {"threadId": THREAD_C}}) == THREAD_C
    assert thread_identity.tree_of({"_meta": {"threadId": THREAD_C, "sessionId": "x"}}) == THREAD_C
    assert thread_identity.tree_of({"_meta": {"sessionId": THREAD_A}}) is None, "no thread: no tree"
    assert thread_identity.tree_of({}) is None and thread_identity.tree_of(None) is None


def test_sessions_sharing_a_t1_each_keep_their_own_subscription_entry() -> None:
    """The subscription set persists into the tree's T1; one session's write must not remove another's."""

    class T1:
        def __init__(self) -> None:
            self.rows: dict[str, dict] = {}

        def list_entries(self) -> list[dict]:
            return list(self.rows.values())

        def delete(self, entry_id: str) -> None:
            del self.rows[entry_id]

        def put(self, *, content: str, tags: str) -> str:
            entry_id = uuid.uuid4().hex
            self.rows[entry_id] = {"id": entry_id, "content": content, "tags": tags}
            return entry_id

    t1 = T1()
    parent, child = subscriptions.SubscriptionSet(session_id=sid(THREAD_A)), subscriptions.SubscriptionSet(session_id=sid(THREAD_C))
    parent.subscribe("board/parent-topic", templates=[])
    child.subscribe("board/child-topic", templates=[])
    subscriptions.persist(t1, parent)
    subscriptions.persist(t1, child)
    subscriptions.persist(t1, parent)
    assert len(t1.rows) == 2, "one entry per session"
    assert "board/parent-topic" in subscriptions.load(t1, sid(THREAD_A)).to_json()["board"]
    assert "board/child-topic" in subscriptions.load(t1, sid(THREAD_C)).to_json()["board"]


# ── item 2: a store that is let go is drained ───────────────────────────────────────────────────────────────────────────


def _registry() -> thread_identity.ThreadIdentities:
    identities = thread_identity._IDENTITIES  # noqa: SLF001 — the registry the install made
    assert identities is not None
    return identities


def test_a_tree_let_go_at_the_cap_is_drained_then_closed(machine: Machine, monkeypatch) -> None:
    monkeypatch.setattr(thread_identity, "MAX_TREES", 1)
    server = machine.process()
    _scope(server, THREAD_A, THREAD_A)
    machine.scratch_built[0].flagged.append("note worth keeping")
    _scope(server, THREAD_B, THREAD_B)
    _registry().wait_drains()
    first, second = machine.scratch_built
    assert machine.drained == [(sid(THREAD_A), ["note worth keeping"])]
    assert first.closed and not second.closed


def test_every_held_store_is_drained_when_the_server_shuts_down(machine: Machine) -> None:
    server = machine.process()
    _scope(server, THREAD_A, THREAD_A)
    _scope(server, THREAD_B, THREAD_B)
    for store, note in zip(machine.scratch_built, ("one", "two")):
        store.flagged.append(note)
    machine.exit()
    assert sorted(machine.drained) == sorted([(sid(THREAD_A), ["one"]), (sid(THREAD_B), ["two"])])
    assert all(store.closed for store in machine.scratch_built)


def test_a_threads_lease_let_go_does_not_close_the_store_its_tree_still_uses(machine: Machine, monkeypatch) -> None:
    """The leases are capped by thread, the stores by tree: a child whose lease was let go leaves the tree's T1 alone."""
    monkeypatch.setattr(thread_identity, "MAX_THREADS", 1)
    server = machine.process()
    _scope(server, THREAD_A, THREAD_A)
    _scope(server, THREAD_C, THREAD_A)  # the root's lease is let go
    _scope(server, THREAD_A, THREAD_A)
    assert not machine.scratch_built[0].closed and len(machine.scratch_built) == 1 and machine.drained == []


def test_a_call_in_flight_keeps_its_store_until_it_ends(machine: Machine, monkeypatch) -> None:
    monkeypatch.setattr(thread_identity, "MAX_TREES", 1)
    server = machine.process()
    started, release_call = asyncio.Event(), asyncio.Event()

    @server.tool()
    async def slow() -> str:
        from nexus import mcp_infra  # noqa: PLC0415

        store, _ = mcp_infra.get_t1()
        started.set()
        await asyncio.wait_for(release_call.wait(), 10)  # held until the other tree's call has come and gone over the cap
        return json.dumps({"closed_while_in_use": store.closed})

    async def go() -> dict:
        async with Client(server, mode="legacy") as client:
            held = asyncio.create_task(client.call_tool("slow", {}, meta=_meta(THREAD_A, THREAD_A)))
            await asyncio.wait_for(started.wait(), 10)
            other = await client.call_tool("scratch_scope", {}, meta=_meta(THREAD_B, THREAD_B))
            assert not other.is_error
            await asyncio.to_thread(_registry().wait_drains)  # any store the cap let go is closed by now
            release_call.set()
            return json.loads((await held).content[0].text)

    assert asyncio.run(go()) == {"closed_while_in_use": False}
    settle(lambda: "" if machine.drained else "not dropped yet", 3, what="the call's own end, which runs just after its reply")
    _registry().wait_drains()
    assert machine.scratch_built[0].closed and machine.drained == [(sid(THREAD_A), [])], "dropped once the call ended"


@pytest.mark.t2_tenant
def test_a_flagged_note_reaches_t2_when_the_store_is_dropped() -> None:
    """The real drain against the real engine: a T1 session minted for a thread tree, a note flagged for T2, the store
    dropped (the server's shutdown), and the T2 row is there."""
    from nexus import mcp_infra  # noqa: PLC0415

    tree = str(uuid.uuid4())
    identities = thread_identity.ThreadIdentities(lambda _thread: None, host="codex")
    title = f"hxa24-tree-{uuid.uuid4().hex[:8]}"
    store = identities.scratch(tree)
    assert store.session_id == sid(tree)
    store.put("a note flagged for T2", persist=True, flush_project="nexus_test_hxa24", flush_title=title)
    identities.shutdown()
    row = mcp_infra.t2_index_write(lambda db: db.memory.get(project="nexus_test_hxa24", title=title))
    assert row is not None and row["content"] == "a note flagged for T2"


# ── item 3: the behaviours the first round of tests could not turn red ──────────────────────────────────────────────────


class _Engine401Once:
    """A T1 endpoint that refuses the first session token it sees and accepts any other."""

    def __init__(self, refuse: str) -> None:
        self.refuse = refuse
        self.tokens: list[str] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802 — the stdlib's name
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                token = self.headers.get("X-Nexus-T1-Session", "")
                outer.tokens.append(token)
                status, body = (401, {"error": "session_not_minted"}) if token == outer.refuse else (200, {"entries": []})
                raw = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def log_message(self, *args) -> None:
                return

        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self._httpd.server_address[1]}"

    @contextlib.contextmanager
    def serving(self):
        thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        thread.start()
        try:
            yield self
        finally:
            self._httpd.shutdown()
            self._httpd.server_close()
            thread.join(5)


def test_a_thread_store_re_mints_when_the_engine_refuses_its_token_and_never_writes_the_process_env(monkeypatch) -> None:
    """The real ``_build_scratch`` over a real HTTP exchange: the first token is refused (it expired, or another process
    serving the thread minted over it), the store asks for a new one, sends it, and the call succeeds. The process's T1
    environment is not touched: the session is the thread's, not the process's."""
    import nexus.db.http_scratch_store as scratch_module  # noqa: PLC0415
    import nexus.db.t1 as t1_module  # noqa: PLC0415

    monkeypatch.delenv("NX_T1_SESSION", raising=False)
    monkeypatch.delenv("NX_T1_SESSION_ID", raising=False)
    mints: list[str] = []

    def mint(session_id: str, *, context: str = "") -> dict:
        mints.append(session_id)
        return {"session_token": "tok-old" if len(mints) == 1 else "tok-new"}

    engine = _Engine401Once(refuse="tok-old")
    session_id = str(uuid.uuid4())
    with engine.serving():
        monkeypatch.setattr(scratch_module, "_resolve_endpoint", lambda: (engine.url, "bearer"))
        monkeypatch.setattr(t1_module, "mint_t1_session_token", mint)
        store = thread_identity._build_scratch(session_id)  # noqa: SLF001
        try:
            assert store.list_entries() == []
        finally:
            store.close()
    assert mints == [session_id, session_id], "one mint at the start, one after the refusal"
    assert engine.tokens == ["tok-old", "tok-new"], "the new token is what the retry sent"
    assert "NX_T1_SESSION" not in os.environ and "NX_T1_SESSION_ID" not in os.environ


class _WaiterCount:
    """Counts the calls that block on another caller's mint (``Future.result``), so a test releases the mint only once
    they are all waiting, and not after a guess of how long that takes."""

    def __init__(self) -> None:
        self.waiting = 0
        self._lock = threading.Lock()

    def install(self, monkeypatch) -> None:
        import concurrent.futures as futures  # noqa: PLC0415

        outer = self

        class CountingFuture(futures.Future):
            def result(self, timeout=None):
                with outer._lock:
                    outer.waiting += 1
                return super().result(timeout)

        monkeypatch.setattr(futures, "Future", CountingFuture)


def test_calls_that_arrive_together_make_one_store_per_tree(monkeypatch) -> None:
    builds: list[str] = []
    gate = threading.Event()
    waiters = _WaiterCount()
    waiters.install(monkeypatch)

    def build(session_id: str) -> FakeScratch:
        builds.append(session_id)
        gate.wait(2)  # the first caller is slow, so the others find it making the store
        return FakeScratch(session_id)

    identities = thread_identity.ThreadIdentities(lambda _t: None, host="codex", build_scratch=build, drain=lambda s, st: st.close())
    got: list[FakeScratch] = []
    workers = [threading.Thread(target=lambda: got.append(identities.scratch(THREAD_A))) for _ in range(8)]
    for worker in workers:
        worker.start()
    settle(lambda: "" if waiters.waiting >= 7 else f"{waiters.waiting} of 7 waiting", 5, what="the callers that wait on the mint")
    gate.set()
    for worker in workers:
        worker.join(5)
    assert len(builds) == 1 and len(got) == 8 and len({id(s) for s in got}) == 1


def test_a_slow_mint_for_one_tree_does_not_stall_another_tree() -> None:
    release_a, a_is_minting = threading.Event(), threading.Event()

    def build(session_id: str) -> FakeScratch:
        if session_id == sid(THREAD_A):
            a_is_minting.set()
            release_a.wait(5)
        return FakeScratch(session_id)

    identities = thread_identity.ThreadIdentities(lambda _t: None, host="codex", build_scratch=build, drain=lambda s, st: st.close())
    slow = threading.Thread(target=lambda: identities.scratch(THREAD_A))
    slow.start()
    assert a_is_minting.wait(5)
    done: list[FakeScratch] = []
    other = threading.Thread(target=lambda: done.append(identities.scratch(THREAD_B)))
    other.start()
    other.join(2)
    stalled = other.is_alive()
    release_a.set()
    slow.join(5)
    assert not stalled and done and done[0].session_id == sid(THREAD_B)


def test_a_mint_that_failed_reaches_every_caller_waiting_on_it_and_is_tried_again(monkeypatch) -> None:
    attempts = [0]
    gate = threading.Event()
    waiters = _WaiterCount()
    waiters.install(monkeypatch)

    def build(session_id: str) -> FakeScratch:
        attempts[0] += 1
        if attempts[0] == 1:
            gate.wait(5)  # the first caller holds the mint until the other two are waiting on it
            raise RuntimeError("engine down")
        return FakeScratch(session_id)

    identities = thread_identity.ThreadIdentities(lambda _t: None, host="codex", build_scratch=build, drain=lambda s, st: st.close())
    errors: list[str] = []

    def call() -> None:
        try:
            identities.scratch(THREAD_A)
        except RuntimeError as exc:
            errors.append(str(exc))

    workers = [threading.Thread(target=call) for _ in range(3)]
    for worker in workers:
        worker.start()
    settle(lambda: "" if waiters.waiting >= 2 else f"{waiters.waiting} of 2 waiting", 5, what="the callers that wait on the mint")
    gate.set()
    for worker in workers:
        worker.join(5)
    assert errors == ["engine down"] * 3 and attempts[0] == 1, "one attempt, its failure to every waiter"
    assert identities.scratch(THREAD_A).session_id == sid(THREAD_A), "the next call tries again"


def test_the_tier_write_telemetry_of_a_thread_call_names_the_trees_session(machine: Machine, monkeypatch) -> None:
    from nexus.mcp import core  # noqa: PLC0415

    recorded: list[str] = []

    class Telemetry:
        def record_tier_write(self, **kw) -> None:
            recorded.append(kw["session_id"])

    class Db:
        telemetry = Telemetry()

    @contextlib.contextmanager
    def t2_ctx():
        yield Db()

    monkeypatch.setattr("nexus.mcp_infra.t2_ctx", t2_ctx)
    server = machine.process()

    @server.tool()
    def write() -> str:
        core._record_tier_write(tool="scratch", tier="T1")  # noqa: SLF001
        return "ok"

    assert not call_tool(server, "write", meta=_meta(THREAD_C, THREAD_A)).is_error
    assert recorded == [sid(THREAD_A)]


# ── item 4: a thread with no lease ──────────────────────────────────────────────────────────────────────────────────────


def test_a_thread_with_no_lease_keeps_its_scratch_store_while_other_threads_come_and_go(machine: Machine) -> None:
    machine.no_lease.add(THREAD_B)
    server = machine.process()
    first = _scope(server, THREAD_B, THREAD_B)
    for thread in (THREAD_A, THREAD_C, THREAD_A):
        _scope(server, thread, thread)
    assert _scope(server, THREAD_B, THREAD_B)["store"] == first["store"], "no churn: one store for that thread"
    assert not machine.scratch_built[0].closed and [s.session_id for s in machine.scratch_built].count(sid(THREAD_B)) == 1


# ── item 5: identity binding switched off ───────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("setting", [{"NX_IDENTITY_LEASE": "0"}, {"NX_IDENTITY_BIND": "0"}, {"NX_IDENTITY_TOKEN": "delegated"}])
def test_scratch_is_scoped_by_the_tree_when_identity_binding_is_off(setting: dict, monkeypatch) -> None:
    from nexus.identity import token_header  # noqa: PLC0415

    monkeypatch.setenv("NX_MCP_HOST", "codex")
    for key, value in setting.items():
        monkeypatch.setenv(key, value)
    built: list[FakeScratch] = []
    monkeypatch.setattr(thread_identity, "_build_scratch", lambda session_id: built.append(FakeScratch(session_id)) or built[-1])
    server = MCPServer("probe")

    @server.tool()
    def scratch_scope() -> str:
        from nexus import mcp_infra  # noqa: PLC0415

        store, _ = mcp_infra.get_t1()
        return json.dumps({"session": thread_identity.call_session_id(), "scratch": store.session_id})

    try:
        identities = thread_identity.install_if_codex(server)
        assert identities is not None, "the T1 provider is installed whatever the identity setting"
        assert not token_header._LEASE_OWNER, "and no identity is wired"  # noqa: SLF001
        child = json.loads(call_tool(server, "scratch_scope", meta=_meta(THREAD_C, THREAD_A)).content[0].text)
        assert child == {"session": sid(THREAD_C), "scratch": sid(THREAD_A)}
        assert [s.session_id for s in built] == [sid(THREAD_A)]
    finally:
        thread_identity.shutdown()
        token_header.reset_for_tests()


def test_no_thread_scope_is_installed_off_the_codex_host(monkeypatch) -> None:
    monkeypatch.delenv("NX_MCP_HOST", raising=False)
    server = MCPServer("probe")
    assert thread_identity.install_if_codex(server) is None
    from nexus import mcp_infra  # noqa: PLC0415

    assert mcp_infra._t1_call_provider is None  # noqa: SLF001


# ── fix round 6: the exit, the subscription sets of dropped threads, and a store made after shutdown ────────────────────


def _record_resets(monkeypatch) -> list[str | None]:
    resets: list[str | None] = []
    monkeypatch.setattr(subscriptions, "reset_cache", lambda session_id=None, only=None: resets.append(session_id))
    return resets


def _seed(monkeypatch, *threads: str) -> None:
    """Give each thread a cached subscription set, as a served call does; the cache is the test's own."""
    monkeypatch.setattr(subscriptions, "_CACHE", {})
    for thread in threads:
        subscriptions._CACHE[sid(thread)] = subscriptions.SubscriptionSet(session_id=sid(thread))  # noqa: SLF001


def test_the_drains_start_before_the_lease_shutdowns_so_a_slow_lease_does_not_eat_their_time(machine: Machine, monkeypatch) -> None:
    drain_started = threading.Event()
    real_drain = Machine.drain

    def drain(session_id: str, store: FakeScratch) -> None:
        drain_started.set()
        real_drain(machine, session_id, store)

    monkeypatch.setattr(machine, "drain", drain)
    server = machine.process()
    _scope(server, THREAD_A, THREAD_A)
    seen_at_lease_shutdown: list[bool] = []
    real_shutdown = identity_lease.IdentityLease.shutdown

    def spying_shutdown(self, *args, **kwargs):
        seen_at_lease_shutdown.append(drain_started.wait(1.0))
        return real_shutdown(self, *args, **kwargs)

    monkeypatch.setattr(identity_lease.IdentityLease, "shutdown", spying_shutdown)
    machine.exit()
    assert seen_at_lease_shutdown == [True], "the store's drain was under way before the lease was shut down"
    assert machine.drained == [(sid(THREAD_A), [])]


def test_a_drain_that_hangs_is_waited_for_less_than_the_identity_exit_budget(monkeypatch) -> None:
    assert thread_identity.SHUTDOWN_DRAIN_S < identity_lease.SHUTDOWN_BUDGET_S, "the drain fits inside the exit's budget"
    hang = threading.Event()
    identities = thread_identity.ThreadIdentities(None, host="codex", build_scratch=FakeScratch,
                                                  drain=lambda session_id, store: hang.wait(30))
    identities.scratch(THREAD_A)
    monkeypatch.setattr(thread_identity, "SHUTDOWN_DRAIN_S", 0.3)
    started = time.monotonic()
    try:
        identities.shutdown()
        assert time.monotonic() - started < 3.0, "shutdown returns once the drain bound is up"
    finally:
        hang.set()


def test_a_lease_let_go_at_the_cap_drops_the_threads_subscription_set(machine: Machine, monkeypatch) -> None:
    monkeypatch.setattr(thread_identity, "MAX_THREADS", 1)
    resets = _record_resets(monkeypatch)
    _seed(monkeypatch, THREAD_A, THREAD_B)
    server = machine.process()
    _scope(server, THREAD_A, THREAD_A)
    assert resets == []
    _scope(server, THREAD_B, THREAD_B)
    assert resets == [sid(THREAD_A)]


def test_every_threads_subscription_set_is_dropped_when_the_server_shuts_down(machine: Machine, monkeypatch) -> None:
    resets = _record_resets(monkeypatch)
    server = machine.process()
    _scope(server, THREAD_A, THREAD_A)
    _scope(server, THREAD_B, THREAD_B)
    machine.exit()
    assert sorted(resets) == sorted([sid(THREAD_A), sid(THREAD_B)])


@pytest.mark.parametrize("build", [None, lambda thread_id: None], ids=["identity off", "lease build returned none"])
def test_a_thread_that_holds_no_lease_still_has_its_subscription_set_dropped(build, monkeypatch) -> None:
    """The set is made for the thread's session whether or not the thread has a lease, so it is dropped on the same
    terms: when the thread is let go at the cap, and at shutdown."""
    monkeypatch.setattr(thread_identity, "MAX_THREADS", 1)
    resets = _record_resets(monkeypatch)
    _seed(monkeypatch, THREAD_A)
    identities = thread_identity.ThreadIdentities(build, host="codex")
    assert identities.ensure(THREAD_A) is None
    assert identities.ensure(THREAD_A) is None and resets == [], "the same thread again drops nothing"
    identities.ensure(THREAD_B)
    assert resets == [sid(THREAD_A)]
    identities.shutdown()
    assert resets == [sid(THREAD_A), sid(THREAD_B)]


def test_scratch_asked_for_after_shutdown_is_refused_and_makes_no_store() -> None:
    builds: list[str] = []
    identities = thread_identity.ThreadIdentities(None, host="codex", build_scratch=lambda s: builds.append(s) or FakeScratch(s),
                                                  drain=lambda session_id, store: store.close())
    identities.shutdown()
    with pytest.raises(RuntimeError, match="shut"):
        identities.scratch(THREAD_A)
    assert builds == []


def test_a_mint_that_finishes_after_shutdown_is_drained_and_not_kept() -> None:
    started, gate = threading.Event(), threading.Event()
    made: list[FakeScratch] = []
    drained: list[str] = []

    def build(session_id: str) -> FakeScratch:
        started.set()
        gate.wait(5)
        made.append(FakeScratch(session_id))
        return made[-1]

    def drain(session_id: str, store: FakeScratch) -> None:
        drained.append(session_id)
        store.close()

    identities = thread_identity.ThreadIdentities(None, host="codex", build_scratch=build, drain=drain)
    errors: list[BaseException] = []

    def call() -> None:
        try:
            identities.scratch(THREAD_A)
        except RuntimeError as exc:
            errors.append(exc)

    worker = threading.Thread(target=call)
    worker.start()
    assert started.wait(2)
    identities.shutdown()
    gate.set()
    worker.join(5)
    identities.wait_drains()
    assert len(errors) == 1, "the call that was waiting on the mint is refused"
    assert drained == [sid(THREAD_A)] and made[0].closed, "the store it made is drained, not left behind"
    assert not identities._scratch  # noqa: SLF001 — nothing is held after shutdown


# ── the drain of a tree's store, with no engine ────────────────────────────────────────────────────────────────────────


class _Flagged:
    """A T1 store of one tree with some flagged rows."""

    def __init__(self, rows: list[dict] | None = None, *, fail_reading: bool = False) -> None:
        self.rows, self.fail_reading, self.closed = rows or [], fail_reading, 0

    def flagged_entries(self) -> list[dict]:
        if self.fail_reading:
            raise ConnectionError("the T1 service is gone")
        return self.rows

    def close(self) -> None:
        self.closed += 1


@pytest.fixture
def t2_writes(monkeypatch):
    """What the drain hands to T2: each (op, rows), with the write itself stood in for."""
    from types import SimpleNamespace  # noqa: PLC0415

    from nexus import mcp_infra  # noqa: PLC0415

    written: list[tuple[str, list[dict]]] = []

    def t2_index_write(write_fn, *, op="t2_write"):
        return write_fn(object())

    def flush_rows_to_t2(db, entries, *, op, log):
        written.append((op, list(entries)))
        return SimpleNamespace(flushed=len(entries), kept=0)

    monkeypatch.setattr(mcp_infra, "t2_index_write", t2_index_write)
    monkeypatch.setattr(mcp_infra, "flush_rows_to_t2", flush_rows_to_t2)
    return written


def test_the_drain_writes_the_trees_flagged_rows_to_t2_and_closes_its_store(t2_writes) -> None:
    rows = [{"id": "a", "tags": "keep", "content": "one"}, {"id": "b", "tags": "keep", "content": "two"}]
    store = _Flagged(rows)
    thread_identity._drain_store(sid(THREAD_A), store)  # noqa: SLF001
    assert t2_writes == [("t1_thread_flush", rows)]
    assert store.closed >= 1  # the flush closes it and so does the drain: a second close is harmless


def test_a_drain_with_no_flagged_rows_writes_nothing_and_still_closes(t2_writes) -> None:
    store = _Flagged([])
    thread_identity._drain_store(sid(THREAD_A), store)  # noqa: SLF001
    assert t2_writes == [] and store.closed >= 1


def test_a_drain_that_cannot_read_or_write_never_raises_and_closes_the_store_once(t2_writes, monkeypatch) -> None:
    unreadable = _Flagged(fail_reading=True)
    thread_identity._drain_store(sid(THREAD_A), unreadable)  # noqa: SLF001
    assert unreadable.closed >= 1 and t2_writes == []

    from nexus import mcp_infra  # noqa: PLC0415

    def refuse(write_fn, *, op="t2_write"):
        raise ConnectionError("T2 is down")

    monkeypatch.setattr(mcp_infra, "t2_index_write", refuse)
    unwritable = _Flagged([{"id": "a", "tags": "keep", "content": "x"}])
    thread_identity._drain_store(sid(THREAD_A), unwritable)  # noqa: SLF001
    assert unwritable.closed >= 1


def test_a_tree_let_go_is_drained_through_the_default_drain_and_read_once(t2_writes) -> None:
    store = _Flagged([{"id": "a", "tags": "keep", "content": "x"}])
    identities = thread_identity.ThreadIdentities(None, host="codex", build_scratch=lambda session_id: store)
    assert identities.scratch(THREAD_A) is store
    identities.shutdown()
    assert t2_writes == [("t1_thread_flush", store.rows)] and store.closed >= 1


def test_a_flush_that_raises_still_closes_the_store_and_never_reaches_the_caller(monkeypatch) -> None:
    from nexus.mcp import core  # noqa: PLC0415

    def explode(*args, **kwargs):
        raise RuntimeError("the flush itself failed")

    monkeypatch.setattr(core, "_flush_flagged_t1_entries", explode)
    store = _Flagged([{"id": "a", "tags": "keep", "content": "x"}])
    thread_identity._drain_store(sid(THREAD_A), store)  # noqa: SLF001
    assert store.closed == 1
