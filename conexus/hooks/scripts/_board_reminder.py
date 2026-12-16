# SPDX-License-Identifier: AGPL-3.0-or-later
"""The board reminder's thread for the mailbox drain (nexus-xmqr2).

``mailbox_drain.py`` starts a :class:`_Board` before it drains and joins it after. The thread reads the session's
threads-board entry with the drain's own stdlib HTTP (passed in as ``open_reads``) and imports ``nexus`` for one thing: the
parsing and wording in ``nexus.hooks.board_needs.reminder_from_rows``. That import, inside :meth:`_Board._read`, is the only
one of ``nexus`` in the plugin's hook scripts besides the two guarded fallbacks (Sam's decision, 2026-12-15, session
elsinore); it comes after the prompt gate and the ``board_reminder`` setting, so a prompt that is not the user's, or a setting
that is off, imports nothing. Any failure here (an ImportError on a box with no client included) leaves the reminder silent
and never reaches the mail.

On Windows the ``nexus`` package's ``__init__`` replaces ``ssl.SSLContext`` with truststore's subclass. A context the drain's
request thread built from the old class while that swap landed fails its next property set with RecursionError (CPython's
setters reach the base through ``super(SSLContext, SSLContext)``, a lookup of the module global), the request thread dies
and the drain reads the empty outcome as no mail. So on Windows the thread imports the package first and ``_Board`` returns,
and the drain starts, only once that import has finished or the board budget has run out, whichever comes first.

The drain waits for the thread: ``finish`` joins until the thread's deadline, which is the board budget
(``NX_BOARD_NEEDS_BUDGET_S``, default 2 s, at most 4 s) plus 0.5 s, so a hung board holds the hook's exit by up to 2.5 s by
default and 4.5 s at most. Mail is written and flushed before the join, so it is never lost or changed; the model reads it
that much later.

Stdlib only, apart from the one guarded import.
"""
from __future__ import annotations

import os
import sys
import threading
import time
from collections.abc import Callable
from typing import Any

#: What the thread may wait for its own reads, before the 0.5 s join slack; an env value above it (or ``inf``) is clamped.
_MAX_BUDGET_S = 4.0

#: A prompt that opens with one of these is the harness talking, not the user. A copy of ``board_needs._NOT_A_USER_PROMPT``,
#: kept here so the gate runs before ``nexus`` is imported; tests/hooks/test_board_needs.py pins the two together.
_NOT_A_USER_PROMPT = ("<task-notification", "<channel", "<system-reminder", "Another Claude session sent a message")

#: Whether importing the ``nexus`` package swaps ``ssl.SSLContext``: ``nexus/__init__`` injects truststore on Windows only.
_PACKAGE_SWAPS_SSL: bool = sys.platform == "win32"

#: ``open_reads(left)`` -> ``(search, record)``: the drain's stdlib reads, given a callable that says how many seconds remain.
OpenReads = Callable[[Callable[[], float]], tuple[Callable[[str], Any], Callable[[str], Any]]]


def _board_budget_s() -> float:
    """The thread's whole deadline in seconds: the env budget clamped to 0.5..4, plus 0.5 s for the join."""
    try:
        return min(_MAX_BUDGET_S, max(0.5, float(os.environ.get("NX_BOARD_NEEDS_BUDGET_S", 2.0)))) + 0.5
    except ValueError:
        return 2.5


def _reminder_on() -> bool:
    """The user's ``board_reminder`` setting (default on), read through the plugin's own ``_audience``."""
    try:
        try:
            from _audience import board_reminder_enabled as _enabled  # noqa: PLC0415 -- the plugin's own copy; stdlib
        except BaseException:  # noqa: BLE001 -- the reminder adds text, so a helper that cannot load leaves it on
            def _enabled() -> bool:
                return True

        return _enabled()
    except Exception:  # noqa: BLE001 -- a setting that cannot be read is no reminder
        return False


def wants_nexus() -> bool:
    """Whether the drain should ask :mod:`_interpreter` for an interpreter that can import ``nexus``, decided before stdin is
    read: the setting is on AND this machine has at least one identity token file (a listing of the directory ``_identity_lookup``
    reads, no parsing, no session id). A machine with no identity, or with the reminder off, pays no second interpreter start;
    one with identities pays it even for a session that has none. Any failure here is False, the default rule."""
    try:
        import _endpoint_resolve  # noqa: PLC0415 -- a stdlib sibling; the drain imports it again after this
        identity_dir = _endpoint_resolve.default_config_dir() / "identity"
        return _reminder_on() and any(p.name.endswith(".token") for p in identity_dir.iterdir())
    except Exception:  # noqa: BLE001 -- the gate must never touch mail
        return False


def _is_user_prompt(payload: object) -> bool:
    """Whether *payload* is a ``UserPromptSubmit`` for a prompt the user typed (the gate of ``board_needs._is_user_prompt``)."""
    if not isinstance(payload, dict) or payload.get("hook_event_name") not in (None, "UserPromptSubmit"):
        return False
    prompt = payload.get("prompt")
    return isinstance(prompt, str) and bool(prompt.strip()) and not prompt.lstrip().startswith(_NOT_A_USER_PROMPT)


class _Board:
    """The board reminder, read in a daemon thread beside the drain. Nothing here raises into the drain, and ``finish`` returns
    "" when the thread is still running at its deadline."""

    def __init__(self, payload: dict[str, Any], identity: str, open_reads: OpenReads) -> None:
        self._text = ""
        self._open_reads = open_reads
        self._deadline = time.monotonic() + _board_budget_s()
        self._package_imported = threading.Event()
        try:
            wanted = _is_user_prompt(payload) and _reminder_on()
        except Exception:  # noqa: BLE001 -- nothing here raises into the drain
            wanted = False
        self._thread = threading.Thread(target=self._read, args=(payload, identity, wanted), name="board-needs", daemon=True)
        self._thread.start()
        if wanted and _PACKAGE_SWAPS_SSL:
            # nexus-xmqr2: the ssl class swap lands before any drain thread builds a context (module docstring).
            self._package_imported.wait(max(0.0, self._left()))

    def _left(self) -> float:
        return self._deadline - 0.5 - time.monotonic()

    def _read(self, payload: dict[str, Any], identity: str, wanted: bool) -> None:
        try:
            if not wanted:
                return
            try:
                import nexus  # noqa: F401,PLC0415 -- the package init alone: on Windows it swaps ssl.SSLContext
            finally:
                self._package_imported.set()
            from nexus.hooks.board_needs import reminder_from_rows  # noqa: PLC0415 -- the reminder's own import of nexus
            search, record = self._open_reads(self._left)
            self._text = reminder_from_rows(payload, identity=identity, search=search, record=record) or ""
        except BaseException:  # noqa: BLE001 -- no reminder is the whole cost of any failure here, an ImportError included
            self._text = ""

    def finish(self) -> str:
        self._thread.join(max(0.0, self._deadline - time.monotonic()))
        return "" if self._thread.is_alive() else self._text
