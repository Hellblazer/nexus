# SPDX-License-Identifier: AGPL-3.0-or-later
"""UserPromptSubmit ``board-needs`` (nexus-xmqr2): a session whose threads-board entry still carries a ``needs_sam:`` line
is reminded, on a real user prompt, to clear a line that names no open ask (free text, or a pointer to an ask that is answered or gone).
A pointer to an open ask gets no reminder: the ask list already carries it.

Pure: the T2 search is handed in, as in ``tests/test_console_threads_due.py``. The settings are the real helper reading a real
``conexus.json`` under a tmp account home (the ``src_user_settings`` fixture)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from nexus.hooks import board_needs
from nexus.console.threads import answer_title, parse_session
from nexus.hooks.board_needs import REMINDER, needs_reminder, run
from tests._child_encoding import PYTHON_CHILD_ENCODING
from tests._hook_wiring import HOOKS_JSON, REPO_ROOT

SID = "f1b056f7-28cb-4c4e-8a76-cbcf9a50a212"
IDENT = "i12"
NO_TITLE = lambda _t: None  # noqa: E731 -- a seam stand-in: no entry by title

ENTRY = f"""identity: {IDENT}
## Cloud dry-run
ref: nexus-6pfgb.43
state: waiting
needs_sam: say go once the dry-run counts are back
## Port choice
needs_sam: ask pick-port
ask: pick-port
asked: 2026-11-18T08:00Z
question: Which port?
context: Two are free.
option: 8080
option: 8081
reversible: yes
blocking: no
## Quiet
needs_sam: none
"""


def _search(entry: str):
    calls: list[str] = []

    def search(q: str):
        calls.append(q)
        return [{"title": "marlowe", "content": entry}]

    return search, calls


SENT = json.dumps({"status": "sent"})


def _ask_title(entry: str = ENTRY) -> str:
    return answer_title(next(a for t in parse_session("marlowe", entry).threads for a in t.asks))


def _reminder(entry: str = ENTRY, record=None) -> str:
    search, _ = _search(entry)
    return needs_reminder(SID, search=search, by_title=NO_TITLE, name="", identity=IDENT, record=record)


def test_a_free_text_line_gets_one_reminder_naming_the_thread_the_text_and_why() -> None:
    text = _reminder()
    assert "\n" not in text
    assert "Cloud dry-run: say go once the dry-run counts are back (free text)" in text
    assert "(marlowe)" in text
    assert "mcp__plugin_conexus_nexus__memory_put replaces the whole entry" in text
    assert "change only those lines to needs_sam: none" in text
    assert "put the decision in an ask: block" in text and "needs_sam: ask <id>" in text
    assert text.index("mcp__plugin_conexus_nexus__memory_get") < text.index("mcp__plugin_conexus_nexus__memory_put")


def test_one_unreadable_answer_record_keeps_the_free_text_and_reads_that_ask_as_open() -> None:
    two = ENTRY.replace("## Quiet", "## Other\nneeds_sam: ask other\nask: other\nasked: 2026-11-18T08:00Z\nquestion: Q?\ncontext: c\noption: a\noption: b\nreversible: yes\nblocking: no\n## Quiet")
    seen: list[str] = []

    def record(title: str):
        seen.append(title)
        raise RuntimeError("engine hiccup")

    text = _reminder(two, record=record)
    assert len(seen) == 2, "both pointers were tried; neither failure stopped the other"
    assert "Cloud dry-run: say go once the dry-run counts are back (free text)" in text
    assert "Port choice" not in text and "Other" not in text, "an ask whose record cannot be read is not flagged as stale"


def test_a_pointer_to_an_open_ask_gets_no_reminder_and_the_other_lines_still_do() -> None:
    reads: list[str] = []

    def record(title: str):
        reads.append(title)

    text = _reminder(record=record)
    assert reads == [_ask_title()], "the answer record is read once, for the ask the line names"
    assert "Port choice" not in text and "Cloud dry-run: say go" in text
    only = f"identity: {IDENT}\n## Port choice" + ENTRY.split("## Port choice")[1].split("## Quiet")[0]
    assert _reminder(only, record=lambda _t: None) == "", "a lone pointer to an open ask prints nothing, on every prompt"


def test_a_pointer_to_an_answered_ask_gets_the_reminder() -> None:
    only = f"identity: {IDENT}\n## Port choice" + ENTRY.split("## Port choice")[1].split("## Quiet")[0]
    text = _reminder(only, record=lambda t: {"title": t, "content": SENT})
    assert "Port choice: ask pick-port (that ask is answered)" in text


def test_a_pointer_to_a_gone_ask_gets_the_reminder() -> None:
    gone = f"identity: {IDENT}\n## T\nneeds_sam: ask nowhere\n"
    assert "T: ask nowhere (names no ask this thread holds)" in _reminder(gone)


def test_no_identity_means_no_engine_client_and_no_read(monkeypatch: pytest.MonkeyPatch) -> None:
    """The identity is resolved first: a user with no token binding (or no engine) builds no client, so nothing is
    resolved, read or logged per prompt."""
    built: list[str] = []
    monkeypatch.setattr(board_needs, "_engine", lambda: built.append("engine") or (None, None, None))
    monkeypatch.setattr("nexus.identity.board.identity_for_session", lambda _sid: "")
    monkeypatch.setattr("nexus._hook_runtime._io.configure_hook_logging", lambda: None)
    assert needs_reminder(SID, name="") == ""
    assert run(_prompt()).stdout is None
    assert built == []


def test_an_identity_with_no_board_entry_builds_the_client_and_reads_once(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []
    monkeypatch.setattr(board_needs, "_engine", lambda: (lambda q: calls.append(q) or [], NO_TITLE, lambda _t: None))
    monkeypatch.setattr("nexus.identity.board.identity_for_session", lambda _sid: IDENT)
    monkeypatch.setattr("nexus._hook_runtime._io.configure_hook_logging", lambda: None)
    assert needs_reminder(SID, name="") == "" and calls == [f"identity: {IDENT}"]


def test_a_hold_or_prose_that_mentions_the_user_is_not_a_line() -> None:
    entry = f"identity: {IDENT}\n## Hold\nwaiting_on: sam\nneeds_sam: none\n## Prose\nstate: Sam should look at it\n"
    assert _reminder(entry) == ""


@pytest.mark.parametrize("empty", ["none", "None", "no", "n/a", "-", ""])
def test_an_empty_value_is_not_a_need(empty: str) -> None:
    entry = f"identity: {IDENT}\n## Quiet\nstate: working\nneeds_sam: {empty}\n"
    assert _reminder(entry) == ""


def test_an_entry_with_no_threads_or_no_needs_prints_nothing() -> None:
    assert _reminder(f"identity: {IDENT}\n## Quiet\nstate: working\n") == ""
    assert _reminder(f"identity: {IDENT}\n") == ""


def test_the_entry_is_found_by_the_identity_line_and_an_entry_of_another_identity_is_not_ours() -> None:
    search, calls = _search(ENTRY)
    needs_reminder(SID, search=search, by_title=NO_TITLE, name="", identity=IDENT)
    assert calls == [f"identity: {IDENT}"]
    assert needs_reminder(SID, search=search, by_title=NO_TITLE, name="", identity="i99") == ""
    assert needs_reminder(SID, search=search, by_title=NO_TITLE, name="", identity="") == ""
    assert needs_reminder("", search=search, by_title=NO_TITLE, name="", identity=IDENT) == ""


def test_many_threads_are_named_up_to_three_and_counted() -> None:
    many = f"identity: {IDENT}\n" + "".join(f"## T{i}\nneeds_sam: decide {i}\n" for i in range(5))
    text = _reminder(many)
    assert "T0: decide 0" in text and "T2: decide 2" in text and "T3" not in text
    assert "and 2 more" in text


def test_a_long_line_is_cut() -> None:
    text = _reminder(f"identity: {IDENT}\n## T\nneeds_sam: {'x' * 5000}\n")
    assert len(text) < 800


def test_a_failing_search_or_a_hung_engine_prints_nothing_within_the_budget() -> None:
    def boom(_q: str):
        raise RuntimeError("engine down")

    assert needs_reminder(SID, search=boom, by_title=NO_TITLE, name="", identity=IDENT) == ""
    release = threading.Event()

    def hang(_q: str):
        release.wait(30)
        return []

    t0 = time.monotonic()
    try:
        assert needs_reminder(SID, search=hang, by_title=NO_TITLE, name="", identity=IDENT, budget_s=0.5) == ""
        assert time.monotonic() - t0 < 2.0
    finally:
        release.set()


# --- run(): the envelope, the user-prompt gate and the setting ---------------------------------------------------------------


@pytest.fixture
def board(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The session's board entry is ENTRY, found through the injected search; returns the queries made."""
    search, calls = _search(ENTRY)
    monkeypatch.setattr(board_needs, "_engine", lambda: (search, NO_TITLE, lambda _t: None))
    monkeypatch.setattr("nexus.identity.board.identity_for_session", lambda _sid: IDENT)
    monkeypatch.setattr(board_needs, "session_name", lambda _sid: "")
    monkeypatch.setattr("nexus._hook_runtime._io.configure_hook_logging", lambda: None)
    return calls


