# SPDX-License-Identifier: AGPL-3.0-or-later
"""The SessionStart leg that answers whether a session was restarted on a verified continuation (nexus-7t5q1).

A restart that hands a fresh session a handoff file writes a record beside it: the identity that wrote the file, its
generation, the file's sha256, a nonce and an expiry. The new session's first prompt names the nonce and the file. This
leg compares the record with what actually started and adds one line: ``continuation verified`` once, or
``continuation REFUSED`` with the reason (:func:`nexus.identity.continuation.check_start` holds the rules).

Off unless the account's ``restart_continuation_check`` setting is true. Only a ``startup`` start is checked, and only
a session launched on such a prompt is told anything. It rides the ``session-start`` verb after the identity bind, so
it adds no hooks.json entry and no process.
"""
from __future__ import annotations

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


def with_continuation_check(output: str | None, payload: dict | None) -> str | None:
    """*output* with the continuation line appended, when the setting is on and this start has one."""
    if not isinstance(payload, dict) or payload.get("source") != "startup":
        return output
    session_id = payload.get("session_id")
    if not isinstance(session_id, str) or not session_id:
        return output
    try:
        enabled = restart_continuation_check_enabled()
    except Exception:  # noqa: BLE001 -- no answer is the default: off
        enabled = False
    if not enabled:
        return output
    line = continuation_line(session_id)
    if line is None:
        return output
    return f"{output}\n\n{line}" if output else line
