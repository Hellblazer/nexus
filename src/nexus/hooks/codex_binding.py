# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""What a Codex session hook knows from the engine about its thread: its identity, binding generation and threads-board entry.

RDR-268 Step 7 scopes a thread's session state to the thread and its binding generation. The MCP server binds one identity per
thread under ``thread_session_id(thread_id)`` (:mod:`nexus.identity.thread_session`); the identity index answers
``GET /sessions/<id>`` with the identity and its current generation, which rises when another process takes the identity. A hook is
a separate process and holds no lease, so it asks the engine. A thread that has made no nexus tool call has no binding yet
(``none``); an engine that does not answer is ``unavailable``.

Both reads (the index, then one full-text search of the ``threads`` project for the entry whose own ``identity:`` line is the
thread's) share one deadline, :data:`STATE_DEADLINE_S`, run in a daemon thread the hook stops waiting for, and fail open: the caller
gets what had arrived, never an exception. Project instructions are not read here: Codex loads ``AGENTS.md`` itself.
"""
from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from nexus.identity.board import identity_of
from nexus.identity.thread_session import thread_session_id

#: The whole engine part of one hook: the identity read and the board read together.
STATE_DEADLINE_S: float = 1.5
#: A request is cut at this, and at what is left of :data:`STATE_DEADLINE_S` when that is less.
REQUEST_TIMEOUT_S: float = 1.0
#: The board entry's share of the session context, in bytes of UTF-8 (the whole text is capped by ``SESSION_CONTEXT_MAX_BYTES``).
BOARD_MAX_BYTES: int = 4_000
BOARD_CUT_MARKER: str = "\n[conexus: threads-board entry cut at the size bound]\n"
BOARD_PROJECT = "threads"
GENERATION_NONE = "none"
GENERATION_UNKNOWN = "unknown"


@dataclass(frozen=True)
class Binding:
    """``bound`` (identity and generation known), ``none`` (the thread has no identity yet) or ``unavailable`` (not answered)."""

    status: str
    identity: str = ""
    generation: str = GENERATION_UNKNOWN


@dataclass
class ThreadState:
    binding: Binding = field(default_factory=lambda: Binding("unavailable"))
    #: The entries found (title, content); ``None`` when the board was not read.
    entries: list[tuple[str, str]] | None = None


def identity_client(timeout: float) -> Any:
    """The identity client of this machine's engine; a seam for tests."""
    from nexus.identity.bind_client import IdentityClient  # noqa: PLC0415 -- the hook pays for the HTTP client only when it asks

    return IdentityClient.from_config(timeout=timeout)


def memory_store(timeout: float) -> Any:
    """The T2 memory client of this machine's engine; a seam for tests."""
    from nexus.db.t2.http_memory_store import HttpMemoryStore  # noqa: PLC0415 -- as above

    return HttpMemoryStore(timeout=timeout)


def _binding(thread_id: str, timeout: float, factory: Callable[[float], Any]) -> Binding:
    from nexus.identity.bind_client import IdentityApiError  # noqa: PLC0415 -- as above

    client = factory(timeout)
    try:
        row = client.session(thread_session_id(thread_id))
    except IdentityApiError as exc:
        return Binding("none", generation=GENERATION_NONE) if exc.status == 404 else Binding("unavailable")
    finally:
        close = getattr(client, "close", None)
        if close:
            close()
    generation = row.get("current_generation", row.get("generation"))
    identity = str(row.get("identity") or "")
    if not identity or not isinstance(generation, int) or isinstance(generation, bool):
        return Binding("unavailable")
    return Binding("bound", identity, str(generation))


def _entries(identity: str, timeout: float, factory: Callable[[float], Any]) -> list[tuple[str, str]]:
    rows = factory(timeout).search(f"identity: {identity}", project=BOARD_PROJECT, access="silent", timeout=timeout,
                                   retry_read_timeout=False)
    found = [(str(r.get("title", "")), str(r.get("content", ""))) for r in rows]
    return [(title, content) for title, content in found if identity_of(content) == identity]


def thread_state(thread_id: object, *, with_board: bool = True, seconds: float | None = None) -> ThreadState:
    """The binding of *thread_id* and, when bound and *with_board*, its board entries, within one deadline. Never raises; a read that
    did not finish leaves its part ``unavailable`` or ``None``."""
    state = ThreadState()
    if not isinstance(thread_id, str) or not thread_id:
        return state
    end = time.monotonic() + (STATE_DEADLINE_S if seconds is None else seconds)

    def left() -> float:
        return max(0.05, min(REQUEST_TIMEOUT_S, end - time.monotonic()))

    def work() -> None:
        try:
            state.binding = _binding(thread_id, left(), identity_client)
            if with_board and state.binding.status == "bound":
                state.entries = _entries(state.binding.identity, left(), memory_store)
        except Exception:  # noqa: BLE001 -- a read that fails leaves its part unknown; the hook goes on without it
            return

    worker = threading.Thread(target=work, daemon=True, name="codex-binding")
    worker.start()
    worker.join(max(0.0, end - time.monotonic()))
    return state


def render_board(entries: list[tuple[str, str]] | None, binding: Binding) -> str:
    """The board section of the session text: the entries (cut at :data:`BOARD_MAX_BYTES`), or one line saying why there are none."""
    if binding.status == "none":
        return ("No threads-board entry: this thread has no identity yet (it binds on its first nexus tool call). "
                "Keep one in project `threads` once it has.")
    if binding.status != "bound" or entries is None:
        return ("The threads-board entry of this thread could not be loaded (the engine did not answer in time). Find it in project "
                "`threads` with `memory_search` before going on.")
    if not entries:
        return f"No threads-board entry names identity {binding.identity}. Write one in project `threads` (its first line `identity: {binding.identity}`)."
    body = "\n\n".join(f"### {title}\n{content.strip()}" for title, content in entries)
    data = body.encode("utf-8")
    if len(data) > BOARD_MAX_BYTES:
        room = BOARD_MAX_BYTES - len(BOARD_CUT_MARKER.encode("utf-8"))
        body = data[:room].decode("utf-8", errors="ignore") + BOARD_CUT_MARKER
    return "## Your threads-board entry (the notes you keep for this thread's work)\n" + body
