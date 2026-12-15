# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: plugin
# guards: nexus-c6t9v.2.4, nexus-c6t9v.2.5; src/nexus/_hook_runtime/codex_adapter.py
# class: U
"""The Codex hook-response adapter against the shapes Codex 0.177.4 accepts (RDR-268 Step 11).

Codex parses a hook's stdout with unknown fields refused (``codex-rs/hooks/src/schema.rs``) and a few semantic rules on
top (``codex-rs/hooks/src/engine/output_parser.rs``). A response it cannot parse is logged as invalid and the hook is
treated as failed, which fails open: the shared Claude deny envelope carried a ``reason`` key Codex rejects, and the
command ran (268-research-20). These tests hold every adapter response to the generated JSON schema of its event
(``tests/fixtures/codex_hooks``) and to a port of the parser's rules. ``tests/test_codex_hook_parser_live.py`` runs the
real binary against the same responses.
"""
from __future__ import annotations

import ast
import importlib.util
import json
from pathlib import Path
from typing import Any

import jsonschema
import pytest

from nexus._hook_runtime import _io
from nexus._hook_runtime.codex_adapter import (
    ALLOWED_TOP_LEVEL,
    DEFAULT_DENY_REASON,
    EVENTS,
    CodexResponse,
    adapt,
    adapt_stdout,
    event_of,
)

ROOT = Path(__file__).resolve().parents[1]
SCHEMAS = ROOT / "tests/fixtures/codex_hooks"
EVENT_SCHEMA = {
    "PreToolUse": "pre-tool-use", "PermissionRequest": "permission-request", "PostToolUse": "post-tool-use",
    "PreCompact": "pre-compact", "PostCompact": "post-compact", "SessionStart": "session-start",
    "UserPromptSubmit": "user-prompt-submit", "SubagentStart": "subagent-start", "SubagentStop": "subagent-stop",
    "Stop": "stop", "Interrupt": "interrupt",
}


def _schema(event: str) -> dict[str, Any]:
    return json.loads((SCHEMAS / f"{EVENT_SCHEMA[event]}.command.output.schema.json").read_text())


