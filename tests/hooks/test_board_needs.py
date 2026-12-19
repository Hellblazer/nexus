# SPDX-License-Identifier: AGPL-3.0-or-later
"""The board reminder's decision and wording (nexus-xmqr2): a session whose threads-board entry still carries a ``needs_sam:`` line
is reminded, on a real user prompt, to clear a line that names no open ask (free text, or a pointer to an ask that is answered or gone).
A pointer to an open ask gets no reminder: the ask list already carries it.

Pure: the T2 search and the answer-record read are handed in, as in ``tests/test_console_threads_due.py``; the plugin's mailbox
drain supplies its own stdlib reads (``tests/hooks/test_mailbox_drain_board.py`` runs the real script against a mock engine)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import importlib.util
from pathlib import Path

import pytest

from nexus.console.threads import answer_title, parse_session
from nexus.hooks import board_needs
from nexus.hooks.board_needs import REMINDER, reminder_from_rows
from tests._child_encoding import PYTHON_CHILD_ENCODING
from tests._hook_wiring import HOOKS_JSON, REPO_ROOT

SID = "f1b056f7-28cb-4c4e-8a76-cbcf9a50a212"
IDENT = "i12"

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


def _prompt(**extra: object) -> dict:
    return {"hook_event_name": "UserPromptSubmit", "session_id": SID, "prompt": "go ahead", **extra}


def _reminder(entry: str = ENTRY, record=None) -> str:
    search, _ = _search(entry)
    return reminder_from_rows(_prompt(), identity=IDENT, search=search, record=record)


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


def test_the_entry_is_found_by_the_identity_line_alone_and_an_entry_of_another_identity_is_not_ours() -> None:
    search, calls = _search(ENTRY)
    assert reminder_from_rows(_prompt(), identity=IDENT, search=search).startswith("Your threads board entry (marlowe)")
    assert calls == [f"identity: {IDENT}"], "one search by the identity line, and no read by the session's name"
    assert reminder_from_rows(_prompt(), identity="i99", search=search) == ""
    assert reminder_from_rows(_prompt(), identity="", search=search) == ""


def test_many_threads_are_named_up_to_three_and_counted() -> None:
    many = f"identity: {IDENT}\n" + "".join(f"## T{i}\nneeds_sam: decide {i}\n" for i in range(5))
    text = _reminder(many)
    assert "T0: decide 0" in text and "T2: decide 2" in text and "T3" not in text
    assert "and 2 more" in text


def test_a_long_line_is_cut() -> None:
    text = _reminder(f"identity: {IDENT}\n## T\nneeds_sam: {'x' * 5000}\n")
    assert len(text) < 800


# --- the user-prompt gate ----------------------------------------------------------------------------------------------------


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
    {"hook_event_name": "UserPromptSubmit", "session_id": SID, "prompt": 7},
])
def test_only_a_real_user_prompt_reads_the_board(payload: dict) -> None:
    search, calls = _search(ENTRY)
    assert reminder_from_rows(payload, identity=IDENT, search=search) == ""
    assert calls == []


@pytest.mark.parametrize("payload", [None, [], "x", 3])
def test_a_payload_that_is_not_an_object_gives_nothing(payload: object) -> None:
    search, calls = _search(ENTRY)
    assert reminder_from_rows(payload, identity=IDENT, search=search) == ""
    assert calls == []


def test_a_real_user_prompt_gets_the_reminder_text() -> None:
    search, calls = _search(ENTRY)
    assert reminder_from_rows(_prompt(), identity=IDENT, search=search) == REMINDER.format(
        entry="marlowe",
        items="Cloud dry-run: say go once the dry-run counts are back (free text)",
    )
    assert calls == [f"identity: {IDENT}"]


def test_a_session_with_no_board_entry_prints_nothing() -> None:
    assert reminder_from_rows(_prompt(), identity=IDENT, search=lambda _q: []) == ""


def _board_reminder_module():
    path = REPO_ROOT / "conexus" / "hooks" / "scripts" / "_board_reminder.py"
    spec = importlib.util.spec_from_file_location("_board_reminder_under_test", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_plugin_threads_stdlib_prompt_gate_is_the_one_in_this_module() -> None:
    """The thread gates on a prompt before it imports ``nexus``, so it carries a copy of the gate; the two must agree."""
    plugin = _board_reminder_module()
    assert plugin._NOT_A_USER_PROMPT == board_needs._NOT_A_USER_PROMPT
    payloads = [
        None, [], "x", 3, {}, {"prompt": ""}, {"prompt": "   "}, {"prompt": 7}, {"prompt": "go ahead"}, {"hook_event_name": "Stop", "prompt": "go"},
        {"hook_event_name": "UserPromptSubmit", "prompt": "go"}, {"prompt": "  <channel source=x>hi"},
        *({"prompt": f"{prefix} rest"} for prefix in board_needs._NOT_A_USER_PROMPT),
        *({"hook_event_name": "UserPromptSubmit", "prompt": f"\n{prefix}"} for prefix in board_needs._NOT_A_USER_PROMPT),
    ]
    assert [plugin._is_user_prompt(p) for p in payloads] == [board_needs._is_user_prompt(p) for p in payloads]
    assert any(board_needs._is_user_prompt(p) for p in payloads) and not all(board_needs._is_user_prompt(p) for p in payloads)


def test_no_verb_and_no_hook_entry_of_its_own_remain() -> None:
    """The reminder rides the mailbox drain: there is no ``board-needs`` verb and no hooks.json entry for it."""
    from nexus._hook_runtime.entry import VERB_TABLE  # noqa: PLC0415

    assert "board-needs" not in VERB_TABLE
    assert "board-needs" not in HOOKS_JSON.read_text(encoding="utf-8")


def test_the_module_pulls_nothing_heavy_at_import() -> None:
    probe = (
        "import sys, nexus.hooks.board_needs\n"
        "print(','.join(m for m in ('click', 'httpx', 'structlog', 'rich', 'nexus.session', 'nexus.cli') if m in sys.modules))"
    )
    proc = subprocess.run(
        [sys.executable, "-c", probe], capture_output=True, text=True, encoding=PYTHON_CHILD_ENCODING,
        env={**os.environ, "PYTHONPATH": str(REPO_ROOT / "src")}, check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == ""


# --- reminder_from_rows(): the pure half the plugin's drain calls with its own reads --------------------------------------------


def test_reminder_from_rows_reads_the_answer_record_only_for_a_pointed_ask() -> None:
    search, _ = _search(ENTRY)
    asked: list[str] = []

    def record(title: str):
        asked.append(title)
        return {"title": title, "content": SENT}

    text = reminder_from_rows(_prompt(), identity=IDENT, search=search, record=record)
    assert asked == [_ask_title()] and "Port choice: ask pick-port (that ask is answered)" in text


@pytest.mark.parametrize("payload", [{"prompt": ""}, {"prompt": "<channel source=x>hi"}, {"hook_event_name": "Stop", "prompt": "go"}])
def test_reminder_from_rows_makes_no_read_for_a_session_with_no_identity(payload: dict) -> None:
    def never(_q: str):
        raise AssertionError("a read was made")

    assert reminder_from_rows(payload, identity=IDENT, search=never) == ""
    assert reminder_from_rows(_prompt(), identity="", search=never) == ""
