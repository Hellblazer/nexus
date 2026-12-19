# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: plugin
# guards: nexus-c6t9v.2.11; src/nexus/hooks/codex_session_end.py
# class: U
"""The Codex SessionEnd hook flushes the flagged T1 rows of the thread's tree (RDR-268 Step 7).

The nx-mcp server drains each tree it holds at its own exit (``thread_identity.shutdown``). This hook is the second path: it runs
when Codex ends the session, reads the T1 session of the thread id in the payload (the same ``thread_session_id`` the server
derives), and writes the flagged rows to T2 with the same time-ordered flush (``mcp_infra.flush_rows_to_t2``), so a server that
was killed before it drained leaves nothing behind. Codex gives SessionEnd 1 to 3 seconds and ignores its output, so the work is
bounded below that and the hook never prints.
"""
from __future__ import annotations

import os
import threading
import time
import uuid
from pathlib import Path
from typing import Any

import pytest

from nexus import mcp_infra
from nexus.hooks import codex_session_end as end
from nexus.mcp.thread_identity import _build_scratch, thread_session_id

THREAD = "019b7c2e-4a10-7c11-8d3e-5f6a7b8c9d01"


class Store:
    def __init__(self, rows: list[dict] | None = None, delay: float = 0.0, boom: bool = False) -> None:
        self.rows, self.delay, self.boom, self.closed = rows or [], delay, boom, False
        self.release = threading.Event()  # a hung engine waits on this, up to its delay; a test sets it so no thread outlives the test

    def flagged_entries(self) -> list[dict]:
        if self.boom:
            raise RuntimeError("engine down")
        self.release.wait(self.delay)
        return self.rows

    def close(self) -> None:
        self.closed = True


def _written() -> tuple[list, Any]:
    seen: list = []

    def write(rows: list[dict]) -> int:
        seen.extend(rows)
        return len(rows)

    return seen, write


def test_the_session_is_the_one_the_server_derives_from_the_thread_id() -> None:
    opened: list[str] = []
    seen, write = _written()
    result = end.flush(THREAD, open_store=lambda sid: opened.append(sid) or Store([{"id": 1}]), write=write)
    assert opened == [thread_session_id(THREAD)]
    assert (result.pending, result.flushed, result.outcome) == (1, 1, "flushed") and seen == [{"id": 1}]


def test_nothing_flagged_writes_nothing_and_closes_the_store() -> None:
    store = Store([])
    seen, write = _written()
    result = end.flush(THREAD, open_store=lambda sid: store, write=write)
    assert result.outcome == "nothing flagged" and seen == [] and store.closed


def test_a_slow_engine_is_abandoned_at_the_deadline() -> None:
    started = time.monotonic()
    hung = Store([{"id": 1}], delay=5.0)
    result = end.flush(THREAD, open_store=lambda sid: hung, write=lambda rows: len(rows), deadline=0.3)
    hung.release.set()
    assert time.monotonic() - started < 1.5
    assert result.outcome == "deadline" and result.flushed == 0


@pytest.mark.parametrize("failing", ["open", "read", "write"])
def test_every_failure_is_an_outcome_not_an_exception(failing: str) -> None:
    def open_store(sid: str) -> Store:
        if failing == "open":
            raise RuntimeError("no token")
        return Store([{"id": 1}], boom=failing == "read")

    def write(rows: list[dict]) -> int:
        raise RuntimeError("t2 down")

    result = end.flush(THREAD, open_store=open_store, write=write)
    assert result.outcome.startswith("failed: ") and result.flushed == 0


@pytest.mark.parametrize("bad", [None, "", 3, "../x", "a b", "x" * 300, "short"])
def test_a_payload_without_a_usable_thread_id_does_nothing(bad: object) -> None:
    opened: list[str] = []
    result = end.run({"session_id": bad, "hook_event_name": "SessionEnd"}, open_store=lambda sid: opened.append(sid) or Store(),
                     write=lambda rows: 0)
    assert result.stdout is None and opened == []


def test_run_prints_nothing_even_when_it_flushed() -> None:
    seen, write = _written()
    result = end.run({"session_id": THREAD}, open_store=lambda sid: Store([{"id": 2}]), write=write)
    assert result.stdout is None and seen == [{"id": 2}]


def test_session_end_keeps_no_state_on_disk(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """RDR-268: SessionEnd is stateless; the flush leaves nothing under the config dir or the home dir."""
    monkeypatch.setenv("NEXUS_CONFIG_DIR", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))
    seen, write = _written()
    store = Store([{"id": 3}])
    result = end.run({"session_id": THREAD, "hook_event_name": "SessionEnd"}, open_store=lambda sid: store, write=write)
    assert result.stdout is None and seen == [{"id": 3}] and store.closed
    assert [p for p in tmp_path.rglob("*") if p.is_file()] == []


def test_the_default_deadline_fits_inside_codexs_cap() -> None:
    assert 0 < end.FLUSH_DEADLINE_S <= 2.0, "SessionEnd is clamped to 3 s, and the interpreter start and the import come first"


# --- the real engine ---------------------------------------------------------------------------------------------------------


#: The tests of this file that need an engine and skip when the run provisions none (``NX_TEST_T2_SUBSTRATE=none``). A run that
#: expects an engine (``NX_T2_SUBSTRATE_EXPECTED``) fails instead of skipping, and the count is checked below, so a second
#: engine-backed test cannot join the skips unannounced.
ENGINE_SKIP_BUDGET = 1


def _engine_gate() -> None:
    if os.environ.get("NX_TEST_T2_SUBSTRATE") == "none":
        if os.environ.get("NX_T2_SUBSTRATE_EXPECTED"):
            pytest.fail("NX_T2_SUBSTRATE_EXPECTED is set but this run provisions no engine (NX_TEST_T2_SUBSTRATE=none)")
        pytest.skip("this run provisions no engine (NX_TEST_T2_SUBSTRATE=none); the flush needs one")


def test_the_engine_backed_tests_are_the_declared_skips() -> None:
    import ast  # noqa: PLC0415 -- one test's tool

    tree = ast.parse(Path(__file__).read_text(encoding="utf-8"))
    marked = [n.name for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)
              and any("t2_tenant" in ast.unparse(d) for d in n.decorator_list)]
    assert len(marked) == ENGINE_SKIP_BUDGET, marked


@pytest.mark.t2_tenant
def test_flagged_rows_of_the_thread_session_reach_t2_through_the_default_path() -> None:
    """No injection: the hook mints its own token for the derived session, lists the flagged rows and writes them."""
    _engine_gate()
    thread = f"019b7c2e-{uuid.uuid4().hex[:4]}-7c11-8d3e-{uuid.uuid4().hex[:12]}"
    title = f"codex-end-{uuid.uuid4().hex[:8]}"
    seeded = _build_scratch(thread_session_id(thread))
    try:
        seeded.put("flushed by the codex session-end hook", persist=True, flush_project="nexus_test_codex_end", flush_title=title)
    finally:
        seeded.close()
    result = end.flush(thread, deadline=20.0)
    assert (result.pending, result.flushed, result.outcome) == (1, 1, "flushed"), result
    got = mcp_infra.t2_index_write(lambda db: db.memory.get(project="nexus_test_codex_end", title=title))
    assert got is not None and got["content"] == "flushed by the codex session-end hook"
