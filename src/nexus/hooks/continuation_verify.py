# SPDX-License-Identifier: AGPL-3.0-or-later
"""The SessionStart leg that answers whether a session was restarted on a verified continuation (nexus-7t5q1).

A restart that hands a fresh session a handoff file writes a record beside it: the identity that wrote the file, its
generation, the file's sha256, a nonce and an expiry. The new session's first prompt names the nonce and the file. This
leg compares the record with what actually started and adds one line: ``continuation verified`` once, or
``continuation REFUSED`` with the reason (:func:`nexus.identity.continuation.check_start` holds the rules).

Off unless the account's ``restart_continuation_check`` setting is true, or the process was launched with
``NX_RESTART_CONTINUATION_CHECK=1``, which a restart script sets on the launches it makes onto a continuation. Only a
``startup`` start is checked, and only a session launched on such a prompt is told anything. A check that raises on
such a launch says REFUSED: silence must never read as permission. It rides the ``session-start`` verb after the identity bind, so
it adds no hooks.json entry and no process.
"""
from __future__ import annotations

import os
import time
from pathlib import Path

try:
    from nexus.hooks._audience import restart_continuation_check_enabled
except Exception:  # noqa: BLE001 -- no helper is no check: the setting is off by default

    def restart_continuation_check_enabled() -> bool:
        return False


def _launch_args() -> str | None:
    """This session's Claude process command line, or None when it cannot be read."""
    from nexus.hooks.identity_bind import _claude_args  # noqa: PLC0415 -- deferred: hook import cost
    from nexus.session import find_immediate_claude_pid  # noqa: PLC0415

    return _claude_args(find_immediate_claude_pid()) or None


def _held_identity() -> tuple[str | None, int | None]:
    """The identity and generation the bind gave this process, from its token file."""
    from nexus.identity import token_header  # noqa: PLC0415 -- deferred: hook import cost

    record = token_header.recorded()
    return (None, None) if record is None else (record.identity, record.generation)


def continuation_line(session_id: str) -> str | None:
    """The line for a starting session, or None when it was launched on no continuation."""
    from nexus import config  # noqa: PLC0415 -- deferred: hook import cost
    from nexus.identity import continuation  # noqa: PLC0415

    identity, generation = _held_identity()
    root: Path = continuation.continuations_root(config.nexus_config_dir())
    return continuation.check_start(root, identity=identity, generation=generation, session_id=session_id,
                                    launch_args=_launch_args(), now=time.time())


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


def with_continuation_check(output: str | None, payload: dict | None) -> str | None:
    """*output* with the continuation line appended, when the setting is on and this start has one."""
    if not isinstance(payload, dict) or payload.get("source") != "startup":
        return output
    session_id = payload.get("session_id")
    if not isinstance(session_id, str) or not session_id:
        return output
    if not _enabled():
        return output
    try:
        line = continuation_line(session_id)
    except Exception as exc:  # noqa: BLE001 -- a broken check refuses; it never lets the file through
        line = _broken_line(exc)
    if line is None:
        return output
    return f"{output}\n\n{line}" if output else line
