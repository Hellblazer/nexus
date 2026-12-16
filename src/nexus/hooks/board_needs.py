# SPDX-License-Identifier: AGPL-3.0-or-later
"""The board reminder: tell a session that its threads-board entry still carries a ``needs_sam:`` line (nexus-xmqr2).

It rides the plugin's mailbox-drain hook (``conexus/hooks/scripts/mailbox_drain.py``), which imports this module in a daemon
thread beside the drain and calls :func:`reminder_from_rows` with its own stdlib reads, so the thread pays for no engine
client and no logging setup (:func:`reminder_for_prompt` does); there is no hook entry or ``nx-hook`` verb of its own.
This module imports no engine client, no structlog and no httpx at module level, and a test pins that.

A ``needs_sam:`` line is meant to name an open ask (``needs_sam: ask <id>``): the ask list already carries that. Any other
line is free text that only the session that wrote it clears. When the user answers in chat, or a peer relays the answer,
nothing touches the board, so such a line stays and the session shows as waiting on the user long after the answer. This
reminder is one line of context for a real user prompt when the session's own entry has a line that names no open ask. It names
the thread, the text and why the line is stale, and says what to do: clear the line, and for free text that is still a
decision put it in an ask block.

The entry is found as the SessionStart due section finds it (:mod:`nexus.hooks.board_due`): every ``threads`` entry whose
``identity:`` line names the identity the session's id is bound to, else the entry titled with the session's name when its
own ``identity:`` line matches. A session with no board entry, or none that carries a ``needs_sam:`` line, prints nothing,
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

Cost: one T2 read (plus one per ask a line points at) inside a hard budget (``NX_BOARD_NEEDS_BUDGET_S``, default 2 s; each request ``NX_BOARD_NEEDS_TIMEOUT_S``,
default 1.5 s). Over budget, or on any failure, it returns nothing and logs a warning to the hook log: a reminder never costs
a prompt. The user's ``board_reminder`` setting (default on) is read by the caller, before this module is imported.
"""
from __future__ import annotations

import os
from collections.abc import Mapping
from typing import Any


from nexus.console.threads import STALE_REASON, Session, needs_line_kinds
from nexus.hooks.board_due import (
    ASKS_PROJECT,
    ByTitle,
    Record,
    Search,
    answer_statuses,
    board_entries,
    bounded,
    session_name,
)

__all__ = ["REMINDER", "needs_reminder", "reminder_for_prompt", "reminder_from_rows"]

_BOARD_PROJECT = "threads"
_DEFAULT_TIMEOUT_S = 1.5
_DEFAULT_BUDGET_S = 2.0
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


def _env_seconds(name: str, default: float) -> float:
    try:
        return max(0.5, float(os.environ.get(name, default)))
    except ValueError:
        return default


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


def _engine() -> tuple[Search, ByTitle, Record]:
    from nexus.db.t2.http_memory_store import HttpMemoryStore  # noqa: PLC0415 — only a real lookup pays for it

    timeout = _env_seconds("NX_BOARD_NEEDS_TIMEOUT_S", _DEFAULT_TIMEOUT_S)
    store = HttpMemoryStore(timeout=timeout)

    def search(q: str) -> Any:
        return store.search(q, project=_BOARD_PROJECT, access="silent", timeout=timeout, retry_read_timeout=False)

    def by_title(title: str) -> Mapping[str, Any] | None:
        return store.get(project=_BOARD_PROJECT, title=title, timeout=timeout, retry_read_timeout=False)

    def record(title: str) -> Mapping[str, Any] | None:
        return store.get(project=ASKS_PROJECT, title=title, timeout=timeout, retry_read_timeout=False)

    return search, by_title, record


def _lookup(
    session_id: str, search: Search | None, by_title: ByTitle | None, name: str | None, identity: str | None,
    record: Record | None,
) -> str:
    # The identity first: a session no token file binds to one has no board entry to find, and then no engine client is
    # built, no endpoint resolved and nothing read (an install with no engine pays nothing per prompt).
    if identity is None:
        from nexus.identity.board import identity_for_session  # noqa: PLC0415 -- hook import cost

        identity = identity_for_session(session_id)
    if not identity:
        return ""
    if search is None or by_title is None:
        from nexus._hook_runtime._io import configure_hook_logging  # noqa: PLC0415 — only a real lookup pays for structlog; the store's log lines must not reach stdout

        configure_hook_logging()
        engine_search, engine_by_title, engine_record = _engine()
        search = search or engine_search
        by_title = by_title or engine_by_title
        record = record or engine_record
    resolved = session_name(session_id) if name is None else name
    entries = board_entries(resolved, search, by_title, identity)
    return _text(entries, {title: answer_statuses(session, record) for title, session in entries})


def needs_reminder(
    session_id: str,
    *,
    search: Search | None = None,
    by_title: ByTitle | None = None,
    name: str | None = None,
    budget_s: float | None = None,
    identity: str | None = None,
    record: Record | None = None,
) -> str:
    """The reminder for *session_id*'s board entry, or ``""``.

    *search* and *by_title* default to the engine's ``threads`` project, *record* to its ``asks`` project (with none, every
    ask reads open), *name* to the session's name, *identity* to the one a token file binds *session_id* to. Returns within *budget_s* (default ``NX_BOARD_NEEDS_BUDGET_S``) plus thread
    start-up, whatever the engine does.
    """
    if not session_id:
        return ""
    budget = _env_seconds("NX_BOARD_NEEDS_BUDGET_S", _DEFAULT_BUDGET_S) if budget_s is None else budget_s
    if identity is None:
        # Token files only: a session with no identity returns here, before the budget thread and the store imports
        # (nexus.db.data_token pulls in nexus.config and structlog, about 60 ms).
        from nexus.identity.board import identity_for_session  # noqa: PLC0415 -- hook import cost

        identity = identity_for_session(session_id)
    if not identity:
        return ""
    return bounded(session_id, budget, lambda: _lookup(session_id, search, by_title, name, identity, record), "", "board_needs")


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
    """The reminder for a ``UserPromptSubmit`` *payload* from caller-supplied reads, or ``""``. The pure half of
    :func:`reminder_for_prompt`: no engine client, no budget thread, no logging setup, so a caller that has its own reads (the
    plugin's mailbox drain, which uses its stdlib HTTP) imports nothing heavy to get the decision and the text. *search* is the
    ``threads`` full-text search, *record* the ``asks`` record read by title (``None``: every ask reads open)."""
    if not identity or not _is_user_prompt(payload):
        return ""
    entries = board_entries("", search, lambda _title: None, identity)
    return _text(entries, {title: answer_statuses(session, record) for title, session in entries})


def reminder_for_prompt(payload: object, *, identity: str | None = None) -> str:
    """The reminder text for a ``UserPromptSubmit`` *payload*, or ``""``: nothing for a prompt that is not the user's, or for a
    payload with no session id. *identity* is the one the caller already resolved from the token files."""
    if not _is_user_prompt(payload):
        return ""
    session_id = str(payload.get("session_id") or "")  # type: ignore[union-attr]
    return needs_reminder(session_id, identity=identity) if session_id else ""
