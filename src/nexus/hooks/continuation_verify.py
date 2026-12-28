# SPDX-License-Identifier: AGPL-3.0-or-later
"""The ``continuation-check`` SessionStart hook: give a restarted or resumed session its verified continuation
(nexus-7t5q1, nexus-tkk8s.3).

A restart that hands a fresh session a handoff file writes a record beside it: the identity that wrote the file, its
generation, the file's sha256, a nonce and an expiry. The new session's first prompt names the nonce. This hook
compares the record with what actually started and prints ``continuation verified`` once, followed by the file's text,
or ``continuation REFUSED`` with the reason and none of the text
(:func:`nexus.identity.continuation.check_start` holds the rules). The text goes into context so the session never
reads a file outside its working directory, which would stop it on a permission prompt.

A ``resume`` gives the session that wrote a handoff it back, when no start consumed it, after the same checks and a
look at its transcript (:func:`nexus.identity.continuation.check_resume`).

It is its own hooks.json entry: Claude Code caps each hook's output, and the session guidance and the file together
would pass the cap. It runs beside ``session-start``, which binds the identity. A launch on a continuation prompt
waits for that bind, and so does a resume while there is a handoff to check.

A ``startup`` with no restart prompt is only told that a file exists
(:func:`nexus.identity.continuation.report_fresh`). That one line comes from ``session-start`` itself
(:func:`with_fresh_start_line`), once its bind has finished, so no start waits for it.

Off unless the account's ``restart_continuation_check`` setting is true, or the process was launched with
``NX_RESTART_CONTINUATION_CHECK=1``, which a restart script sets on the launches it makes onto a continuation. Off, no
continuation file is read or written and nothing is printed or logged. Only ``startup`` and ``resume`` are checked. A
check that raises on a restart launch says REFUSED, and on a resume says it did not check: silence must never read as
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
#: A bind that kept the process's identity through a ``/resume`` answers this check when it was written no earlier than
#: this many seconds before the check started: the two hooks run at once.
KEPT_SLACK_S: float = 10.0
#: Seams for the wait's tests.
_clock = time.monotonic
_sleep = time.sleep


def _launch_args() -> str | None:
    """This session's Claude process command line, or None when it cannot be read."""
    from nexus.identity.holder import Processes  # noqa: PLC0415 -- deferred: hook import cost
    from nexus.session import find_immediate_claude_pid  # noqa: PLC0415

    line = Processes().command_line(find_immediate_claude_pid())
    return (" ".join(line.argv) if line is not None else "") or None


def _log():
    import structlog  # noqa: PLC0415 -- deferred: hook import cost

    return structlog.get_logger("nexus.hooks.continuation_verify")


def _token_record():
    """This process's token file record, or None."""
    from nexus.identity import token_header  # noqa: PLC0415 -- deferred: hook import cost

    return token_header.recorded()


def _held_identity() -> tuple[str | None, int | None]:
    """The identity and generation the bind gave this process, from its token file."""
    record = _token_record()
    return (None, None) if record is None else (record.identity, record.generation)


def _held_for(session_id: str, since: float) -> tuple[str | None, int | None]:
    """:func:`_held_identity` once the record names *session_id*. After a ``/resume`` in a running process the file
    holds the session being left until the bind rewrites it. ``("", None)`` once the bind says it kept the identity the
    process had (the resumed seat is held elsewhere): no wait ends otherwise."""
    record = _token_record()
    if record is None:
        return None, None
    if record.session_id == session_id or session_id in record.session_ids:
        return record.identity, record.generation
    if record.declined_session_id == session_id and record.written_at >= since - KEPT_SLACK_S:
        return "", None
    return None, None


def _once_bound(held) -> tuple[str | None, int | None]:
    """*held*'s answer, waited for up to :data:`BIND_WAIT_S`: the bind runs in the hook beside this one."""
    deadline = _clock() + BIND_WAIT_S
    while True:
        answer = held()
        if answer[0] is not None or _clock() >= deadline:
            return answer
        _sleep(BIND_POLL_S)


def _binds_nothing() -> bool:
    """A nested ``claude -p`` (it inherited ``NX_SESSION_ID``), a delegated child (handed its parent's token) or a
    harness with binding off has no identity of its own: it is told of no handoff and waits for none."""
    return (os.environ.get("NX_IDENTITY_BIND", "").strip() == "0"
            or any(os.environ.get(name, "").strip() for name in ("NX_SESSION_ID", "NX_IDENTITY_TOKEN")))


def _owner() -> str | None:
    """Whose handoff files count: this user's uid, or None on Windows, where a file has none."""
    if os.name == "nt":
        return None
    from nexus.daemon.service_registry import service_identity  # noqa: PLC0415 -- deferred: hook import cost

    return service_identity()


def _root() -> Path:
    from nexus import config  # noqa: PLC0415 -- deferred: hook import cost
    from nexus.identity import continuation  # noqa: PLC0415

    return continuation.continuations_root(config.nexus_config_dir())