def _prompt(**extra: object) -> dict:
    return {"hook_event_name": "UserPromptSubmit", "session_id": SID, "prompt": "go ahead", **extra}


def test_a_real_user_prompt_gets_the_reminder_as_additional_context(board: list[str]) -> None:
    result = run(_prompt())
    envelope = json.loads(result.stdout or "")
    assert envelope["hookSpecificOutput"]["hookEventName"] == "UserPromptSubmit"
    assert envelope["hookSpecificOutput"]["additionalContext"] == REMINDER.format(
        entry="marlowe",
        items="Cloud dry-run: say go once the dry-run counts are back (free text)",
    )
    assert board == [f"identity: {IDENT}"]


# Peer and task-notification turns fire no UserPromptSubmit (~/.local/bin/claude-tmux-state header: "a turn begun by a peer
# message or a task notification fires no UserPromptSubmit"); channel turns do, and every channel entry in the transcripts
# (1146 of 1146) starts "<channel", so that prefix is the guard that matters. The task-notification, system-reminder and
# "Another Claude session sent a message" rows are a hedge: no payload of those turns was captured.
@pytest.mark.parametrize("payload", [
    {"hook_event_name": "UserPromptSubmit", "session_id": SID, "prompt": ""},
    {"hook_event_name": "UserPromptSubmit", "session_id": SID, "prompt": "   "},
    {"hook_event_name": "UserPromptSubmit", "session_id": SID},
    {"hook_event_name": "UserPromptSubmit", "session_id": SID, "prompt": "<task-notification>done</task-notification>"},
    {"hook_event_name": "UserPromptSubmit", "session_id": SID, "prompt": '<channel source="x">hi</channel>'},
    {"hook_event_name": "UserPromptSubmit", "session_id": SID, "prompt": "Another Claude session sent a message: go"},
    {"hook_event_name": "Stop", "session_id": SID, "prompt": "go ahead"},
    {"hook_event_name": "UserPromptSubmit", "prompt": "go ahead"},
    {"hook_event_name": "UserPromptSubmit", "session_id": SID, "prompt": 7},
])
def test_only_a_real_user_prompt_with_a_session_reads_the_board(board: list[str], payload: dict) -> None:
    assert run(payload).stdout is None
    assert board == []


