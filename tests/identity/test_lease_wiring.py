# SPDX-License-Identifier: AGPL-3.0-or-later
"""The identity lease through the MCP server's own entry points (RDR-253 Step 3 wiring): started by core's start path on
its own thread, a marker adopted through ``_t1_handoff_tick``, shut down through the exit path. Real engine, real lease
thread, this process standing in for both Claude (a registry file in a tmp CLAUDE_CONFIG_DIR) and the MCP server.

Each row runs on a scoped world inside the shared tenant of tests/identity/test_identity_engine_journeys.py (this
module holds no test of its own). Its environment patches end with the row (``pytest.MonkeyPatch.context``) and its
lease thread is stopped and joined before the row returns, so the next row starts with no lease running."""
from __future__ import annotations

import asyncio
import contextlib
import json
import os
import sys
import threading
import time
import uuid
from pathlib import Path
from urllib.parse import urlsplit

import pytest
import structlog

import nexus.daemon.service_registry as service_registry
import nexus.session as session
from nexus import config as nx_config
from nexus.daemon.t1_handoff import write_handoff_marker
from nexus.db.t2.http_memory_store import HttpMemoryStore
from nexus.db.t2.http_tuple_store import HttpTupleStore
from nexus.hooks.identity_bind import bind_at_session_start, handoff_fields
from nexus.identity import token_header
from nexus.identity.holder import os_start_time
from nexus.identity.token_file import token_path
from nexus.mcp import identity_lease, subscriptions
from nexus.tuple_directory import DirectoryResolutionError, check_from_address_is_own, resolve_default_sender
from tests._settle import settle
from tests.identity.conftest import World
from tests.identity.fakes import ps_style


def _registry(claude_dir: Path, pid: int, session_id: str) -> None:
    (claude_dir / "sessions").mkdir(parents=True, exist_ok=True)

    (claude_dir / "sessions" / f"{pid}.json").write_text(json.dumps({
        "pid": pid, "sessionId": session_id, "startedAt": 5_000_000, "procStart": ps_style(os_start_time(pid)),
        "kind": "interactive", "entrypoint": "cli", "name": "", "updatedAt": 1}))


def row_the_lease_starts_from_cores_start_path_adopts_a_marker_through_the_handoff_tick_and_ends_at_exit(
        world: World) -> None:

    from nexus.mcp import core  # noqa: PLC0415 — only the engine journey imports the server

    me = os.getpid()
    claude_dir = world.tmp / "claude"
    with pytest.MonkeyPatch.context() as monkeypatch:                          # the row's patches end with the row
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(claude_dir))
        monkeypatch.delenv("NX_IDENTITY_LEASE", raising=False)               # the suite switches the lease off; this row wants it
        monkeypatch.setattr(session, "find_immediate_claude_pid", lambda start_pid=None: me)
        monkeypatch.setattr(session, "_command_name_of", lambda pid, **kw: "claude")
        config_dir = nx_config.nexus_config_dir()
        alpha = world.seat("alpha")
        s1, s2 = world.q("s1"), world.q("s2")
        _registry(claude_dir, me, s1)
        try:
            started = bind_at_session_start(s1, "startup", env={"NX_SEAT": world.q("alpha")}, claude_pid=me)
            assert started.outcome.identity == alpha and started.outcome.generation == 1

            async def start_through_cores_start_path() -> None:
                core._start_t1_handoff_watch_task()                            # the real start path, which starts the lease
                await core._cancel_t1_handoff_watch_task()

            asyncio.run(start_through_cores_start_path())      # tests/mcp/test_identity_wiring_guard.py pins the call without an engine
            lease = identity_lease.current()
            assert lease is not None and token_header._LEASE_OWNER, "the server owns the binding: its spawn-time session id is not checked"
            deadline = time.monotonic() + 15
            while not lease.bound and time.monotonic() < deadline:             # its thread reads the token file within seconds
                time.sleep(0.2)
            assert lease.bound and (lease.identity, lease.generation) == (alpha, 1)

            _registry(claude_dir, me, s2)                                      # /clear: the hook binds, then writes the marker
            cleared = bind_at_session_start(s2, "clear", env={}, claude_pid=me)
            write_handoff_marker(me, new_session_id=s2, claude_pid=me, config_dir=config_dir,
                                 **handoff_fields(cleared, "clear"))
            monkeypatch.setenv("NX_T1_SESSION_ID", s2)                         # the T1 side has nothing to re-lease
            asyncio.run(core._t1_handoff_tick(me, structlog.get_logger("test")))
            assert lease.session_id == s2, "the marker's identity fields reached the lease through the real tick"
            assert world.events(alpha) == ["start", "clear"]

            monkeypatch.setattr(service_registry, "pid_alive", lambda pid, **kw: False)     # Claude has exited
            core.identity_seam.start_shutdown()                                # the exit path's identity shutdown
            core.identity_seam.await_shutdown()
            assert world.identity(alpha)["state"] == "ended" and world.events(alpha)[-1] == "end"
            assert not token_path(config_dir / "identity", me, 5_000_000).exists()
            assert identity_lease.current() is None and not token_header._LEASE_OWNER
        finally:
            with contextlib.suppress(Exception):
                identity_lease.shutdown()                                      # idempotent: stops, joins and clears whatever a failure left
    left = [t for t in threading.enumerate() if t.name == "nx-identity-lease"]
    for t in left:
        t.join(timeout=5)
    assert not any(t.is_alive() for t in left), "the lease thread must be gone before the next row"


