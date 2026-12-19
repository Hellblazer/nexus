# SPDX-License-Identifier: AGPL-3.0-or-later
"""RDR-268 Step 16: cancelling a prompt during a synchronous MCP tool must not hide unread mail."""
from __future__ import annotations

import asyncio
import threading
from dataclasses import replace
from typing import Any

import anyio
import pytest

from nexus.mcp import core
from nexus.mcp import mail_peek as mp
from tests.identity.test_codex_peek_rebind import _unauthorized
from tests.mcp.test_mailbox_peek import REF_A, REF_B, World, context, ref
from tests.mcp.test_mailbox_peek_args import _text


@pytest.fixture(autouse=True)
def _fresh_state():
    mp.reset_for_tests()
    yield
    mp.reset_for_tests()


@pytest.mark.parametrize("stage", ["read", "late_read", "sender", "rebind", "retry"])
def test_cancelled_peek_leaves_the_previous_cursor_until_the_retry_delivers(
    monkeypatch: pytest.MonkeyPatch, stage: str,
) -> None:
    """Cancel the SDK request scope while its worker waits. The retry must still ask for everything after A."""
    world = World()
    entered = threading.Event()
    release = threading.Event()
    after_a = {"since": {"id": REF_A, "created_at": ref(REF_A)["created_at"]}}
    b = ref(REF_B, created_at="2026-12-15T10:00:01.000001Z")

    def pause() -> None:
        entered.set()
        assert release.wait(5)

    refused = stage in {"rebind", "retry"}

    def rebind(held: str | None) -> str:
        if stage == "rebind":
            pause()
        return "refreshed"

    monkeypatch.setattr(mp, "_rebound_token", rebind)

    def read(payload: dict[str, Any], timeout: float) -> Any:
        world.reads.append(payload)
        if len(world.reads) == 2 and refused:
            raise _unauthorized()
        if (len(world.reads) == 2 and stage in {"read", "late_read"}) or (len(world.reads) == 3 and stage == "retry"):
            pause()
            if stage == "late_read":
                world.now += mp.READ_DEADLINE_S + 0.1
        if not payload:
            return {"messages": [ref(REF_A)]}
        return {"messages": [b] if payload == after_a else []}

    def lookup(session: str) -> str:
        if len(world.reads) == 2 and stage == "sender":
            pause()
        return "i12"

    deps = replace(world.deps(), read=read, identity_of=lambda: lookup)
    monkeypatch.setattr(mp, "default_deps", lambda: deps)

    async def peek() -> str:
        return context(_text(await core.mcp.call_tool("mailbox_peek", {})))

    async def exercise() -> None:
        assert REF_A in await peek()
        scope = anyio.CancelScope()

        async def interruptible() -> None:
            with scope:
                await peek()

        task = asyncio.create_task(interruptible())
        try:
            assert await asyncio.to_thread(entered.wait, 5)
            scope.cancel()
        finally:
            release.set()
            await task

        assert REF_B in await peek()
        assert await peek() == ""
        assert world.reads[0] == {}
        assert world.reads[1:-1] == [after_a] * (3 if refused else 2)
        assert world.reads[-1] == {"since": {"id": REF_B, "created_at": b["created_at"]}}

    asyncio.run(exercise())


@pytest.mark.parametrize("slower_has_b", [True, False])
@pytest.mark.parametrize("same_time", [True, False])
def test_overlapping_sender_lookup_neither_repeats_nor_rewinds_the_cursor(slower_has_b: bool, same_time: bool) -> None:
    """Both started at the same cursor. Only the first to finish reports A, and B is reported exactly once."""
    from concurrent.futures import ThreadPoolExecutor

    entered, release = threading.Event(), threading.Event()
    a = ref(REF_A, created_at="2026-12-15T10:00:00Z")
    b = ref(REF_B, created_at=a["created_at"] if same_time else "2026-12-15T10:00:00.001Z")
    slow = World(answers=[{"messages": [a, b] if slower_has_b else [a]}])
    fast = World(answers=[{"messages": [a] if slower_has_b else [a, b]}])
    lookups: list[str] = []

    def lookup(session: str) -> str:
        lookups.append(session)
        entered.set()
        assert release.wait(5)
        return "i12"

    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(mp.peek, replace(slow.deps(), identity_of=lambda: lookup))
        try:
            assert entered.wait(5)
            early = context(mp.peek(fast.deps()))
        finally:
            release.set()
        late = context(first.result(timeout=5))
    assert REF_A in early and REF_A not in late
    assert (REF_B in late) == slower_has_b
    assert (REF_B in early) != slower_has_b
    assert late.count(mp.REFERENCE_PREFIX) == int(slower_has_b)
    assert len(lookups) == (2 if slower_has_b else 1)
    assert mp.peek(fast.deps()) == ""
    assert fast.reads[-1] == {"since": {"id": REF_B, "created_at": b["created_at"]}}


def test_sender_lookup_cannot_erase_newer_engine_failures() -> None:
    """A read succeeded before three failures. Resolving that earlier sender must not close the new breaker."""
    slow = World(answers=[{"messages": [ref(REF_A)]}])
    failing = World(scope="thread:other", answers=[TimeoutError() for _ in range(mp.BREAKER_FAILURES)])

    def lookup(session: str) -> str:
        for _ in range(mp.BREAKER_FAILURES):
            assert context(mp.peek(failing.deps())) == mp.NOTICE_UNCHECKED
        assert len(failing.reads) == mp.BREAKER_FAILURES
        return "i12"

    assert REF_A in context(mp.peek(replace(slow.deps(), identity_of=lambda: lookup)))
    assert context(mp.peek(failing.deps())) == mp.NOTICE_UNCHECKED
    assert len(failing.reads) == mp.BREAKER_FAILURES


def test_bounded_notice_commits_only_the_references_it_shows(monkeypatch: pytest.MonkeyPatch) -> None:
    a, b = ref(REF_A), ref(REF_B)
    world = World(answers=[{"messages": [a, b]}, {"messages": [b]}])
    first = mp.render([a], world.identity_of())
    monkeypatch.setattr(mp, "MAX_CONTEXT_CHARS", len(first))
    assert context(mp.peek(world.deps())) == first
    assert REF_B in context(mp.peek(world.deps()))
    assert world.reads[1] == {"since": {"created_at": a["created_at"], "id": REF_A}}