@pytest.mark.parametrize("payload", [None, [], "x", 3])
def test_a_payload_that_is_not_an_object_prints_nothing(board: list[str], payload: object) -> None:
    assert run(payload).stdout is None  # type: ignore[arg-type]
    assert board == []


def test_the_user_setting_turns_the_reminder_off_and_reads_no_board(board: list[str], src_user_settings) -> None:
    src_user_settings(board_reminder=False)
    assert run(_prompt()).stdout is None
    assert board == []


def test_the_reminder_is_on_for_an_account_with_no_settings_file(board: list[str], src_user_settings) -> None:
    src_user_settings()
    assert run(_prompt()).stdout is not None


def test_a_project_cannot_turn_the_reminder_off(board: list[str], project_settings_repo) -> None:
    """A user key: a tracked project file that says ``board_reminder: false`` is reported and ignored."""
    repo = project_settings_repo(board_reminder=False)
    assert run(_prompt(cwd=str(repo))).stdout is not None


def test_a_session_with_no_board_entry_prints_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(board_needs, "_engine", lambda: (lambda _q: [], NO_TITLE, lambda _t: None))
    monkeypatch.setattr("nexus.identity.board.identity_for_session", lambda _sid: IDENT)
    monkeypatch.setattr(board_needs, "session_name", lambda _sid: "")
    monkeypatch.setattr("nexus._hook_runtime._io.configure_hook_logging", lambda: None)
    assert run(_prompt()).stdout is None


def test_a_helper_that_cannot_import_leaves_the_reminder_on(board: list[str]) -> None:
    from tests._audience_fixtures import broken_audience_import  # noqa: PLC0415

    with broken_audience_import(board_needs) as reloaded:
        assert reloaded._board_reminder_enabled() is True


def test_a_crash_inside_the_verb_prints_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(_sid: str) -> str:
        raise RuntimeError("anything")

    monkeypatch.setattr(board_needs, "needs_reminder", boom)
    assert run(_prompt()).stdout is None