def row_standalone_mcp_binds_and_exchanges_mail_with_claude(world: World) -> None:
    """A host with no Claude registry gets its own lease and reply address."""

    from nexus.mcp import core  # noqa: PLC0415 — exercise the public mail tool
    from tests.identity.test_group_journeys import _as_actor, _bind_as_session  # noqa: PLC0415 — peer fixture

    world.now = time.time()
    peer_sid = "664983ee-e733-450a-b233-4edbe845888d"
    world.seat("peer")
    peer = _bind_as_session(world, 234, "peer", peer_sid)
    assert peer.handoff and peer.token_file
    sid = "1b252497-a918-4afb-bb75-90e70d565dc4"
    with pytest.MonkeyPatch.context() as mp:
        for key in ("NX_IDENTITY_LEASE", "NX_IDENTITY_BIND", "NX_IDENTITY_TOKEN", "NX_T1_SESSION_ID", "NX_T1_SESSION"):
            mp.delenv(key, raising=False)
        mp.setenv("NX_MCP_HOST", "codex")
        mp.setenv("NX_SESSION_ID", sid)
        mp.setenv("NX_SEAT", "never-take-this-seat")
        mp.setenv("CLAUDE_CONFIG_DIR", str(world.tmp / "empty"))
        inbox = subscriptions.SubscriptionSet(session_id=sid)
        identity_lease.add_identity_listener(inbox.set_identity)
        try:
            lease = identity_lease.start()
            assert lease is not None
            deadline = time.monotonic() + 10
            while not inbox.identity_mailbox and time.monotonic() < deadline:
                time.sleep(0.02)
            me = lease.identity
            assert lease.bound and me and me != peer.identity
            assert world.identity(me)["kind"] == "ephemeral"
            assert world.client.session(sid)["identity"] == me
            assert resolve_default_sender() == me
            assert check_from_address_is_own(me) == me
            with pytest.raises(DirectoryResolutionError, match="reply address"):
                check_from_address_is_own(sid)
            assert inbox.identity_mailbox == f"mailbox/{me}"
            memory = HttpMemoryStore(base_url=world.base_url, tenant="default", _token=os.environ["NX_SERVICE_TOKEN"])
            title = world.q(f"codex ({me})")
            memory.put("threads", title, f"identity: {me}\n")
            assert memory.get("threads", title)["content"].strip() == f"identity: {me}"
            store = HttpTupleStore(base_url=world.base_url, tenant="default", _token=os.environ["NX_SERVICE_TOKEN"])
            sent = core.mailbox_send(peer.identity, body="question")
            assert sent.get("from") == me, sent
            with _as_actor(peer.token_file):
                with pytest.raises(Exception, match="not_owner"):
                    memory.put("threads", title, f"identity: {me}\nchanged by peer")
                question = store.rd(f"mailbox/{peer.identity}", {"to": peer.identity}, n=1)[0]
                assert question.sender_session == sid
                reply = core.mailbox_send(question.dims["from"], body="response")
                assert reply.get("from") == peer.identity, reply
            response = store.rd(inbox.identity_mailbox, {"to": me}, n=1)[0]
            assert response.body == "response" and response.sender_session == peer_sid
            assert lease.token_path() is None
            assert token_header.current().identity == me
        finally:
            identity_lease.shutdown()
            identity_lease.remove_identity_listener(inbox.set_identity)
        assert world.identity(me)["state"] == "ended"
        assert not inbox.identity_mailbox and token_header.current() is None
        assert world.identity(peer.identity)["state"] == "live"


