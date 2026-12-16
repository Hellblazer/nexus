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
and an empty value are not a need. Pointers to the thread's own ask blocks count, because the board still shows the session
as waiting until the line is cleared.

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
from nexus.console.threads import Session, has_value
from nexus.hooks.board_due import ByTitle, Search, _entries, bounded, session_name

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
#: A prompt that opens with one of these is the harness talking, not the user.
_NOT_A_USER_PROMPT = ("<task-notification", "<channel", "<system-reminder")

#: What the session reads. ``{items}`` is ``thread: needs_sam text`` for each thread that still carries a line.
REMINDER = (
    "Your threads board entry ({entry}) still has needs_sam: {items}. "
    "If the user's message answers it, clear the line in this turn with memory_put (needs_sam: none). "
    "If the line names an ask (ask <id>), answer or close that ask as well. Otherwise leave it."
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


def _text(entries: list[tuple[str, Session]]) -> str:
    """The reminder for the entries found, or ``""`` when no thread of them has a ``needs_sam:`` line."""
    out: list[str] = []
    for title, session in entries:
        items = [_item(t.title, tuple(n for n in t.needs_lines if has_value(n))) for t in session.threads if any(has_value(n) for n in t.needs_lines)]
        if not items:
            continue
        shown = items[:_MAX_THREADS]
        more = len(items) - len(shown)
        joined = " | ".join(shown) + (f" | and {more} more" if more else "")
        out.append(REMINDER.format(entry=_cut(title), items=joined))
    return " ".join(out)


def _engine() -> tuple[Search, ByTitle]:
    from nexus.db.t2.http_memory_store import HttpMemoryStore  # noqa: PLC0415 — only a real lookup pays for it

    timeout = _env_seconds("NX_BOARD_NEEDS_TIMEOUT_S", _DEFAULT_TIMEOUT_S)
    store = HttpMemoryStore(timeout=timeout)

    def search(q: str) -> Any:
        return store.search(q, project=_BOARD_PROJECT, access="silent", timeout=timeout, retry_read_timeout=False)

    def by_title(title: str) -> Mapping[str, Any] | None:
        return store.get(project=_BOARD_PROJECT, title=title, timeout=timeout, retry_read_timeout=False)

    return search, by_title


def _lookup(session_id: str, search: Search | None, by_title: ByTitle | None, name: str | None, identity: str | None) -> str:
    if search is None or by_title is None:
        engine_search, engine_by_title = _engine()
        search = search or engine_search
        by_title = by_title or engine_by_title
    resolved = session_name(session_id) if name is None else name
    if identity is None:
        from nexus.identity.board import identity_for_session  # noqa: PLC0415 -- hook import cost

        identity = identity_for_session(session_id)
    return _text(_entries(resolved, search, by_title, identity))


def needs_reminder(
    session_id: str,
    *,
    search: Search | None = None,
    by_title: ByTitle | None = None,
    name: str | None = None,
    budget_s: float | None = None,
    identity: str | None = None,
) -> str:
    """The reminder for *session_id*'s board entry, or ``""``.

    *search* and *by_title* default to the engine's ``threads`` project, *name* to the session's name, *identity* to the one
    a token file binds *session_id* to. Returns within *budget_s* (default ``NX_BOARD_NEEDS_BUDGET_S``) plus thread
    start-up, whatever the engine does.
    """
    if not session_id:
        return ""
    budget = _env_seconds("NX_BOARD_NEEDS_BUDGET_S", _DEFAULT_BUDGET_S) if budget_s is None else budget_s
    if search is None or by_title is None:
        from nexus._hook_runtime._io import configure_hook_logging  # noqa: PLC0415 — the store's own log lines must not reach stdout

        configure_hook_logging()
    return bounded(session_id, budget, lambda: _lookup(session_id, search, by_title, name, identity), "", "board_needs")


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