# --- the real wiring -----------------------------------------------------------------------------------------------------------


class _FakeStore:
    """Stands in for HttpMemoryStore with the keyword shape the hook calls; the signature test below keeps the two from drifting."""

    made: list[dict] = []

    def __init__(self, *, timeout: float) -> None:
        _FakeStore.made.append({"timeout": timeout})

    def search(self, query, project=None, access="track", *, timeout=None, retry_read_timeout=True):
        _FakeStore.made.append({"search": (query, project, access, timeout, retry_read_timeout)})
        return [{"title": "marlowe", "content": ENTRY}]

    def get(self, project=None, title=None, id=None, *, timeout=None, retry_read_timeout=True):
        _FakeStore.made.append({"get": (project, title, timeout, retry_read_timeout)})
        return {"title": title, "content": SENT} if project == "asks" else None


def test_the_real_wiring_builds_the_store_and_does_one_silent_read_of_threads(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import nexus.db.t2.http_memory_store as hms  # noqa: PLC0415
    from nexus._hook_runtime import _io  # noqa: PLC0415

    monkeypatch.setattr(hms, "HttpMemoryStore", _FakeStore)
    monkeypatch.setattr(_io, "configure_hook_logging", lambda: None)
    monkeypatch.setenv("NX_BOARD_NEEDS_TIMEOUT_S", "1.25")
    _FakeStore.made = []
    text = needs_reminder(SID, name="", identity=IDENT)
    assert text.startswith("Your threads board entry (marlowe)") and "Port choice: ask pick-port (that ask is answered)" in text
    assert _FakeStore.made == [
        {"timeout": 1.25},
        {"search": (f"identity: {IDENT}", "threads", "silent", 1.25, False)},
        {"get": ("asks", _ask_title(), 1.25, False)},
    ]
    assert capsys.readouterr().out == ""


def test_the_calls_match_the_real_store_signatures() -> None:
    import inspect  # noqa: PLC0415

    from nexus.db.t2.http_memory_store import HttpMemoryStore  # noqa: PLC0415

    inspect.signature(HttpMemoryStore.__init__).bind(None, timeout=2.0)
    inspect.signature(HttpMemoryStore.search).bind(None, SID, project="threads", access="silent", timeout=2.0, retry_read_timeout=False)
    inspect.signature(HttpMemoryStore.get).bind(None, project="threads", title="marlowe", timeout=2.0, retry_read_timeout=False)


def test_the_verb_is_registered_and_wired_once_on_user_prompt_submit_through_the_shim() -> None:
    from nexus._hook_runtime.entry import VERB_TABLE  # noqa: PLC0415

    assert VERB_TABLE["board-needs"] == "nexus.hooks.board_needs"
    groups = json.loads(HOOKS_JSON.read_text(encoding="utf-8"))["hooks"]["UserPromptSubmit"]
    wired = [h for g in groups for h in g["hooks"] if "board-needs" in h.get("args", [])]
    assert len(wired) == 1 and wired[0]["type"] == "command"
    assert wired[0]["args"][-2].endswith("hooks/scripts/nx_hook_shim.py")
    everything = json.loads(HOOKS_JSON.read_text(encoding="utf-8"))["hooks"]
    assert all("board-needs" not in h.get("args", []) for event, gs in everything.items()
               if event != "UserPromptSubmit" for g in gs for h in g["hooks"])


def test_the_real_dispatch_with_no_board_prints_nothing_and_exits_zero(tmp_path: Path) -> None:
    proc = subprocess.run(
        [sys.executable, "-m", "nexus._hook_runtime.entry", "board-needs"],
        input=json.dumps(_prompt(session_id="no-such-session-xmqr2")),
        capture_output=True, text=True, encoding=PYTHON_CHILD_ENCODING, timeout=60, check=False,
        env={**os.environ, "PYTHONPATH": str(REPO_ROOT / "src"), "NEXUS_CONFIG_DIR": str(tmp_path), "NX_BOARD_NEEDS_BUDGET_S": "1"},
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == ""


def test_the_module_pulls_nothing_heavy_at_import() -> None:
    probe = (
        "import sys, nexus.hooks.board_needs\n"
        "print(','.join(m for m in ('click', 'httpx', 'nexus.session', 'nexus.cli') if m in sys.modules))"
    )
    proc = subprocess.run(
        [sys.executable, "-c", probe], capture_output=True, text=True, encoding=PYTHON_CHILD_ENCODING,
        env={**os.environ, "PYTHONPATH": str(REPO_ROOT / "src")}, check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == ""
