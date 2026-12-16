# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""The Codex hook-response adapter (RDR-268 Step 11, nexus-c6t9v.2.5).

The hooks of this package build Claude Code envelopes: ``hookSpecificOutput`` with ``additionalContext``,
``permissionDecision`` and a legacy ``reason`` key. Codex 0.177.4 reads a hook's stdout with unknown fields refused
(``codex-rs/hooks/src/schema.rs``), logs ``hook returned invalid <event> JSON output`` for anything else, treats the hook
as failed and carries on, which for a deny means the command runs (268-research-20: the shared deny carried ``reason``).
This module turns one hook result into a response made of only the fields Codex accepts for that event, so a field a hook
gains later cannot reintroduce the failure. It is an allowlist per event, not a strip of one key.

The rules come from the generated schemas of Codex ``rust-v0.177.4`` (``codex-rs/hooks/schema/generated``, copied to
``tests/fixtures/codex_hooks``) and the parser beside them (``codex-rs/hooks/src/engine/output_parser.rs``):

* ``PreToolUse`` and ``PermissionRequest`` refuse ``continue:false``, ``stopReason`` and ``suppressOutput``. A PreToolUse
  deny needs a non-empty reason (a deny without one is invalid and the call runs, so a missing reason becomes
  :data:`DEFAULT_DENY_REASON`), ``permissionDecision:allow`` is refused unless it carries ``updatedInput``, and ``ask`` is
  refused outright: a refused ``ask`` fails the hook and the call runs, so the adapter turns it into a deny whose reason says
  the user has to confirm (:data:`CONFIRM_REASON`), and records the conversion in ``dropped``. ``PermissionRequest`` refuses ``updatedInput``, ``updatedPermissions`` and ``interrupt:true``.
* ``PostToolUse`` refuses ``suppressOutput`` and ``updatedMCPToolOutput``, and a ``reason`` without ``decision:block``.
* ``Stop`` and ``SubagentStop`` read ``decision:block`` with a non-empty ``reason`` as "continue the turn with this
  instruction". Stdout that is not a JSON object fails the hook, so plain text is never passed through there.
* ``PreCompact`` and ``PostCompact`` read only the universal fields: they cannot inject context. ``SessionEnd`` reads no
  response. ``Interrupt`` reads only ``systemMessage``.
* ``SessionStart``, ``SubagentStart`` and ``UserPromptSubmit`` also accept plain stdout as model context; the adapter
  makes it explicit JSON.

