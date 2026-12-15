# SPDX-License-Identifier: AGPL-3.0-or-later
"""The Codex 0.177.4 hook-output rules as a test oracle: the generated schema of each event plus a port of ``output_parser.rs``.

Shared by tests/test_codex_hook_adapter.py and the Codex hook verb tests, which must not need a Codex binary.
``tests/test_codex_hook_parser_live.py`` runs the real binary against the same responses.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import jsonschema

SCHEMAS = Path(__file__).resolve().parent / "fixtures/codex_hooks"
EVENT_SCHEMA = {
    "PreToolUse": "pre-tool-use", "PermissionRequest": "permission-request", "PostToolUse": "post-tool-use",
    "PreCompact": "pre-compact", "PostCompact": "post-compact", "SessionStart": "session-start",
    "UserPromptSubmit": "user-prompt-submit", "SubagentStart": "subagent-start", "SubagentStop": "subagent-stop",
    "Stop": "stop", "Interrupt": "interrupt",
}


def schema(event: str) -> dict[str, Any]:
    return json.loads((SCHEMAS / f"{EVENT_SCHEMA[event]}.command.output.schema.json").read_text())


def parser_verdict(event: str, stdout: str | None) -> str | None:
    """A port of the semantic rules of ``output_parser.rs`` (0.177.4): the reason Codex would call the output invalid, else None.

    The generated schema is checked first (unknown fields, wrong types), as serde does.
    """
    if stdout is None or not stdout.strip():
        return None
    try:
        value = json.loads(stdout.strip())
    except ValueError:
        return "not JSON"
    if not isinstance(value, dict):
        return "not an object"
    try:
        jsonschema.validate(value, schema(event))
    except jsonschema.ValidationError as exc:
        return f"schema: {exc.message}"
    universal_continue = value.get("continue", True)
    specific = value.get("hookSpecificOutput") or {}
    if event == "PreToolUse":
        if universal_continue is False or "stopReason" in value or value.get("suppressOutput"):
            return "PreToolUse unsupported universal field"
        uses_specific = any(k in specific for k in ("permissionDecision", "permissionDecisionReason", "updatedInput"))
        if uses_specific:
            decision = specific.get("permissionDecision")
            if "updatedInput" in specific and decision != "allow":
                return "updatedInput without allow"
            if decision == "allow" and "updatedInput" not in specific:
                return "unsupported allow"
            if decision == "ask":
                return "unsupported ask"
            if decision == "deny" and not str(specific.get("permissionDecisionReason", "")).strip():
                return "deny without reason"
            if decision is None and "permissionDecisionReason" in specific:
                return "reason without decision"
        else:
            legacy = value.get("decision")
            if legacy == "approve":
                return "unsupported approve"
            if legacy == "block" and not str(value.get("reason", "")).strip():
                return "block without reason"
            if legacy is None and "reason" in value:
                return "reason without decision"
    elif event == "PermissionRequest":
        if universal_continue is False or "stopReason" in value or value.get("suppressOutput"):
            return "PermissionRequest unsupported universal field"
        decision = specific.get("decision") or {}
        if any(k in decision for k in ("updatedInput", "updatedPermissions")) or decision.get("interrupt"):
            return "PermissionRequest unsupported decision field"
    elif event == "PostToolUse":
        if value.get("suppressOutput"):
            return "PostToolUse unsupported suppressOutput"
        if "updatedMCPToolOutput" in specific:
            return "unsupported updatedMCPToolOutput"
        blocks = value.get("decision") == "block"
        if blocks and not str(value.get("reason", "")).strip():
            return "block without reason"
        if not blocks and universal_continue and "reason" in value:
            return "reason without decision"
    elif event in {"Stop", "SubagentStop"}:
        if value.get("decision") == "block" and universal_continue and not str(value.get("reason", "")).strip():
            return "block without reason"
    elif event == "UserPromptSubmit":
        if value.get("decision") == "block" and universal_continue and not str(value.get("reason", "")).strip():
            return "block without reason"
    return None
