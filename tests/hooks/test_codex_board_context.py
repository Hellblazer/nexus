# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: plugin
# guards: nexus-c6t9v.2.11; src/nexus/hooks/codex_binding.py, src/nexus/hooks/codex_session_start.py, src/nexus/hooks/codex_checkpoint.py
# class: U
"""The Codex SessionStart loads the thread's threads-board entry, and its state is scoped by thread and binding generation.

RDR-268 Step 7: a resumed or compacted thread needs "the current project instructions and the threads-board entry for its work"
(Gap 1). The project instructions are Codex's own AGENTS.md load (a hook adds nothing to them); the board entry is read here, from
the identity the engine indexes under the thread's session id. The read fails open and has a short deadline: a hung engine costs
a start :data:`codex_binding.STATE_DEADLINE_S`, never more, and never the guidance.
"""
from __future__ import annotations

import json
import socket
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from nexus.hooks import codex_binding as cb
from nexus.hooks import codex_checkpoint as cp
from nexus.hooks import codex_session_start as start
from nexus.identity.bind_client import IdentityApiError, IdentityClient
from nexus.identity.thread_session import thread_session_id

THREAD = "019b7c2e-4a10-7c11-8d3e-5f6a7b8c9d01"
FORK = "019b7c2e-4a10-7c11-8d3e-5f6a7b8c9d02"
NOW = datetime(2026, 12, 15, 13, 0, 0, tzinfo=timezone.utc)
ENTRY = "identity: i7\n\n## Codex parity hooks\nref: nexus-c6t9v.2.11\nstate: in review\nwaiting_on: colophon\n"


class _RestoreClock(datetime):
    """The restore reads this clock: one minute after NOW, so a checkpoint written at NOW is never older than MAX_AGE."""

    @classmethod
    def now(cls, tz: Any = None) -> datetime:  # type: ignore[override]
        return NOW + timedelta(minutes=1)


@pytest.fixture(autouse=True)
def _fixed_restore_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    # The checkpoints are written at the fixed NOW; with the wall clock at restore they expired 7 days later (2026-12-22).
    monkeypatch.setattr(cp, "datetime", _RestoreClock)


class Engine:
    """The identity index and the threads board, as the two reads of the hook see them."""

    def __init__(self) -> None:
        self.generation = {thread_session_id(THREAD): ("i7", 2)}
        self.board = {"colophon-cx-hooks": ENTRY, "other": "identity: i9\nmentions i7 in a note\n"}
        self.calls: list[str] = []
        self.session_error: Exception | None = None
        self.search_block: threading.Event | None = None

    def identity_client(self, timeout: float) -> Any:
        engine = self

        class Client:
            def session(self, session_id: str) -> dict[str, Any]:
                engine.calls.append(f"session:{session_id}")
                if engine.session_error is not None:
                    raise engine.session_error
                if session_id not in engine.generation:
                    raise IdentityApiError(404, "not_found", "no such session")
                identity, generation = engine.generation[session_id]
                return {"identity": identity, "generation": generation, "current_generation": generation, "state": "live"}

            def close(self) -> None:
                return None

        return Client()

    def memory_store(self, timeout: float) -> Any:
        engine = self

        class Store:
            def search(self, query: str, project: str | None = None, access: str = "track", **_: Any) -> list[dict[str, Any]]:
                engine.calls.append(f"search:{project}:{query}")
                if engine.search_block is not None:
                    engine.search_block.wait(10)
                return [{"title": t, "content": c} for t, c in engine.board.items()]

        return Store()


