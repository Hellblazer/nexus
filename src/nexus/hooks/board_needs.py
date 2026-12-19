# SPDX-License-Identifier: AGPL-3.0-or-later
"""The board reminder: tell a session that its threads-board entry still carries a ``needs_sam:`` line (nexus-xmqr2).

It rides the plugin's mailbox-drain hook (``conexus/hooks/scripts/_board_reminder.py``, the drain's board thread), which imports
this module and calls :func:`reminder_from_rows` with its own stdlib reads; there is no hook entry or ``nx-hook`` verb of its
own and no engine client here. This module imports no engine client, no structlog and no httpx, and a test pins that.

A ``needs_sam:`` line is meant to name an open ask (``needs_sam: ask <id>``): the ask list already carries that. Any other
line is free text that only the session that wrote it clears. When the user answers in chat, or a peer relays the answer,
nothing touches the board, so such a line stays and the session shows as waiting on the user long after the answer. This
reminder is one line of context for a real user prompt when the session's own entry has a line that names no open ask. It names
the thread, the text and why the line is stale, and says what to do: clear the line, and for free text that is still a
decision put it in an ask block.

The entry is found by the identity search alone: every ``threads`` entry whose ``identity:`` line names the identity the
session's id is bound to. The SessionStart due section (:mod:`nexus.hooks.board_due`) also falls back to the entry titled with
the session's name; this reminder does not, because the drain has no session name and one lookup is all it spends. A session
with no board entry, or none that carries a ``needs_sam:`` line, prints nothing,
as does a prompt that is not a user's (an empty one, a task notification, a channel message).

What counts as a line is the parser's (:attr:`nexus.console.threads.Thread.needs_lines`): ``none``, ``no``, ``n/a``, ``-``
and an empty value are not a need. The reminder fires on a line that names no open ask, and on nothing else: free text, a
pointer to an ask the thread no longer holds (gone), and a pointer to an ask whose answer record is ``sent`` (answered). An
open ask (on the board, no ``sent`` record, read the way ``nx ask list`` reads it) gets no reminder, so a blocking ask that
stays open for days costs nothing per prompt.

What this does not cover, on purpose: the hook fires only on a prompt the user types into this session. An answer a peer
session relays, or one the user types into a different session, never reaches it; that answer reaches the board only when
the relaying session runs ``nx ask answer`` on the asker's ask, which closes it. A free-text line has no such path.

Prompt gate. The tmux state hook (``claude-tmux-state``, its header) records that "a turn begun by a peer message or a
task notification fires no UserPromptSubmit". A channel turn does fire it: every channel entry in the session transcripts
(1146 of 1146) starts ``<channel``, so the ``<channel`` prefix in ``_NOT_A_USER_PROMPT`` is what keeps a channel message
from being read as a prompt the user typed. The other prefixes (a task notification, a system reminder, and the peer
line "Another Claude session sent a message") are a hedge for turns the header says fire nothing; no payload of those
was captured.

Cost: one T2 read (plus one per ask a line points at), made by the caller inside its budget (``NX_BOARD_NEEDS_BUDGET_S``, default 2 s,
at most 4 s). The user's ``board_reminder`` setting (default on) is read by the caller, before this module is imported.
"""
from __future__ import annotations

from collections.abc import Mapping

from nexus.console.threads import STALE_REASON, Session, needs_line_kinds
from nexus.hooks.board_due import Record, Search, answer_statuses, board_entries

__all__ = ["REMINDER", "reminder_from_rows"]

#: A thread's heading and a ``needs_sam:`` text are free text a session wrote: each is cut to this many characters.
_MAX_TEXT = 120
#: At most this many threads are named; the rest are counted.
_MAX_THREADS = 3
#: A prompt that opens with one of these is the harness talking, not the user. ``<channel`` is load-bearing (channel turns
#: fire UserPromptSubmit); the others are a hedge for turns that should fire nothing (see the module docstring).
_NOT_A_USER_PROMPT = ("<task-notification", "<channel", "<system-reminder", "Another Claude session sent a message")

#: What the session reads. ``{items}`` is ``thread: needs_sam text (why it is stale)`` for each thread with such a line.
REMINDER = (
    "Your threads board entry ({entry}) has needs_sam lines that name no open ask: {items}. "
    "Clear each one. Read the entry first with mcp__plugin_conexus_nexus__memory_get (a copy you hold from before a "
    "compaction may be out of date), then write it back: mcp__plugin_conexus_nexus__memory_put replaces the whole entry, "
    "so change only those lines to needs_sam: none. "
    "If a line is free text for a decision that is still waiting on the user, put the decision in an ask: block and "
    "point the line at it (needs_sam: ask <id>) instead."
)


def _cut(text: str) -> str:
    one = " ".join(text.split())
    return one if len(one) <= _MAX_TEXT else one[: _MAX_TEXT - 1] + "…"


def _item(title: str, lines: tuple[tuple[str, str], ...]) -> str:
    text = "; ".join(f"{_cut(line)} ({STALE_REASON[kind]})" for line, kind in lines)
    return f"{_cut(title)}: {text}"


def _text(entries: list[tuple[str, Session]], statuses: Mapping[str, Mapping[str, str]]) -> str:
    """The reminder for the entries found, or ``""`` when no thread of them has a line that names no open ask.

    *statuses* is the answer-record status by title for each entry (keyed by entry title)."""
    out: list[str] = []
    for title, session in entries:
        items = [
            _item(t.title, stale)
            for t in session.threads
            if (stale := tuple((text, kind) for text, kind in needs_line_kinds(t, statuses.get(title, {})) if kind != "open"))
        ]
        if not items:
            continue
        shown = items[:_MAX_THREADS]
        more = len(items) - len(shown)
        joined = " | ".join(shown) + (f" | and {more} more" if more else "")
        out.append(REMINDER.format(entry=_cut(title), items=joined))
    return " ".join(out)


def _is_user_prompt(payload: object) -> bool:
    if not isinstance(payload, dict):
        return False
    event = payload.get("hook_event_name")
    if event not in (None, "UserPromptSubmit"):
        return False
    prompt = payload.get("prompt")
    if not isinstance(prompt, str) or not prompt.strip():
        return False
    return not prompt.lstrip().startswith(_NOT_A_USER_PROMPT)


def reminder_from_rows(payload: object, *, identity: str, search: Search, record: Record | None = None) -> str:
    """The reminder for a ``UserPromptSubmit`` *payload* from the caller's own reads, or ``""``: nothing for a prompt that is not
    the user's or a session with no identity. No engine client, no budget, no logging setup: the caller owns the reads and their
    bounds. *search* is the ``threads`` full-text search, *record* the ``asks`` record read by title (``None``: every ask reads
    open); a *record* that raises leaves that ask out, which reads as open."""
    if not identity or not _is_user_prompt(payload):
        return ""
    entries = board_entries("", search, lambda _title: None, identity)
    return _text(entries, {title: answer_statuses(session, record) for title, session in entries})

