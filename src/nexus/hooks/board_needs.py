# SPDX-License-Identifier: AGPL-3.0-or-later
"""UserPromptSubmit: remind a session that its threads-board entry still carries a ``needs_sam:`` line (nexus-xmqr2).

A ``needs_sam:`` line is free text that only the session that wrote it clears. When the user answers in chat, or a peer
relays the answer, nothing touches the board, so the line stays and the session shows as waiting on the user long after
the answer. This hook adds one line of context to a real user prompt when the session's own entry has such a line. It
names the thread and the text and says what to do: clear it this turn if the prompt answers it, answer or close the ask
it names, otherwise leave it.

The entry is found as the SessionStart due section finds it (:mod:`nexus.hooks.board_due`): every ``threads`` entry whose
``identity:`` line names the identity the session's id is bound to, else the entry titled with the session's name when its
own ``identity:`` line matches. A session with no board entry, or none that carries a ``needs_sam:`` line, prints nothing,
as does a prompt that is not a user's (an empty one, a task notification, a channel message).

What counts as a line is the parser's (:attr:`nexus.console.threads.Thread.needs_lines`): ``none``, ``no``, ``n/a``, ``-``
and an empty value are not a need. A pointer to an ask the thread holds counts while that ask is open (the board's reading:
no ``sent`` answer record, read the way ``nx ask list`` reads it); once the ask is answered the line is stale and the
reminder skips it, because nothing the session does with it now matters to the board. Free text, and a pointer to an ask
the thread no longer holds, count, and the reminder says they are free text: a decision goes in an ask block.

What this does not cover, on purpose: the hook fires only on a prompt the user types into this session. An answer a peer
session relays, or one the user types into a different session, never reaches it; that answer reaches the board only when
the relaying session runs ``nx ask answer`` on the asker's ask, which closes it. A free-text line has no such path.

Prompt gate. The tmux state hook (``claude-tmux-state``, its header) records that "a turn begun by a peer message or a
task notification fires no UserPromptSubmit", so a real prompt is the only thing that reaches this hook. The prefix list in
``_NOT_A_USER_PROMPT`` is a second guard, not a captured shape: no UserPromptSubmit payload for a peer, channel or
task-notification turn was available to capture.

Cost: one T2 read inside a hard budget (``NX_BOARD_NEEDS_BUDGET_S``, default 2 s; each request ``NX_BOARD_NEEDS_TIMEOUT_S``,
default 1.5 s). Over budget, or on any failure, it prints nothing and logs a warning to the hook log: a reminder never costs
a prompt. The user's ``board_reminder`` setting (default on) turns it off.
"""
from __future__ import annotations

import os
from collections.abc import Mapping
from typing import Any

import structlog

from nexus._hook_runtime._io import HookResult, additional_context, never_fail
from nexus.console.threads import Session, needs_line_kinds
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

__all__ = ["REMINDER", "needs_reminder", "run"]

_log = structlog.get_logger(__name__)

# User setting (stdlib only). The reminder adds text, so a helper that cannot be imported leaves it on.
try:
    from nexus.hooks._audience import board_reminder_enabled as _board_reminder_enabled
except BaseException:  # noqa: BLE001
    def _board_reminder_enabled() -> bool:
        return True

_BOARD_PROJECT = "threads"
_DEFAULT_TIMEOUT_S = 1.5
_DEFAULT_BUDGET_S = 2.0
#: A thread's heading and a ``needs_sam:`` text are free text a session wrote: each is cut to this many characters.
_MAX_TEXT = 120
#: At most this many threads are named; the rest are counted.
_MAX_THREADS = 3
#: A prompt that opens with one of these is the harness talking, not the user. A second guard behind the harness's own
#: rule (see the module docstring): these prefixes are guesses, not captured payloads.
_NOT_A_USER_PROMPT = ("<task-notification", "<channel", "<system-reminder")

#: What the session reads. ``{items}`` is ``thread: needs_sam text`` for each thread that still carries a line.
REMINDER = (
    "Your threads board entry ({entry}) still has needs_sam: {items}. "
    "If the user's message answers it, clear the line in this turn: mcp__plugin_conexus_nexus__memory_put replaces the "
    "whole entry, so write the entry back with only that line changed to needs_sam: none. "
    "If the line names an ask (ask <id>), answer or close that ask too (nx ask answer). "
    "Otherwise leave it while the ask is open."
)
#: Added when a line is free text (not ``ask <id>``): nothing clears it when the user answers somewhere else.
FREE_TEXT_NOTE = (
    " A needs_sam line that is not ask <id> is free text, and nothing clears it when the user answers elsewhere: put the "
    "decision in an ask: block and point the line at it (needs_sam: ask <id>)."
)


def _env_seconds(name: str, default: float) -> float:
    try:
        return max(0.5, float(os.environ.get(name, default)))
    except ValueError:
        return default


def _cut(text: str) -> str:
    one = " ".join(text.split())
    return one if len(one) <= _MAX_TEXT else one[: _MAX_TEXT - 1] + "…"


def _item(title: str, lines: tuple[str, ...]) -> str:
    text = "; ".join(_cut(line) for line in lines)
    return f"{_cut(title)}: {text}"


def _text(entries: list[tuple[str, Session]], statuses: Mapping[str, Mapping[str, str]]) -> str:
    """The reminder for the entries found, or ``""`` when no thread of them has a line that still counts.

    *statuses* is the answer-record status by title for each entry (keyed by entry title)."""
    out: list[str] = []
    for title, session in entries:
        items: list[str] = []
        free = False
        for t in session.threads:
            kinds = needs_line_kinds(t, statuses.get(title, {}))
            live = tuple(text for text, kind in kinds if kind != "answered")
            if live:
                items.append(_item(t.title, live))
                free = free or any(kind in ("free", "gone") for _line, kind in kinds)
        if not items:
            continue
        shown = items[:_MAX_THREADS]
        more = len(items) - len(shown)
        joined = " | ".join(shown) + (f" | and {more} more" if more else "")
        out.append(REMINDER.format(entry=_cut(title), items=joined) + (FREE_TEXT_NOTE if free else ""))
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
    if search is None or by_title is None:
        from nexus._hook_runtime._io import configure_hook_logging  # noqa: PLC0415 — the store's own log lines must not reach stdout

        configure_hook_logging()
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


def _decide(payload: dict | None) -> HookResult:
    if not _is_user_prompt(payload):
        return HookResult()
    session_id = str(payload.get("session_id") or "")  # type: ignore[union-attr]
    if not session_id or not _board_reminder_enabled():
        return HookResult()
    text = needs_reminder(session_id)
    return HookResult(stdout=additional_context("UserPromptSubmit", text)) if text else HookResult()


def run(payload: dict | None) -> HookResult:
    """The reminder envelope when a real user prompt arrives and the session's board entry still has a ``needs_sam:`` line."""
    return never_fail(lambda: _decide(payload), "board-needs", payload=lambda: payload, module=__name__)