def continuation_line(session_id: str) -> str | None:
    """What a starting session is given: the restart check's answer for a launch on a continuation prompt, else None."""
    from nexus.identity import continuation  # noqa: PLC0415 -- deferred: hook import cost

    args = _launch_args()
    if args is not None and continuation.launch_nonce(args) is None:
        return None
    identity, generation = _once_bound(_held_identity)
    return continuation.check_start(_root(), identity=identity, generation=generation, session_id=session_id,
                                    launch_args=args, now=time.time())


def _fresh_start_line(session_id: str) -> str | None:
    from nexus.identity import continuation  # noqa: PLC0415 -- deferred: hook import cost

    if _binds_nothing() or not continuation.awaiting(root := _root(), owner=(owner := _owner()), now=time.time()):
        return None
    identity, _generation = _held_for(session_id, time.time())
    if not identity:
        return None
    args = _launch_args()
    if args is None or continuation.launch_nonce(args) is not None:
        return None  # a launch on a continuation prompt is the restart check's to answer
    return continuation.report_fresh(root, identity=identity, now=time.time(), owner=owner)


def resume_line(session_id: str, transcript_path: str | None) -> str | None:
    """What a resumed session is told about a handoff no start consumed, or None."""
    from nexus.identity import continuation  # noqa: PLC0415 -- deferred: hook import cost

    started = time.time()
    if _binds_nothing() or not continuation.awaiting(root := _root(), owner=(owner := _owner()), now=started,
                                                     transcript_path=transcript_path):
        return None
    identity, generation = _once_bound(lambda: _held_for(session_id, started))
    if identity is None:
        _log().warning("continuation_resume_unbound", session_id=session_id)
        return None
    if not identity:
        _log().info("continuation_resume_identity_kept", session_id=session_id)
        return None
    result = continuation.check_resume(root, identity=identity, generation=generation, session_id=session_id,
                                       transcript_path=transcript_path, now=time.time(), owner=owner)
    if result.verified:
        _log().info("continuation_resume_verified", identity=identity, nonce=result.verified)
    for nonce, reason in result.unused:
        _log().info("continuation_unused", identity=identity, nonce=nonce, reason=reason)
    return result.said


def _enabled() -> bool:
    from nexus.identity import continuation  # noqa: PLC0415 -- deferred: hook import cost

    if os.environ.get(continuation.CHECK_ENV) == "1":
        return True
    try:
        return restart_continuation_check_enabled()
    except Exception:  # noqa: BLE001 -- no answer is the default: off
        return False


def _log_broken(exc: Exception) -> None:
    _log().warning("continuation_check_failed", error=type(exc).__name__, detail=str(exc))


def _broken_line(exc: Exception) -> str | None:
    """REFUSED for a launch on a continuation prompt (or one whose arguments cannot be read); else nothing to say."""
    from nexus.identity import continuation  # noqa: PLC0415

    _log_broken(exc)
    try:
        args = _launch_args()
    except Exception:  # noqa: BLE001 -- unreadable arguments: assume the launch named a file
        args = None
    if args is not None and continuation.launch_nonce(args) is None:
        return None
    return continuation.refusal(f"the check itself failed: {type(exc).__name__}")


def with_fresh_start_line(output: str | None, payload: dict | None) -> str | None:
    """*output*, what ``session-start`` prints, with the line a fresh start with no restart prompt is told: that a
    handoff waits for the identity it has just bound."""
    if not isinstance(payload, dict) or payload.get("source") != "startup":
        return output
    session_id = payload.get("session_id")
    if not isinstance(session_id, str) or not session_id or not _enabled():
        return output
    try:
        line = _fresh_start_line(session_id)
    except Exception as exc:  # noqa: BLE001 -- a broken line is logged; it never costs the guidance
        _log_broken(exc)
        return output
    if not line:
        return output
    return f"{output}\n\n{line}" if output else line


def continuation_context(payload: dict | None) -> str | None:
    """What this start adds to the session's context, or None."""
    source = payload.get("source") if isinstance(payload, dict) else None
    if source not in ("startup", "resume"):
        return None
    session_id = payload.get("session_id")
    if not isinstance(session_id, str) or not session_id:
        return None
    if not _enabled():
        return None
    if source == "resume":
        try:
            transcript = payload.get("transcript_path")
            return resume_line(session_id, transcript if isinstance(transcript, str) else None)
        except Exception as exc:  # noqa: BLE001 -- a broken check says so; it never lets the file through
            _log_broken(exc)
            return (f"continuation not checked: the check itself failed ({type(exc).__name__}). Nothing of a "
                    f"continuation is in your context.")
    try:
        return continuation_line(session_id)
    except Exception as exc:  # noqa: BLE001 -- a broken check refuses; it never lets the file through
        return _broken_line(exc)


def run(payload: dict | None) -> HookResult:
    """The verb: plain stdout, which Claude Code adds to the session's context."""
    configure_hook_logging()  # an unconfigured structlog writes to stdout, which is the context here
    return HookResult(stdout=continuation_context(payload))