def row_standalone_mcp_over_stdio(world: World) -> None:
    """The public tools expose a reply address when started without a host hook."""
    from mcp import ClientSession  # noqa: PLC0415 — the transport is only needed for this row
    from mcp.client.stdio import StdioServerParameters, stdio_client  # noqa: PLC0415

    sid = "c4a15ed9-9df9-46f8-8a98-4c024e8a2ca2"
    env = {key: value for key, value in os.environ.items() if key.startswith(("NX_", "NEXUS_"))}
    for key in ("NX_T1_SESSION", "NX_T1_SESSION_ID", "NX_IDENTITY_TOKEN", "NX_IDENTITY_LEASE", "NX_IDENTITY_BIND"):
        env.pop(key, None)
    assert env["NX_SERVICE_URL"] == world.base_url and urlsplit(world.base_url).hostname in {"127.0.0.1", "::1"}
    source = str(Path(__file__).resolve().parents[2] / "src")
    env.update(PYTEST_CURRENT_TEST=os.environ["PYTEST_CURRENT_TEST"],
               NX_SESSION_ID=sid, NX_MCP_HOST="example", NEXUS_CONFIG_DIR=str(world.config_dir),
               NX_ALLOW_PROD_WRITE="Standalone MCP journey writes only to the pytest loopback tenant",
               PYTHONPATH=os.pathsep.join(filter(None, (source, os.environ.get("PYTHONPATH")))),
               PYTHONDONTWRITEBYTECODE="1")
    params = StdioServerParameters(command=sys.executable, args=["-c", "from nexus.mcp.core import main; main()"],
                                   env=env)

    async def exercise() -> None:
        async with asyncio.timeout(45), stdio_client(params) as (read, write), ClientSession(read, write) as client:
            await client.initialize()
            deadline = time.monotonic() + 10
            while True:
                subs = await client.call_tool("tuple_subscriptions", {})
                assert not subs.is_error, subs.content
                if subs.content or time.monotonic() >= deadline:
                    break
                await asyncio.sleep(0.1)
            assert subs.content, "the server never advertised an inbox"
            mailbox = json.loads(subs.content[0].text)["subspace"]
            me = world.client.session(sid)["identity"]
            assert mailbox == f"mailbox/{me}"
            sent = await client.call_tool("mailbox_send", {"to": me, "body": "stdio round trip"})
            assert not sent.is_error and json.loads(sent.content[0].text)["from"] == me, sent.content
            received = await client.call_tool("tuple_rd", {"subspace": mailbox})
            assert not received.is_error and json.loads(received.content[0].text)["body"] == "stdio round trip"

    asyncio.run(exercise())