@pytest.fixture
def engine(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Engine:
    fake = Engine()
    monkeypatch.setattr(cb, "identity_client", fake.identity_client)
    monkeypatch.setattr(cb, "memory_store", fake.memory_store)
    monkeypatch.setenv("NEXUS_CONFIG_DIR", str(tmp_path / "nx"))
    monkeypatch.delenv("PLUGIN_ROOT", raising=False)
    monkeypatch.delenv("CLAUDE_PLUGIN_ROOT", raising=False)
    return fake


def _text(payload: dict[str, Any]) -> str:
    return start.session_text(payload)


def _compact(thread: str = THREAD) -> dict[str, Any]:
    return {"session_id": thread, "source": "compact", "hook_event_name": "SessionStart"}


# --- the board entry -----------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("source", ["resume", "compact", "clear"])
def test_the_threads_board_entry_of_a_bound_thread_is_loaded(engine: Engine, source: str) -> None:
    text = _text({"session_id": THREAD, "source": source})
    assert "colophon-cx-hooks" in text and "state: in review" in text and "waiting_on: colophon" in text
    assert "mentions i7" not in text, "an entry that only names the identity is not the thread's entry"
    assert f"search:threads:identity: i7" in engine.calls


def test_a_new_thread_has_no_binding_and_makes_no_engine_read(engine: Engine) -> None:
    text = _text({"session_id": THREAD, "source": "startup"})
    assert engine.calls == [] and "could not be loaded" not in text and "Conexus session notes" in text


def test_a_fork_is_a_new_thread_and_reads_nothing_of_its_parents(engine: Engine, tmp_path: Path) -> None:
    cp.write({"session_id": THREAD, "trigger": "auto", "cwd": str(tmp_path)}, now=NOW, probe=lambda *_: None, binding=cb.Binding("bound", "i7", "2"))
    text = _text({"session_id": FORK, "source": "resume"})
    assert "colophon-cx-hooks" not in text and "state: in review" not in text
    assert "no threads-board entry" in text.lower()
    assert f"session:{thread_session_id(FORK)}" in engine.calls


def test_the_entry_is_cut_at_its_bound_with_a_marker(engine: Engine) -> None:
    engine.board = {"big": "identity: i7\n" + "x" * 20_000}
    text = _text({"session_id": THREAD, "source": "resume"})
    assert cb.BOARD_CUT_MARKER.strip() in text and text.count("x") < cb.BOARD_MAX_BYTES
    engine.board = {"fits": "identity: i7\n" + "y" * 500}
    assert cb.BOARD_CUT_MARKER.strip() not in _text({"session_id": THREAD, "source": "resume"})


def test_the_whole_session_text_stays_inside_the_session_bound(engine: Engine, tmp_path: Path) -> None:
    engine.board = {"big": "identity: i7\n" + "x" * 40_000}
    assert len(_text(_compact()).encode()) <= start.SESSION_CONTEXT_MAX_BYTES


def test_an_engine_error_loads_nothing_and_says_so(engine: Engine) -> None:
    engine.session_error = IdentityApiError(500, "boom", "engine down")
    text = _text({"session_id": THREAD, "source": "resume"})
    assert "could not be loaded" in text and "Conexus session notes" in text
    engine.session_error = RuntimeError("anything")
    assert "could not be loaded" in _text({"session_id": THREAD, "source": "resume"})


def test_a_hung_identity_read_costs_the_deadline_and_not_the_guidance(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A TCP server that accepts and never answers: the start returns inside the deadline with the notes and the failure said."""
    monkeypatch.setenv("NEXUS_CONFIG_DIR", str(tmp_path / "nx"))
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(8)
    held: list[socket.socket] = []
    stop = threading.Event()

    def accept() -> None:
        server.settimeout(0.2)
        while not stop.is_set():
            try:
                held.append(server.accept()[0])
            except OSError:
                continue

    threading.Thread(target=accept, daemon=True).start()
    url = f"http://127.0.0.1:{server.getsockname()[1]}"
    monkeypatch.setattr(cb, "identity_client", lambda timeout: IdentityClient(url, "token", timeout=60.0))  # no per-request bound
    began = time.monotonic()
    try:
        text = _text({"session_id": THREAD, "source": "resume"})
    finally:
        stop.set()
        server.close()
    took = time.monotonic() - began
    # RDR-268: a hung engine costs a start at most 1.5 s; the extra 1.0 s is scheduling slack. A literal, so a longer deadline fails.
    assert took < 2.5, took
    assert "could not be loaded" in text and "Conexus session notes" in text


def test_a_hung_board_search_keeps_the_binding_and_the_rest(engine: Engine, tmp_path: Path) -> None:
    engine.search_block = threading.Event()
    began = time.monotonic()
    try:
        text = _text(_compact())
    finally:
        engine.search_block.set()
    # RDR-268: at most 1.5 s; the extra 1.0 s is scheduling slack. A literal, so a longer deadline fails.
    assert time.monotonic() - began < 2.5
    assert "could not be loaded" in text and "Conexus session notes" in text


# --- the binding generation ------------------------------------------------------------------------------------------------------


def test_a_checkpoint_is_served_to_the_generation_it_was_written_for(engine: Engine, tmp_path: Path) -> None:
    path = cp.write({"session_id": THREAD, "trigger": "auto", "cwd": str(tmp_path)}, now=NOW, probe=lambda *_: "x\n")
    assert path is not None and ".g2." in path.name, path.name
    assert "Checkpoint written" in _text(_compact())


def test_a_checkpoint_of_an_older_generation_is_not_served(engine: Engine, tmp_path: Path) -> None:
    path = cp.write({"session_id": THREAD, "trigger": "auto", "cwd": str(tmp_path)}, now=NOW, probe=lambda *_: "x\n")
    engine.generation[thread_session_id(THREAD)] = ("i7", 3)  # another process took the identity
    stale = _text(_compact())
    assert path is not None and path.exists(), "the file is still there: the generation, not its absence, kept it back"
    assert "Checkpoint written" not in stale and "No checkpoint was found" in stale


def test_a_write_under_a_new_generation_removes_the_stale_one(engine: Engine, tmp_path: Path) -> None:
    first = cp.write({"session_id": THREAD, "trigger": "auto", "cwd": str(tmp_path)}, now=NOW, probe=lambda *_: "x\n")
    engine.generation[thread_session_id(THREAD)] = ("i7", 3)
    second = cp.write({"session_id": THREAD, "trigger": "auto", "cwd": str(tmp_path)}, now=NOW, probe=lambda *_: "x\n")
    assert first is not None and second is not None and first != second
    assert not first.exists() and second.exists()


def test_a_checkpoint_of_a_thread_with_no_binding_is_keyed_none_and_restores(engine: Engine, tmp_path: Path) -> None:
    del engine.generation[thread_session_id(THREAD)]
    path = cp.write({"session_id": THREAD, "trigger": "auto", "cwd": str(tmp_path)}, now=NOW, probe=lambda *_: "x\n")
    assert path is not None and ".gnone." in path.name
    assert "Checkpoint written" in _text(_compact())


def test_when_the_engine_cannot_be_asked_at_restore_the_newest_checkpoint_is_served_with_a_note(engine: Engine, tmp_path: Path) -> None:
    cp.write({"session_id": THREAD, "trigger": "auto", "cwd": str(tmp_path)}, now=NOW, probe=lambda *_: "x\n")
    engine.session_error = IdentityApiError(500, "boom", "engine down")
    text = _text(_compact())
    assert "Checkpoint written" in text and "generation could not be checked" in text


def test_each_generation_has_its_own_injected_stamp(engine: Engine, tmp_path: Path) -> None:
    cp.write({"session_id": THREAD, "trigger": "auto", "cwd": str(tmp_path)}, now=NOW, probe=lambda *_: "x\n")
    assert "Checkpoint written" in _text(_compact())
    assert "Checkpoint written" not in _text(_compact()), "restored once"


# --- the json the hook emits ------------------------------------------------------------------------------------------------------


def test_the_response_through_run_is_one_additional_context(engine: Engine) -> None:
    out = start.run({"session_id": THREAD, "source": "resume"})
    body = json.loads(out.stdout)["hookSpecificOutput"]
    assert body["hookEventName"] == "SessionStart" and "state: in review" in body["additionalContext"]
