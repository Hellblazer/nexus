# SPDX-License-Identifier: AGPL-3.0-or-later
"""The ``continuation-check`` SessionStart hook: give a restarted session its verified continuation (nexus-7t5q1).

A restart that hands a fresh session a handoff file writes a record beside it: the identity that wrote the file, its
generation, the file's sha256, a nonce and an expiry. The new session's first prompt names the nonce. This hook
compares the record with what actually started and prints ``continuation verified`` once, followed by the file's text,
or ``continuation REFUSED`` with the reason and none of the text
(:func:`nexus.identity.continuation.check_start` holds the rules). The text goes into context so the session never
reads a file outside its working directory, which would stop it on a permission prompt.

It is its own hooks.json entry: Claude Code caps each hook's output, and the session guidance and the file together
would pass the cap. It runs beside ``session-start``, which binds the identity, so a launch on a continuation prompt
waits for the bind; any other start returns at once.

Off unless the account's ``restart_continuation_check`` setting is true, or the process was launched with
``NX_RESTART_CONTINUATION_CHECK=1``, which a restart script sets on the launches it makes onto a continuation. Only a
``startup`` start is checked. A check that raises on such a launch says REFUSED: silence must never read as
permission.
"""
from __future__ import annotations

import os
import time
from pathlib import Path

from nexus._hook_runtime._io import HookResult, configure_hook_logging

try:
    from nexus.hooks._audience import restart_continuation_check_enabled
except Exception:  # noqa: BLE001 -- no helper is no check: the setting is off by default

    def restart_continuation_check_enabled() -> bool:
        return False


#: How long a launch on a continuation waits for the session-start hook, running beside this one, to bind the identity.
BIND_WAIT_S: float = 20.0
BIND_POLL_S: float = 0.2
#: Seams for the wait's tests.
_clock = time.monotonic
_sleep = time.sleep


def _launch_args() -> str | None:
    """This session's Claude process command line, or None when it cannot be read."""
    from nexus.identity.holder import Processes  # noqa: PLC0415 -- deferred: hook import cost
    from nexus.session import find_immediate_claude_pid  # noqa: PLC0415

    line = Processes().command_line(find_immediate_claude_pid())
    return (" ".join(line.argv) if line is not None else "") or None


def _held_identity() -> tuple[str | None, int | None]:
    """The identity and generation the bind gave this process, from its token file."""
    from nexus.identity import token_header  # noqa: PLC0415 -- deferred: hook import cost

    record = token_header.recorded()
    return (None, None) if record is None else (record.identity, record.generation)


def _identity_once_bound() -> tuple[str | None, int | None]:
    """:func:`_held_identity`, waited for up to :data:`BIND_WAIT_S`: the bind runs in the hook beside this one."""
    deadline = _clock() + BIND_WAIT_S
    while True:
        held = _held_identity()
        if held[0] is not None or _clock() >= deadline:
            return held
        _sleep(BIND_POLL_S)


def continuation_line(session_id: str) -> str | None:
    """What a starting session is given, or None when it was launched on no continuation."""
    from nexus import config  # noqa: PLC0415 -- deferred: hook import cost
    from nexus.identity import continuation  # noqa: PLC0415

    args = _launch_args()
    if args is not None and continuation.launch_nonce(args) is None:
        return None
    identity, generation = _identity_once_bound()
    root: Path = continuation.continuations_root(config.nexus_config_dir())
    return continuation.check_start(root, identity=identity, generation=generation, session_id=session_id,
                                    launch_args=args, now=time.time())


def _enabled() -> bool:
    from nexus.identity import continuation  # noqa: PLC0415 -- deferred: hook import cost

    if os.environ.get(continuation.CHECK_ENV) == "1":
        return True
    try:
        return restart_continuation_check_enabled()
    except Exception:  # noqa: BLE001 -- no answer is the default: off
        return False


def _broken_line(exc: Exception) -> str | None:
    """REFUSED for a launch on a continuation prompt (or one whose arguments cannot be read); else nothing to say."""
    from nexus.identity import continuation  # noqa: PLC0415

    try:
        args = _launch_args()
    except Exception:  # noqa: BLE001 -- unreadable arguments: assume the launch named a file
        args = None
    if args is not None and continuation.launch_nonce(args) is None:
        return None
    return continuation.refusal(f"the check itself failed: {type(exc).__name__}")


def continuation_context(payload: dict | None) -> str | None:
    """What this start adds to the session's context, or None."""
    if not isinstance(payload, dict) or payload.get("source") != "startup":
        return None
    session_id = payload.get("session_id")
    if not isinstance(session_id, str) or not session_id:
        return None
    if not _enabled():
        return None
    try:
        return continuation_line(session_id)
    except Exception as exc:  # noqa: BLE001 -- a broken check refuses; it never lets the file through
        return _broken_line(exc)


def run(payload: dict | None) -> HookResult:
    """The verb: plain stdout, which Claude Code adds to the session's context."""
    configure_hook_logging()  # an unconfigured structlog writes to stdout, which is the context here
    return HookResult(stdout=continuation_context(payload))