def row_codex_threads_keep_their_identity_and_mailbox_across_a_restart(world: World) -> None:
    """Codex sends ``_meta.threadId`` and no thread environment variable: a stdio server binds each thread's identity from the
    request, and the next process serving the same thread takes the same identity (and mailbox) up again."""
    from mcp import ClientSession  # noqa: PLC0415 — the transport is only needed for this row
    from mcp.client.stdio import StdioServerParameters, stdio_client  # noqa: PLC0415

    from nexus.mcp import push_notices  # noqa: PLC0415
    from nexus.mcp.thread_identity import thread_session_id  # noqa: PLC0415

    thread_a, thread_b = str(uuid.uuid4()), str(uuid.uuid4())
    launcher_sid = "5b7f3c0a-6c1e-4b53-9a61-0c0de7a1c0d1"
    env = {key: value for key, value in os.environ.items() if key.startswith(("NX_", "NEXUS_"))}
    for key in ("NX_T1_SESSION", "NX_T1_SESSION_ID", "NX_IDENTITY_TOKEN", "NX_IDENTITY_LEASE", "NX_IDENTITY_BIND"):
        env.pop(key, None)
    source = str(Path(__file__).resolve().parents[2] / "src")
    env.update(PYTEST_CURRENT_TEST=os.environ["PYTEST_CURRENT_TEST"],
               NX_SESSION_ID=launcher_sid, NX_MCP_HOST="codex", NEXUS_CONFIG_DIR=str(world.config_dir),
               NX_ALLOW_PROD_WRITE="Codex thread identity journey writes only to the pytest loopback tenant",
               PYTHONPATH=os.pathsep.join(filter(None, (source, os.environ.get("PYTHONPATH")))),
               PYTHONDONTWRITEBYTECODE="1")

    async def mailbox_of(client: ClientSession, thread: str) -> str:
        result = await client.call_tool("tuple_subscriptions", {}, meta={"threadId": thread, "sessionId": thread})
        assert not result.is_error, result.content
        entries = [json.loads(block.text) for block in result.content]
        assert entries, "the server advertised no inbox for the thread"
        return entries[0]["subspace"]

    seat = world.q("codex-seat")
    env["NX_SERVICE_TOKEN"] = world.data_client.credential()
    params = StdioServerParameters(command=sys.executable, args=["-c", "from nexus.mcp.core import main; main()"], env=env)

    async def serve(*threads: str, promote: bool = False) -> list[str]:
        async with asyncio.timeout(60), stdio_client(params) as (read, write), ClientSession(read, write) as client:
            await client.initialize()
            addresses = [await mailbox_of(client, thread) for thread in threads]
            if promote:
                result = await client.call_tool("identity_promote", {"name": seat}, meta={"threadId": thread_a})
                assert not result.is_error, result.content
                assert await mailbox_of(client, thread_a) == addresses[0]
                # A second real MCP process must leave the live seat and its index alone.
                async with stdio_client(params) as (r2, w2), ClientSession(r2, w2) as contender:
                    await contender.initialize()
                    blocked = await contender.call_tool("tuple_subscriptions", {}, meta={"threadId": thread_a})
                    assert not blocked.is_error and not any("mailbox/" in b.text for b in blocked.content)
                    assert world.client.session(thread_session_id(thread_a))["identity"] == addresses[0].split("/")[1]
                sender, recipient, body = thread_b, seat, "before restart"
            else:
                sender, recipient, body = thread_a, addresses[0].removeprefix("mailbox/"), "after restart"
            sent = await client.call_tool("mailbox_send", {"to": recipient, "body": body}, meta={"threadId": sender})
            assert not sent.is_error, sent.content
            assert json.loads(sent.content[0].text)["from"] == addresses[threads.index(sender)].removeprefix("mailbox/")
            return addresses

    first = asyncio.run(serve(thread_a, thread_b, thread_a, promote=True))
    assert first[0] == first[2] != first[1], first
    me_a = world.client.session(thread_session_id(thread_a))["identity"]
    me_b = world.client.session(thread_session_id(thread_b))["identity"]
    assert first[0] == f"mailbox/{me_a}" and first[1] == f"mailbox/{me_b}" and me_a != me_b
    assert world.identity(me_a)["state"] in ("live", "lapsed"), "the exit left the thread's identity open"

    assert world.client.alias(seat)["identity"] == me_a
    assert world.identity(me_b)["kind"] == "ephemeral"
    second = asyncio.run(serve(thread_b, thread_a))
    assert second == [first[1], first[0]], "both ephemeral and named identities survive restart"
    assert world.client.alias(seat)["identity"] == me_a
    assert world.identity(me_a)["state"] == "live" and int(world.identity(me_a)["generation"]) >= 2
    store = HttpTupleStore(base_url=world.base_url, tenant="default", _token=os.environ["NX_SERVICE_TOKEN"])
    for receiver, sender, body in [(me_a, thread_b, "before restart"), (me_b, thread_a, "after restart")]:
        mail = store.rd(f"mailbox/{receiver}", {"to": receiver}, n=1)[0]
        assert mail.body == body and mail.sender_session == thread_session_id(sender)
        assert push_notices._row_case(mail) is None, "both senders must verify"  # noqa: SLF001