Standard library only: ``nx-hook`` imports it on every Codex hook event (tests/hooks/test_hook_runtime_thin.py).
Claude's envelopes are not touched: only a hook started with ``--codex`` routes through here.
"""
from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

__all__ = [
    "ALLOWED_TOP_LEVEL", "CONFIRM_REASON", "DEFAULT_DENY_REASON", "EVENTS", "CodexResponse", "adapt", "adapt_stdout", "event_of",
]

#: Every event the adapter answers for. ``SessionEnd`` is in it so a caller can route all events one way: Codex reads no
#: response from it, so the adapter returns none.
EVENTS: frozenset[str] = frozenset({
    "PreToolUse", "PermissionRequest", "PostToolUse", "PreCompact", "PostCompact", "SessionStart", "UserPromptSubmit",
    "SubagentStart", "SubagentStop", "Stop", "Interrupt", "SessionEnd",
})

#: The reason a deny carries when the hook gave none: Codex treats a deny without a reason as invalid and runs the call.
DEFAULT_DENY_REASON: str = "Blocked by a conexus policy check."
#: A policy's ``ask`` as a deny: Codex has no confirmation prompt for hooks, and refuses ``ask``, which would let the call run.
CONFIRM_REASON: str = ("Confirmation needed: {reason}. Codex cannot ask from a hook, so this call is blocked. Ask the user to confirm "
                       "it in the conversation, then retry.")

_UNIVERSAL: frozenset[str] = frozenset({"continue", "stopReason", "suppressOutput", "systemMessage"})
#: Events whose universal block refuses everything but ``systemMessage`` (and ``continue:true``, which is the default).
_NO_STOP_FIELDS: frozenset[str] = frozenset({"PreToolUse", "PermissionRequest"})
_CONTEXT_EVENTS: frozenset[str] = frozenset({"SessionStart", "SubagentStart", "UserPromptSubmit", "PreToolUse", "PostToolUse"})
#: Events where plain stdout is context in Codex, so it is safe to make it explicit.
_PLAIN_TEXT_CONTEXT: frozenset[str] = frozenset({"SessionStart", "SubagentStart", "UserPromptSubmit"})

#: The top-level keys the adapter can emit per event: always a subset of the event's generated schema properties.
ALLOWED_TOP_LEVEL: dict[str, frozenset[str]] = {
    "PreToolUse": frozenset({"systemMessage", "hookSpecificOutput"}),
    "PermissionRequest": frozenset({"systemMessage", "hookSpecificOutput"}),
    "PostToolUse": frozenset({"continue", "stopReason", "systemMessage", "decision", "reason", "hookSpecificOutput"}),
    "PreCompact": frozenset({"continue", "stopReason", "suppressOutput", "systemMessage"}),
    "PostCompact": frozenset({"continue", "stopReason", "suppressOutput", "systemMessage"}),
    "SessionStart": frozenset({"continue", "stopReason", "suppressOutput", "systemMessage", "hookSpecificOutput"}),
    "SubagentStart": frozenset({"continue", "stopReason", "suppressOutput", "systemMessage", "hookSpecificOutput"}),
    "UserPromptSubmit": frozenset({"continue", "stopReason", "suppressOutput", "systemMessage", "decision", "reason",
                                   "hookSpecificOutput"}),
    "Stop": frozenset({"continue", "stopReason", "suppressOutput", "systemMessage", "decision", "reason"}),
    "SubagentStop": frozenset({"continue", "stopReason", "suppressOutput", "systemMessage", "decision", "reason"}),
    "Interrupt": frozenset({"systemMessage"}),
    "SessionEnd": frozenset(),
}


@dataclass(frozen=True)
class CodexResponse:
    """What to print for Codex. ``stdout`` is None when there is nothing to say; ``dropped`` names what the adapter left out."""

    stdout: str | None
    dropped: tuple[str, ...] = ()


def event_of(payload: object, envelope: object) -> str | None:
    """The hook event: the Codex payload's ``hook_event_name``, else the envelope's ``hookSpecificOutput.hookEventName``."""
    if isinstance(payload, Mapping):
        name = payload.get("hook_event_name")
        if isinstance(name, str) and name:
            return name
    if isinstance(envelope, Mapping):
        specific = envelope.get("hookSpecificOutput")
        name = specific.get("hookEventName") if isinstance(specific, Mapping) else None
        if isinstance(name, str) and name:
            return name
    return None


def _text(value: object) -> str | None:
    return value if isinstance(value, str) and value.strip() else None


def adapt_stdout(event: str, stdout: str | None) -> CodexResponse:
    """Adapt a hook's rendered stdout: a JSON object is adapted as one, anything else is plain text."""
    if stdout is None or not stdout.strip():
        return CodexResponse(None)
    try:
        parsed = json.loads(stdout.strip())
    except RecursionError:
        return CodexResponse(None, ("error:RecursionError",))
    except ValueError:
        return _plain_text(event, stdout.strip())
    return adapt(event, parsed) if isinstance(parsed, dict) else CodexResponse(None, ("non-object stdout",))


def _plain_text(event: str, text: str) -> CodexResponse:
    if event in _PLAIN_TEXT_CONTEXT:
        return adapt(event, {"hookSpecificOutput": {"hookEventName": event, "additionalContext": text}})
    return CodexResponse(None, ("plain text",))


def adapt(event: str, response: object) -> CodexResponse:
    """The Codex response for *response* (a Claude-style envelope) on *event*; never raises."""
    if event not in EVENTS:
        return CodexResponse(None, (f"event:{event}",))
    if not isinstance(response, Mapping):
        return CodexResponse(None, () if response is None else ("non-object response",))
    try:
        out, dropped = _adapt(event, response)
    except Exception as exc:  # noqa: BLE001 -- a hook must not fail on a shape it does not know; say nothing instead
        return CodexResponse(None, (f"error:{type(exc).__name__}",))
    return CodexResponse(json.dumps(out, ensure_ascii=False) if out else None, tuple(dropped))


