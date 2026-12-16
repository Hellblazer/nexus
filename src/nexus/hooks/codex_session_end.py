# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""The ``codex-session-end`` hook verb: flag-flush of the thread tree's T1 scratch (RDR-268 Step 7, nexus-c6t9v.2.11).

Codex hands a hook no way to call the nx-mcp server (a hook can start an ``mcp_tool`` handler, but the Codex profile of the server
has no drain tool, and SessionEnd output is ignored in any case). So the hook reads the T1 session itself: the session id is
``thread_session_id(<thread id>)``, the id the server derives for the same thread, a token is minted for it, the flagged rows are
listed and written to T2 through the same time-ordered flush the server and the Claude SessionEnd hook use. A thread that is a
root of its tree owns the T1 session of that id; a spawned child's tree is its root's, so a child's SessionEnd finds nothing
flagged and writes nothing.

The server also drains at its own exit, so this is the second path: it covers a server that was killed before it got to. The whole
flush, imports included, runs in a daemon thread joined for :data:`FLUSH_DEADLINE_S`; Codex clamps SessionEnd to 1-3 s (the
hook entry asks for 3), and a flush still running at the deadline is abandoned, not waited for. It prints nothing and never fails.
"""
from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from nexus._hook_runtime._io import HookResult

#: What the flush may take, counted from the start of ``run``. Python's start and the nx-hook import come before it, and Codex ends
#: the hook at 3 s.
FLUSH_DEADLINE_S: float = 1.5


@dataclass(frozen=True)
class FlushResult:
    pending: int = 0
    flushed: int = 0
    outcome: str = ""


def _open_store(session_id: str) -> Any:
    from nexus.mcp import thread_identity  # noqa: PLC0415 -- the server's own builder, so the hook reads the session the same way

    return thread_identity._build_scratch(session_id)  # noqa: SLF001


def _write(rows: list[dict]) -> int:
    from nexus.mcp_infra import flush_rows_to_t2, t2_index_write  # noqa: PLC0415 -- deferred: the hook pays for the engine client only when rows are flagged
    import structlog  # noqa: PLC0415

    log = structlog.get_logger(__name__)

    def write(db: Any) -> int:
        return flush_rows_to_t2(db, rows, op="codex_session_end_flush", log=log).flushed

    return t2_index_write(write, op="codex_session_end_flush")


def flush(thread_id: str, *, open_store: Callable[[str], Any] | None = None, write: Callable[[list[dict]], int] | None = None,
          deadline: float | None = None) -> FlushResult:
    """Write the flagged rows of *thread_id*'s T1 session to T2, within *deadline* seconds; never raises."""
    outcome: dict[str, Any] = {}

    def work() -> None:
        try:
            from nexus.mcp.thread_identity import thread_session_id  # noqa: PLC0415 -- the id the server derives for this thread

            store = (open_store or _open_store)(thread_session_id(thread_id))
            try:
                rows = list(store.flagged_entries())
            finally:
                close = getattr(store, "close", None)
                if callable(close):
                    close()
            outcome["pending"] = len(rows)
            outcome["flushed"] = (write or _write)(rows) if rows else 0
            outcome["outcome"] = "flushed" if rows else "nothing flagged"
        except Exception as exc:  # noqa: BLE001 -- SessionEnd cannot fail the host; the cause goes into the result
            outcome["outcome"] = f"failed: {type(exc).__name__}: {exc}"

    worker = threading.Thread(target=work, name="codex-session-end-flush", daemon=True)
    worker.start()
    worker.join(FLUSH_DEADLINE_S if deadline is None else deadline)
    if "outcome" not in outcome:
        return FlushResult(pending=int(outcome.get("pending", 0)), outcome="deadline")
    return FlushResult(int(outcome.get("pending", 0)), int(outcome.get("flushed", 0)), str(outcome["outcome"]))


def thread_id_of(payload: object) -> str | None:
    """The payload's thread id when it could be one (the server's own pattern), else None."""
    value = payload.get("session_id") if isinstance(payload, dict) else None
    if not isinstance(value, str):
        return None
    from nexus.mcp.thread_identity import _THREAD_ID  # noqa: PLC0415, SLF001 -- one pattern for what counts as a thread id

    return value if _THREAD_ID.fullmatch(value) else None


def run(payload: dict | None, *, open_store: Callable[[str], Any] | None = None,
        write: Callable[[list[dict]], int] | None = None) -> HookResult:
    thread_id = thread_id_of(payload)
    if thread_id is not None:
        flush(thread_id, open_store=open_store, write=write)
    return HookResult(stdout=None)