def _lib() -> Any:
    """The shared routing guard module, whose ``deny_envelope`` is what failed open under Codex."""
    path = ROOT / "conexus/hooks/scripts/routing/_lib.py"
    spec = importlib.util.spec_from_file_location("routing_lib_for_codex_adapter", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _parser_verdict(event: str, stdout: str | None) -> str | None:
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
        jsonschema.validate(value, _schema(event))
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


def _assert_accepted(event: str, response: CodexResponse) -> None:
    verdict = _parser_verdict(event, response.stdout)
    assert verdict is None, (event, verdict, response.stdout)


# --- the shapes the existing hooks emit ---------------------------------------------------------------------------------


def test_the_shared_deny_envelope_is_the_failing_input_and_the_adapter_makes_it_a_deny() -> None:
    raw = _lib().deny_envelope("git push is refused here", "push refused")
    assert _parser_verdict("PreToolUse", raw) is not None, "the Claude envelope must remain invalid for Codex"
    response = adapt_stdout("PreToolUse", raw)
    _assert_accepted("PreToolUse", response)
    specific = json.loads(response.stdout)["hookSpecificOutput"]
    assert specific["permissionDecision"] == "deny"
    assert specific["permissionDecisionReason"] == "git push is refused here"
    assert "reason" not in specific
    assert "hookSpecificOutput.reason" in response.dropped


def test_io_permission_decision_deny_ask_and_allow() -> None:
    deny = adapt_stdout("PreToolUse", _io.permission_decision("PreToolUse", "deny", permission_decision_reason="no", reason="no"))
    _assert_accepted("PreToolUse", deny)
    assert json.loads(deny.stdout)["hookSpecificOutput"]["permissionDecision"] == "deny"
    # Codex has no ask and no bare allow: either would fail the hook and so let the call run, which for allow is the same
    # result and for ask is what the user would get without a hook. The response must still be parseable.
    for decision in ("ask", "allow"):
        response = adapt_stdout("PreToolUse", _io.permission_decision("PreToolUse", decision, permission_decision_reason="x"))
        _assert_accepted("PreToolUse", response)
        assert response.stdout is None or "permissionDecision" not in response.stdout
        assert f"permissionDecision:{decision}" in response.dropped


def test_a_deny_with_no_reason_stays_a_deny_with_the_default_reason() -> None:
    response = adapt("PreToolUse", {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny"}})
    _assert_accepted("PreToolUse", response)
    assert json.loads(response.stdout)["hookSpecificOutput"]["permissionDecisionReason"] == DEFAULT_DENY_REASON


def test_legacy_reason_becomes_the_deny_reason() -> None:
    response = adapt("PreToolUse", {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                                           "reason": "legacy words"}})
    _assert_accepted("PreToolUse", response)
    assert json.loads(response.stdout)["hookSpecificOutput"]["permissionDecisionReason"] == "legacy words"


def test_top_level_legacy_block_is_a_deny() -> None:
    response = adapt("PreToolUse", {"decision": "block", "reason": "stop"})
    _assert_accepted("PreToolUse", response)
    assert json.loads(response.stdout)["hookSpecificOutput"]["permissionDecision"] == "deny"


def test_pre_tool_use_drops_the_universal_fields_codex_refuses() -> None:
    response = adapt("PreToolUse", {"continue": False, "stopReason": "x", "suppressOutput": True, "systemMessage": "note",
                                    "hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext": "ctx"}})
    _assert_accepted("PreToolUse", response)
    body = json.loads(response.stdout)
    assert body["systemMessage"] == "note" and body["hookSpecificOutput"]["additionalContext"] == "ctx"
    assert not {"continue", "stopReason", "suppressOutput"} & body.keys()


def test_additional_context_envelope_for_each_event_that_carries_it() -> None:
    for event in ("SessionStart", "SubagentStart", "UserPromptSubmit", "PreToolUse", "PostToolUse"):
        response = adapt_stdout(event, _io.additional_context(event, "hello"))
        _assert_accepted(event, response)
        assert json.loads(response.stdout)["hookSpecificOutput"] == {"hookEventName": event, "additionalContext": "hello"}


def test_plain_text_becomes_context_where_codex_reads_context_and_is_dropped_elsewhere() -> None:
    for event in ("SessionStart", "SubagentStart", "UserPromptSubmit"):
        response = adapt_stdout(event, "plain words")
        _assert_accepted(event, response)
        assert json.loads(response.stdout)["hookSpecificOutput"]["additionalContext"] == "plain words"
    # A Stop hook whose stdout is not JSON fails in Codex ("invalid stop hook JSON output"): never pass text through.
    for event in ("Stop", "SubagentStop", "PreCompact", "PostCompact", "PreToolUse", "PermissionRequest"):
        response = adapt_stdout(event, "plain words")
        assert response.stdout is None, event
        _assert_accepted(event, response)


def test_compaction_hooks_can_carry_no_context() -> None:
    for event in ("PreCompact", "PostCompact"):
        response = adapt(event, {"systemMessage": "kept", "hookSpecificOutput": {"hookEventName": event, "additionalContext": "lost"}})
        _assert_accepted(event, response)
        assert json.loads(response.stdout) == {"systemMessage": "kept"}
        assert "hookSpecificOutput.additionalContext" in response.dropped


def test_stop_continuation_needs_a_reason_and_a_block_without_one_is_dropped() -> None:
    ok = adapt("Stop", {"decision": "block", "reason": "dispatch the reviews"})
    _assert_accepted("Stop", ok)
    assert json.loads(ok.stdout) == {"decision": "block", "reason": "dispatch the reviews"}
    bare = adapt("Stop", {"decision": "block"})
    _assert_accepted("Stop", bare)
    assert bare.stdout is None and "decision:block" in bare.dropped
    spaces = adapt("SubagentStop", {"decision": "block", "reason": "   "})
    assert spaces.stdout is None


def test_stop_keeps_continue_false_because_it_ends_the_session_by_design() -> None:
    response = adapt("Stop", {"continue": False, "stopReason": "done"})
    _assert_accepted("Stop", response)
    assert json.loads(response.stdout) == {"continue": False, "stopReason": "done"}


def test_user_prompt_submit_block_and_a_reason_without_a_block() -> None:
    block = adapt("UserPromptSubmit", {"decision": "block", "reason": "no"})
    _assert_accepted("UserPromptSubmit", block)
    assert json.loads(block.stdout) == {"decision": "block", "reason": "no"}
    stray = adapt("UserPromptSubmit", {"reason": "orphan", "hookSpecificOutput": {"hookEventName": "UserPromptSubmit",
                                                                              "additionalContext": "c"}})
    _assert_accepted("UserPromptSubmit", stray)
    assert "reason" not in json.loads(stray.stdout)


def test_permission_request_keeps_behavior_and_message_and_drops_the_reserved_fields() -> None:
    response = adapt_stdout("PermissionRequest", _io.permission_request("allow"))
    _assert_accepted("PermissionRequest", response)
    assert json.loads(response.stdout)["hookSpecificOutput"]["decision"] == {"behavior": "allow"}
    rich = adapt("PermissionRequest", {"continue": False, "hookSpecificOutput": {
        "hookEventName": "PermissionRequest",
        "decision": {"behavior": "deny", "message": "no", "interrupt": True, "updatedInput": {"a": 1}, "updatedPermissions": []}}})
    _assert_accepted("PermissionRequest", rich)
    assert json.loads(rich.stdout)["hookSpecificOutput"]["decision"] == {"behavior": "deny", "message": "no"}


def test_post_tool_use_drops_the_updated_mcp_output_and_suppress_output() -> None:
    response = adapt("PostToolUse", {"suppressOutput": True, "decision": "block", "reason": "r", "hookSpecificOutput": {
        "hookEventName": "PostToolUse", "additionalContext": "c", "updatedMCPToolOutput": {"x": 1}}})
    _assert_accepted("PostToolUse", response)
    body = json.loads(response.stdout)
    assert body == {"decision": "block", "reason": "r", "hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": "c"}}


