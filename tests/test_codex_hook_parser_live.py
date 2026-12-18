# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: plugin
# guards: nexus-c6t9v.2.4, nexus-c6t9v.2.5, nexus-c6t9v.1.9; src/nexus/_hook_runtime/codex_adapter.py
# class: U
"""Every response the adapter emits goes through the real Codex hook parser (RDR-268 Step 11, gate round 2 Significant 5).

A scripted model and a throwaway ``CODEX_HOME`` drive the real binary (tests/_codex_hook_harness.py). Each case makes a hook
print an adapter response and fails when Codex logs an invalid-output entry for it. The controls print the raw Claude
envelope and need Codex to refuse it: that is the failure the adapter exists for (268-research-20), and a control that stopped
failing would mean the detector had gone blind. Without a Codex binary these tests skip, and the last test fails a run that
skipped them where ``NX_CODEX_GATE_REQUIRED=1`` says a binary is required.
"""
from __future__ import annotations

import importlib.util
import json
import os
import sys
from pathlib import Path
from typing import Any

import pytest

from nexus._hook_runtime import _io
from nexus._hook_runtime.codex_adapter import adapt, adapt_stdout
from tests._codex_hook_harness import Lab, answer, exec_command_call

ROOT = Path(__file__).resolve().parents[1]
_ran: list[str] = []