def _adapt(event: str, response: Mapping[str, Any]) -> tuple[dict[str, Any], list[str]]:
    allowed = ALLOWED_TOP_LEVEL[event]
    out: dict[str, Any] = {}
    dropped: list[str] = []
    specific_in = response.get("hookSpecificOutput")
    specific: Mapping[str, Any] = specific_in if isinstance(specific_in, Mapping) else {}
    if specific_in is not None and not isinstance(specific_in, Mapping):
        dropped.append("hookSpecificOutput")

    message = _text(response.get("systemMessage"))
    if message is not None and "systemMessage" in allowed:
        out["systemMessage"] = message
    # Universal stop controls, where Codex reads them.
    if event not in _NO_STOP_FIELDS:
        if response.get("continue") is False and "continue" in allowed:
            out["continue"] = False
            stop = _text(response.get("stopReason"))
            if stop is not None and "stopReason" in allowed:
                out["stopReason"] = stop
        if response.get("suppressOutput") is True and "suppressOutput" in allowed:
            out["suppressOutput"] = True
    else:
        if response.get("continue") is False:
            dropped.append("continue:false")
        if _text(response.get("stopReason")) is not None:
            dropped.append("stopReason")
        if response.get("suppressOutput") is True:
            dropped.append("suppressOutput")

    if event == "PreToolUse":
        _pre_tool_use(response, specific, out, dropped)
    elif event == "PermissionRequest":
        _permission_request(specific, out, dropped)
    elif event in ("Stop", "SubagentStop", "UserPromptSubmit", "PostToolUse"):
        _block(event, response, out, dropped)
    if event in _CONTEXT_EVENTS:
        context = _text(specific.get("additionalContext"))
        if context is not None:
            body = out.setdefault("hookSpecificOutput", {"hookEventName": event})
            body["additionalContext"] = context
    elif _text(specific.get("additionalContext")) is not None:
        dropped.append("hookSpecificOutput.additionalContext")
    if event == "PostToolUse" and "updatedMCPToolOutput" in specific:
        dropped.append("hookSpecificOutput.updatedMCPToolOutput")
    if "reason" in specific:
        dropped.append("hookSpecificOutput.reason")
    return out, dropped


def _pre_tool_use(response: Mapping[str, Any], specific: Mapping[str, Any], out: dict[str, Any], dropped: list[str]) -> None:
    decision = specific.get("permissionDecision")
    reason = _text(specific.get("permissionDecisionReason")) or _text(specific.get("reason"))
    legacy = response.get("decision")
    if decision is None and legacy == "block":
        decision, reason = "deny", _text(response.get("reason"))
    elif decision is None and legacy == "approve":
        dropped.append("decision:approve")
    if decision == "deny":
        body = out.setdefault("hookSpecificOutput", {"hookEventName": "PreToolUse"})
        body["permissionDecision"] = "deny"
        body["permissionDecisionReason"] = reason or DEFAULT_DENY_REASON
    elif decision == "allow" and isinstance(specific.get("updatedInput"), Mapping):
        body = out.setdefault("hookSpecificOutput", {"hookEventName": "PreToolUse"})
        body["permissionDecision"] = "allow"
        body["updatedInput"] = dict(specific["updatedInput"])
    elif decision == "ask":
        body = out.setdefault("hookSpecificOutput", {"hookEventName": "PreToolUse"})
        body["permissionDecision"] = "deny"
        body["permissionDecisionReason"] = CONFIRM_REASON.format(reason=reason or "this call needs confirmation")
        dropped.append("permissionDecision:ask")
    elif decision is not None:
        dropped.append(f"permissionDecision:{decision}")
    if decision != "allow" and "updatedInput" in specific:
        dropped.append("hookSpecificOutput.updatedInput")


def _permission_request(specific: Mapping[str, Any], out: dict[str, Any], dropped: list[str]) -> None:
    decision = specific.get("decision")
    if not isinstance(decision, Mapping):
        return
    behavior = decision.get("behavior")
    if behavior not in ("allow", "deny"):
        dropped.append("decision.behavior")
        return
    kept: dict[str, Any] = {"behavior": behavior}
    message = _text(decision.get("message"))
    if message is not None:
        kept["message"] = message
    for key in ("updatedInput", "updatedPermissions", "interrupt"):
        if decision.get(key) not in (None, False):
            dropped.append(f"decision.{key}")
    out["hookSpecificOutput"] = {"hookEventName": "PermissionRequest", "decision": kept}


def _block(event: str, response: Mapping[str, Any], out: dict[str, Any], dropped: list[str]) -> None:
    """``decision:block`` with a reason, where Codex reads it. A block without a reason is invalid there, so it is dropped."""
    if response.get("decision") == "block":
        reason = _text(response.get("reason"))
        if reason is None:
            dropped.append("decision:block")
        elif out.get("continue") is False:
            dropped.append("decision:block")  # Codex stops first; a reason beside continue:false is moot
        else:
            out["decision"] = "block"
            out["reason"] = reason
    elif "reason" in response:
        dropped.append("reason")