def row_codex_thread_move_during_promotion_cannot_name_the_new_holder(world: World) -> None:
    from nexus.identity.bind_client import IdentityApiError  # noqa: PLC0415
    from nexus.identity.token_file import TokenFile  # noqa: PLC0415

    sid = world.q("original")
    holder = dict(host=world.host, pid=7701, started_at=1234, proc_start="2026-11-17T08:00:00Z", session_id=sid)
    first = world.data_client.create_ephemeral(display_name="thread", created_by="session", evidence=holder)
    record = TokenFile(identity=first["id"], generation=first["generation"], token=first["identity_token"],
                       expires_at=None, **holder)
    moved = world.client.bind(record.identity, "clear", record.generation, {**holder, "session_id": world.q("new")})
    assert moved["generation"] == record.generation
    for client in (world.client, world.data_client):
        with pytest.raises(IdentityApiError) as refused:
            client.promote_thread(record, world.q("old-thread"))
        assert refused.value.code == "binding_changed"
    assert world.identity(record.identity)["kind"] == "ephemeral"


def row_codex_thread_with_no_launcher_session_has_its_own_scratch_subscriptions_and_verified_mail(world: World) -> None:
    """Codex starts the server with no ``NX_SESSION_ID`` (the live run of 2026-12-15): each thread's subscription set and
    T1 scratch are scoped by its own session id, and its mail is stamped with the session its identity is bound to, so a
    receiver resolving that stamp through the engine labels nothing."""
    from mcp import ClientSession  # noqa: PLC0415 — the transport is only needed for this row
    from mcp.client.stdio import StdioServerParameters, stdio_client  # noqa: PLC0415

    from nexus.mcp import push_notices  # noqa: PLC0415
    from nexus.mcp.thread_identity import thread_session_id  # noqa: PLC0415

    thread_a, thread_b, child = str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4())
    env = {key: value for key, value in os.environ.items() if key.startswith(("NX_", "NEXUS_"))}
    for key in ("NX_T1_SESSION", "NX_T1_SESSION_ID", "NX_SESSION_ID", "NX_IDENTITY_TOKEN", "NX_IDENTITY_LEASE",
                "NX_IDENTITY_BIND"):
        env.pop(key, None)
    source = str(Path(__file__).resolve().parents[2] / "src")
    env.update(PYTEST_CURRENT_TEST=os.environ["PYTEST_CURRENT_TEST"],
               NX_MCP_HOST="codex", NEXUS_CONFIG_DIR=str(world.config_dir),
               NX_ALLOW_PROD_WRITE="Codex thread scratch journey writes only to the pytest loopback tenant",
               PYTHONPATH=os.pathsep.join(filter(None, (source, os.environ.get("PYTHONPATH")))),
               PYTHONDONTWRITEBYTECODE="1")
    params = StdioServerParameters(command=sys.executable, args=["-c", "from nexus.mcp.core import main; main()"], env=env)
    topic = f"board/{world.q('codex-thread-topic')}"
    note = f"codex thread note {uuid.uuid4().hex}"
    flagged = f"codex child flagged note {uuid.uuid4().hex}"

    async def call(client: ClientSession, thread: str, tool: str, args: dict, session: str | None = None) -> list[str]:
        result = await client.call_tool(tool, args, meta={"threadId": thread, "sessionId": session or thread})
        texts = [block.text for block in result.content]
        assert not result.is_error and not any("no resolvable session id" in t or "T1 unavailable" in t for t in texts), (
            tool, texts)
        return texts

    async def exercise() -> dict[str, list[str]]:
        async with asyncio.timeout(90), stdio_client(params) as (read, write), ClientSession(read, write) as client:
            await client.initialize()
            seen: dict[str, list[str]] = {}
            seen["subs_a"] = await call(client, thread_a, "tuple_subscriptions", {})
            seen["subs_b"] = await call(client, thread_b, "tuple_subscriptions", {})
            seen["subscribe_a"] = await call(client, thread_a, "tuple_subscribe", {"subspace": topic})
            seen["subs_a2"] = await call(client, thread_a, "tuple_subscriptions", {})
            seen["subs_b2"] = await call(client, thread_b, "tuple_subscriptions", {})
            seen["put_a"] = await call(client, thread_a, "scratch", {"action": "put", "content": note})
            seen["search_a"] = await call(client, thread_a, "scratch", {"action": "search", "query": note})
            seen["search_b"] = await call(client, thread_b, "scratch", {"action": "search", "query": note})
            # a spawn_agent child: its own threadId, the root's sessionId
            seen["search_child"] = await call(client, child, "scratch", {"action": "search", "query": note}, session=thread_a)
            seen["put_child"] = await call(client, child, "scratch", {"action": "put", "content": flagged, "persist": True},
                                           session=thread_a)
            seen["subs_child"] = await call(client, child, "tuple_subscriptions", {}, session=thread_a)
            seen["search_root_for_child"] = await call(client, thread_a, "scratch", {"action": "search", "query": flagged})
            me_b = json.loads(seen["subs_b"][0])["subspace"].removeprefix("mailbox/")
            seen["sent"] = await call(client, thread_a, "mailbox_send", {"to": me_b, "body": "thread mail"})
            return seen

    seen = asyncio.run(exercise())
    me_a = world.client.session(thread_session_id(thread_a))["identity"]
    me_b = world.client.session(thread_session_id(thread_b))["identity"]
    assert json.loads(seen["subs_a"][0])["subspace"] == f"mailbox/{me_a}" and me_a != me_b
    assert seen["subscribe_a"] == [f"Subscribed {topic}"]
    assert topic in "".join(seen["subs_a2"]) and topic not in "".join(seen["subs_b2"]), "one thread's subscription set"
    assert note in "".join(seen["search_a"]) and note not in "".join(seen["search_b"]), "one thread's scratch"
    assert json.loads(seen["sent"][0])["from"] == me_a
    assert note in "".join(seen["search_child"]), "a spawned child reads its root's scratch"
    assert flagged in "".join(seen["search_root_for_child"]), "and the root reads the child's"
    me_child = world.client.session(thread_session_id(child))["identity"]
    assert me_child not in (me_a, me_b) and json.loads(seen["subs_child"][0])["subspace"] == f"mailbox/{me_child}", (
        "the child keeps its own identity and mailbox")
    memory = HttpMemoryStore(base_url=world.base_url, tenant="default", _token=os.environ["NX_SERVICE_TOKEN"])
    def drained() -> list[str]:                              # the server drains its tree's flagged rows as it exits
        titles = [row["title"] for row in memory.list_entries("scratch_sessions")
                  if row["title"].startswith(thread_session_id(thread_a))]
        return [t for t in titles if flagged in (memory.get("scratch_sessions", t) or {}).get("content", "")]

    settle(lambda: "" if drained() else "no T2 row with the flagged note yet", 15, interval=0.25, what="the tree's flagged-row drain")
    assert drained(), "the flagged note of the tree reached T2 when the server shut down"
    store = HttpTupleStore(base_url=world.base_url, tenant="default", _token=os.environ["NX_SERVICE_TOKEN"])
    mail = store.rd(f"mailbox/{me_b}", {"to": me_b}, n=1)[0]
    assert mail.body == "thread mail" and mail.sender_session == thread_session_id(thread_a)
    assert push_notices._row_case(mail) is None, "the receiver labels the thread's mail"  # noqa: SLF001


ROWS = (
    row_the_lease_starts_from_cores_start_path_adopts_a_marker_through_the_handoff_tick_and_ends_at_exit,
    row_codex_thread_with_no_launcher_session_has_its_own_scratch_subscriptions_and_verified_mail,
    row_standalone_mcp_over_stdio,
    row_standalone_mcp_binds_and_exchanges_mail_with_claude,
    row_codex_threads_keep_their_identity_and_mailbox_across_a_restart,
    row_codex_thread_move_during_promotion_cannot_name_the_new_holder,
)