def _locate() -> Path | None:
    spec = importlib.util.spec_from_file_location("nx_install_gate_for_hook_tests", ROOT / "scripts/codex/install_gate.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules.setdefault(spec.name, module)
    spec.loader.exec_module(module)
    try:
        return module.locate_codex()
    except module.GateAbort:
        return None


CODEX = _locate()
_WIN32 = pytest.mark.skipif(sys.platform == "win32", reason="the lab quotes its probe command for a POSIX shell")
pytestmark = [_WIN32]
#: On each live test and not on the module, so the last test still runs without a binary and can fail a run that required one.
needs_codex = pytest.mark.skipif(CODEX is None, reason="no Codex CLI (set NX_CODEX_BIN)")


@pytest.fixture(scope="module")
def lab(tmp_path_factory: pytest.TempPathFactory) -> Any:
    assert CODEX is not None
    instance = Lab(CODEX, tmp_path_factory.mktemp("codex-hook-lab"))
    yield instance
    instance.close()


def _clean(lab: Any) -> None:
    for event in ("SessionStart", "UserPromptSubmit", "PreToolUse", "Stop", "PreCompact", "PostCompact"):
        lab.say(event, None)


def _invalid(turn: Any) -> list[str]:
    return [e for e in turn.errors() if "invalid" in e]


@needs_codex
def test_the_lab_loads_the_hooks_trusted_and_a_clean_turn_runs_them_all(lab: Any) -> None:
    _clean(lab)
    turn = lab.turn("hello")
    _ran.append("clean")
    assert {h["eventName"] for h in turn.hooks} >= {"sessionStart", "userPromptSubmit", "stop"}
    assert turn.errors() == []
    assert all(h["status"] == "completed" for h in turn.hooks)
    # The payloads the hooks in the package read: the fields of the generated input schemas.
    start = lab.payloads("SessionStart")[0]
    assert start["source"] == "startup" and start["hook_event_name"] == "SessionStart"
    assert set(lab.payloads("UserPromptSubmit")[0]) >= {"session_id", "turn_id", "prompt", "cwd", "model"}


@needs_codex
def test_session_start_context_reaches_the_model_and_is_not_invalid(lab: Any) -> None:
    _clean(lab)
    lab.say("SessionStart", adapt_stdout("SessionStart", _io.additional_context("SessionStart", "CODEX_CANARY_START")).stdout)
    thread = lab.start()  # a new thread: SessionStart runs with its first turn
    turn = lab.turn("go")
    _ran.append("session-start")
    assert thread and _invalid(turn) == []
    assert "CODEX_CANARY_START" in turn.model_text()


@needs_codex
def test_the_claude_session_start_envelope_with_a_reason_key_is_invalid_for_codex(lab: Any) -> None:
    """Control: the detector sees an invalid response."""
    _clean(lab)
    lab.say("SessionStart", json.dumps({"reason": "x", "hookSpecificOutput": {"hookEventName": "SessionStart",
                                                                           "additionalContext": "CODEX_CANARY_RAW"}}))
    lab.start()
    turn = lab.turn("go")
    _ran.append("control-start")
    assert any("invalid session start JSON output" in e for e in turn.errors()), turn.hooks
    assert "CODEX_CANARY_RAW" not in turn.model_text()


@needs_codex
def test_user_prompt_submit_context_and_a_block(lab: Any) -> None:
    _clean(lab)
    lab.say("UserPromptSubmit", adapt("UserPromptSubmit", {"hookSpecificOutput": {"hookEventName": "UserPromptSubmit",
                                                                                  "additionalContext": "CODEX_CANARY_PROMPT"}}).stdout)
    turn = lab.turn("hello")
    assert _invalid(turn) == [] and "CODEX_CANARY_PROMPT" in turn.model_text()
    lab.say("UserPromptSubmit", adapt("UserPromptSubmit", {"decision": "block", "reason": "not today"}).stdout)
    blocked = lab.turn("hello again", [answer("never asked")])
    _ran.append("user-prompt")
    assert _invalid(blocked) == []
    assert [h["status"] for h in blocked.runs("userPromptSubmit")] == ["blocked"]
    _clean(lab)


def _guarded_command(lab: Any, name: str) -> Path:
    path = lab.work / name
    path.unlink(missing_ok=True)
    return path


@needs_codex
def test_the_adapted_deny_stops_the_command_and_the_raw_claude_deny_does_not(lab: Any) -> None:
    routing = importlib.util.spec_from_file_location("routing_lib_live", ROOT / "conexus/hooks/scripts/routing/_lib.py")
    assert routing and routing.loader
    lib = importlib.util.module_from_spec(routing)
    routing.loader.exec_module(lib)
    raw = lib.deny_envelope("git push is refused here", "push refused")
    _clean(lab)

    # Control (268-research-20): the shared envelope carries a legacy key Codex refuses, and the command runs.
    sentinel = _guarded_command(lab, "ran-raw")
    lab.say("PreToolUse", raw)
    turn = lab.turn("do it", [exec_command_call(f"touch {sentinel}", lab.work)], [answer("done")])
    assert any("invalid pre-tool-use JSON output" in e for e in turn.errors()), turn.hooks
    assert sentinel.exists(), "the raw Claude deny must fail open under Codex (this is why the adapter exists)"

    # The adapter's deny: accepted, and the command does not run.
    sentinel = _guarded_command(lab, "ran-adapted")
    lab.say("PreToolUse", adapt_stdout("PreToolUse", raw).stdout)
    turn = lab.turn("do it", [exec_command_call(f"touch {sentinel}", lab.work)], [answer("done")])
    _ran.append("deny")
    assert _invalid(turn) == [], turn.errors()
    assert not sentinel.exists(), "the adapted deny must stop the command"
    assert [h["status"] for h in turn.runs("preToolUse")] == ["blocked"]
    _clean(lab)


@needs_codex
def test_a_stop_hook_continues_the_turn_once_with_the_reason(lab: Any) -> None:
    _clean(lab)
    instruction = "CODEX_CANARY_CONTINUE dispatch the reviews"
    lab.say("Stop", adapt("Stop", {"decision": "block", "reason": instruction}).stdout, once=True)
    turn = lab.turn("finish", [answer("first answer")], [answer("second answer")])
    _ran.append("stop")
    assert _invalid(turn) == []
    assert [h["status"] for h in turn.runs("stop")] == ["blocked", "completed"]
    assert len(turn.requests) == 2 and instruction in json.dumps(turn.requests[1])
    stops = lab.payloads("Stop")
    assert [p["stop_hook_active"] for p in stops[-2:]] == [False, True]


@needs_codex
def test_compaction_hooks_accept_the_adapter_and_session_start_reports_the_compact_source(lab: Any) -> None:
    _clean(lab)
    lab.say("PreCompact", adapt("PreCompact", {"systemMessage": "checkpoint written"}).stdout)
    lab.say("PostCompact", adapt("PostCompact", {"systemMessage": "compacted"}).stdout)
    lab.say("SessionStart", adapt("SessionStart", {"hookSpecificOutput": {
        "hookEventName": "SessionStart", "additionalContext": "CODEX_CANARY_COMPACT"}}).stdout)
    compacted = lab.compact()
    follow = lab.turn("after compaction")
    _ran.append("compact")
    assert _invalid(compacted) == [] and _invalid(follow) == []
    names = {h["eventName"] for h in compacted.hooks}
    assert {"preCompact", "postCompact"} <= names, compacted.hooks
    sources = [p["source"] for p in lab.payloads("SessionStart")]
    assert "compact" in sources, sources  # SessionStart fires after compaction (RDR-268 Step 7 API verification)
    _clean(lab)


@needs_codex
def test_the_session_start_handlers_compact_output_is_accepted_and_the_checkpoint_survives(
        lab: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Not the adapter's canned output: what ``codex_session_start.run`` prints for source ``compact``, with a checkpoint to restore."""
    from nexus.hooks import codex_binding, codex_checkpoint, codex_session_start  # noqa: PLC0415 -- the handlers under test

    def no_engine(timeout: float) -> object:
        raise OSError("no engine in this test")

    monkeypatch.setattr(codex_binding, "identity_client", no_engine)
    monkeypatch.setattr(codex_binding, "memory_store", no_engine)
    monkeypatch.setenv("NEXUS_CONFIG_DIR", str(tmp_path / "nx"))
    monkeypatch.delenv("PLUGIN_ROOT", raising=False)
    monkeypatch.delenv("CLAUDE_PLUGIN_ROOT", raising=False)
    thread = "019b7c2e-4a10-7c11-8d3e-5f6a7b8c9d01"
    git = {("git", "rev-parse", "--abbrev-ref", "HEAD"): "feature/live-canary\n"}
    codex_checkpoint.write({"session_id": thread, "trigger": "auto", "cwd": str(tmp_path)},
                           probe=lambda argv, cwd, timeout: git.get(tuple(argv)))
    result = codex_session_start.run({"session_id": thread, "source": "compact", "hook_event_name": "SessionStart"})
    assert result.stdout is not None and "feature/live-canary" in result.stdout
    _clean(lab)
    lab.say("SessionStart", result.stdout)
    compacted = lab.compact()
    follow = lab.turn("after compaction")
    _ran.append("handler-start-compact")
    assert _invalid(compacted) == [] and _invalid(follow) == [], (compacted.errors(), follow.errors())
    assert "compact" in [p["source"] for p in lab.payloads("SessionStart")]
    _clean(lab)


@needs_codex
def test_the_stop_handlers_block_for_an_edit_turn_with_no_review_continues_the_real_turn(
        lab: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """What ``codex_stop_review.run`` prints for a turn that edited with apply_patch and ran no review, through the real parser."""
    from nexus.hooks import codex_stop_review  # noqa: PLC0415 -- the handler under test

    monkeypatch.setenv("NEXUS_CONFIG_DIR", str(tmp_path / "nx"))
    monkeypatch.setenv("NX_CODEX_REQUIRE_REVIEWS", "1")
    thread, turn_id = "019b7c2e-4a10-7c11-8d3e-5f6a7b8c9d01", "019b7c2e-5000-7c11-8d3e-000000000001"
    edit = {"type": "response_item", "payload": {
        "type": "custom_tool_call", "name": "apply_patch", "call_id": "c", "input": "*** Begin Patch\n*** End Patch\n",
        "internal_chat_message_metadata_passthrough": {"turn_id": turn_id}}}
    rollout = tmp_path / "rollout.jsonl"
    rollout.write_text(json.dumps(edit) + "\n", encoding="utf-8")
    result = codex_stop_review.run({"session_id": thread, "turn_id": turn_id, "transcript_path": str(rollout), "hook_event_name": "Stop",
                                    "stop_hook_active": False, "last_assistant_message": "done", "cwd": str(tmp_path), "model": "m"})
    assert result.stdout is not None and json.loads(result.stdout)["decision"] == "block"
    reason = json.loads(result.stdout)["reason"]
    _clean(lab)
    lab.say("Stop", result.stdout, once=True)
    turn = lab.turn("finish", [answer("first answer")], [answer("second answer")])
    _ran.append("handler-stop-block")
    assert _invalid(turn) == [], turn.errors()
    assert [h["status"] for h in turn.runs("stop")] == ["blocked", "completed"]
    assert len(turn.requests) == 2 and json.dumps(reason)[1:-1] in json.dumps(turn.requests[1])  # the request is JSON, so the reason's quotes are escaped there
    _clean(lab)


def test_the_live_cases_ran(request: pytest.FixtureRequest) -> None:
    live = {"clean": "test_the_lab_loads_the_hooks_trusted_and_a_clean_turn_runs_them_all",
            "session-start": "test_session_start_context_reaches_the_model_and_is_not_invalid",
            "control-start": "test_the_claude_session_start_envelope_with_a_reason_key_is_invalid_for_codex",
            "user-prompt": "test_user_prompt_submit_context_and_a_block",
            "deny": "test_the_adapted_deny_stops_the_command_and_the_raw_claude_deny_does_not",
            "stop": "test_a_stop_hook_continues_the_turn_once_with_the_reason",
            "compact": "test_compaction_hooks_accept_the_adapter_and_session_start_reports_the_compact_source",
            "handler-start-compact": "test_the_session_start_handlers_compact_output_is_accepted_and_the_checkpoint_survives",
            "handler-stop-block": "test_the_stop_handlers_block_for_an_edit_turn_with_no_review_continues_the_real_turn"}
    expected = set(live)
    if CODEX is None:
        assert os.environ.get("NX_CODEX_GATE_REQUIRED") != "1", "NX_CODEX_GATE_REQUIRED=1 and no Codex CLI was found"
        pytest.skip(f"no Codex CLI: skipped {len(expected)} live hook cases")
    # What runs on another xdist worker cannot be seen from this one, so assert what any worker can: each live case is collected
    # here, once, and nothing but the binary check and the platform mark can skip it.
    collected = [i for i in request.session.items if i.path == Path(__file__) and i.originalname in live.values()]
    missing = sorted(c for c, name in live.items() if not any(i.originalname == name for i in collected))
    assert not missing, f"live cases not collected: {missing}"
    assert len(collected) == len(expected), [i.nodeid for i in collected]
    allowed = [needs_codex.mark, _WIN32.mark]
    extra = {i.name: [m.kwargs.get("reason", m.name) for m in i.iter_markers() if m.name in {"skip", "skipif", "xfail"} and m not in allowed]
             for i in collected}
    extra = {name: marks for name, marks in extra.items() if marks}
    assert not extra, f"live cases with a skip or xfail mark beyond the binary and platform checks: {extra}"
    if os.environ.get("PYTEST_XDIST_WORKER"):
        # Another worker may hold the cases this one did not run: only an unknown name is wrong here.
        assert set(_ran) <= expected, f"unexpected cases: {sorted(set(_ran) - expected)}"
        return
    assert set(_ran) == expected, f"cases that did not complete: {sorted(expected - set(_ran))}"


@needs_codex
def test_nx_hook_resolves_on_the_path_codex_gives_hooks(tmp_path: Path) -> None:
    """The hooks are ``nx-hook ...`` commands. Codex runs a hook command through the user's login shell with the environment it
    was started with, so the PATH of the hook is the PATH of Codex plus what the login profile adds. A fake ``nx-hook`` in a
    directory only the Codex process was given must resolve from inside a hook that Codex itself runs."""
    assert CODEX is not None
    bin_dir = tmp_path / "only-codex-has-this" / "bin"
    bin_dir.mkdir(parents=True)
    fake = bin_dir / "nx-hook"
    fake.write_text("#!/bin/sh\nexit 0\n")
    fake.chmod(0o755)
    seen = tmp_path / "seen"
    seen.mkdir()
    command = f'command -v nx-hook > "{seen}/which.txt"; printf %s "$PATH" > "{seen}/path.txt"'
    lab = Lab(CODEX, tmp_path / "lab", path_prefix=bin_dir,
              extra_hooks={"SessionStart": [{"hooks": [{"type": "command", "timeout": 10, "command": command}]}]})
    try:
        lab.start()
        turn = lab.turn("go")
    finally:
        lab.close()
    assert [h["status"] for h in turn.runs("sessionStart")] == ["completed"], turn.hooks
    assert (seen / "which.txt").read_text().strip() == str(fake), "Codex's PATH reaches the hook"
    assert str(bin_dir) in (seen / "path.txt").read_text().split(os.pathsep)