def test_session_end_has_no_response_and_interrupt_only_a_message() -> None:
    assert adapt("SessionEnd", {"systemMessage": "x"}).stdout is None
    interrupt = adapt("Interrupt", {"systemMessage": "x", "continue": False})
    _assert_accepted("Interrupt", interrupt)
    assert json.loads(interrupt.stdout) == {"systemMessage": "x"}


def test_nothing_to_say_is_no_output() -> None:
    for event in sorted(EVENTS):
        assert adapt(event, {}).stdout is None
        assert adapt(event, None).stdout is None
        assert adapt_stdout(event, None).stdout is None
        assert adapt_stdout(event, "   \n").stdout is None


def test_garbage_input_never_raises_and_never_emits_something_codex_refuses() -> None:
    garbage: list[Any] = [[], "[1]", "{", 3, {"hookSpecificOutput": "x"}, {"hookSpecificOutput": {"additionalContext": 7}},
                          {"decision": {"a": 1}, "reason": 4}, {"continue": "no"}, {"systemMessage": None}]
    for event in sorted(EVENTS):
        for item in garbage:
            response = adapt(event, item) if not isinstance(item, str) else adapt_stdout(event, item)
            assert _parser_verdict(event, response.stdout) is None, (event, item, response.stdout)


def test_unknown_event_emits_nothing() -> None:
    response = adapt("Notification", {"systemMessage": "x"})
    assert response.stdout is None and response.dropped == ("event:Notification",)


def test_the_event_comes_from_the_codex_payload_then_from_the_envelope() -> None:
    assert event_of({"hook_event_name": "Stop"}, None) == "Stop"
    assert event_of(None, {"hookSpecificOutput": {"hookEventName": "SessionStart"}}) == "SessionStart"
    assert event_of({"hook_event_name": "Stop"}, {"hookSpecificOutput": {"hookEventName": "SessionStart"}}) == "Stop"
    assert event_of(None, None) is None


def test_every_event_the_schemas_describe_is_adapted() -> None:
    from_schemas = {p.name.split(".")[0] for p in SCHEMAS.glob("*.command.output.schema.json")}
    assert from_schemas == set(EVENT_SCHEMA.values()), from_schemas
    assert set(EVENT_SCHEMA) | {"SessionEnd"} == EVENTS


def test_the_allowlist_matches_the_generated_schema_of_each_event() -> None:
    """An event's allowed top-level keys are the schema's properties: a Codex field added to the schema must be a decision here."""
    for event, name in EVENT_SCHEMA.items():
        props = set(json.loads((SCHEMAS / f"{name}.command.output.schema.json").read_text())["properties"])
        assert ALLOWED_TOP_LEVEL[event] <= props, (event, ALLOWED_TOP_LEVEL[event] - props)
        assert "systemMessage" in ALLOWED_TOP_LEVEL[event]


def test_the_adapter_module_is_stdlib_only() -> None:
    tree = ast.parse((ROOT / "src/nexus/_hook_runtime/codex_adapter.py").read_text())
    roots = {n.names[0].name.split(".")[0] for n in tree.body if isinstance(n, ast.Import)}
    roots |= {n.module.split(".")[0] for n in tree.body if isinstance(n, ast.ImportFrom) and n.module and n.level == 0}
    assert roots <= {"__future__", "json", "dataclasses", "collections", "typing"}, roots
