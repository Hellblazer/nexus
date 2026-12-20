# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: plugin
# guards: nexus-c6t9v.1.9, nexus-c6t9v.2.11, nexus-c6t9v.2.12; scripts/build_codex_plugins.py, scripts/codex/hooks.json, codex/conexus/hooks/
"""The Codex package declares its hooks explicitly, and every declaration is one Codex 0.177.4 loads (RDR-268 Step 4, Step 7).

An Agent Plugins package has no default ``hooks/hooks.json`` (H1): the hooks reach Codex only through
``extensions["com.openai"].hooks`` in ``plugin.json`` (``codex-rs/core-plugins/src/agent_plugin_manifest.rs``). The handler
fields are those of ``codex-rs/protocol/src/hooks.rs`` (``HookHandlerConfig``): an unknown field is refused, a ``timeout`` is a whole
number of seconds, and ``additionalContextLimit`` is a token count. ``tests/test_codex_hook_parser_live.py`` and the install gate
(``scripts/codex/install_gate.py``) load the rendered file in a real Codex.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from nexus import tuple_sender
from nexus._hook_runtime.entry import VERB_TABLE
from nexus.hooks.codex_session_start import SESSION_CONTEXT_MAX_BYTES
from nexus.mcp import mail_peek

ROOT = Path(__file__).resolve().parents[1]
CODEX = ROOT / "codex"
EVENTS = {"SessionStart", "UserPromptSubmit", "PreToolUse", "PreCompact", "Stop", "SessionEnd"}
COMMAND_FIELDS = {"type", "command", "commandWindows", "timeout", "async", "statusMessage", "onFailure", "additionalContextLimit"}
MCP_FIELDS = {"type", "server", "tool", "input", "timeout", "statusMessage", "onFailure", "additionalContextLimit"}
SESSION_END_CAP_S = 3  # codex-rs/hooks/src/events/session_end.rs clamps a SessionEnd hook to 1-3 s


def _hooks() -> dict:
    return json.loads((CODEX / "conexus/hooks/hooks.json").read_text(encoding="utf-8"))


def _handlers() -> list[tuple[str, dict]]:
    return [(event, handler) for event, groups in _hooks()["hooks"].items() for group in groups for handler in group["hooks"]]


def test_the_rendered_manifest_declares_the_hooks_file_and_it_is_a_regular_file_inside_the_plugin() -> None:
    manifest = json.loads((CODEX / "conexus/plugin.json").read_text(encoding="utf-8"))
    declared = manifest["extensions"]["com.openai"]["hooks"]
    assert declared == "./hooks/hooks.json"
    target = (CODEX / "conexus" / declared).resolve()
    assert target.is_relative_to((CODEX / "conexus").resolve()) and target.is_file() and not target.is_symlink()
    assert set(manifest) <= {"$schema", "name", "version", "description", "author", "homepage", "repository", "license", "keywords",
                            "extensions"}, "Codex refuses a root field it does not know"


@pytest.mark.parametrize("name", ["sn", "conexus-prose-edit"])
def test_the_other_packages_declare_no_hooks(name: str) -> None:
    assert "extensions" not in json.loads((CODEX / name / "plugin.json").read_text(encoding="utf-8"))
    assert not (CODEX / name / "hooks").exists()


def test_the_hooks_file_names_exactly_the_events_this_package_handles() -> None:
    assert set(_hooks()["hooks"]) == EVENTS
    assert set(_hooks()) <= {"description", "hooks"}
    assert "PostCompact" not in _hooks()["hooks"], "PostCompact cannot carry context and nothing here needs it"


def test_every_handler_has_only_fields_codex_reads_and_an_explicit_whole_second_timeout() -> None:
    seen = 0
    for event, handler in _handlers():
        allowed = COMMAND_FIELDS if handler["type"] == "command" else MCP_FIELDS
        assert set(handler) <= allowed, (event, set(handler) - allowed)
        assert isinstance(handler["timeout"], int) and not isinstance(handler["timeout"], bool) and handler["timeout"] > 0, event
        assert handler.get("onFailure", "continue") == "continue", f"{event}: a hook here fails open"
        seen += 1
    assert seen == 6


def test_command_hooks_run_the_codex_flavoured_nx_hook_verbs() -> None:
    verbs = {}
    for event, handler in _handlers():
        if handler["type"] != "command":
            continue
        words = handler["command"].split()
        assert words[0] == "nx-hook" and words[-1] == "--codex" and "commandWindows" not in handler, handler
        assert words[1] in VERB_TABLE, f"{words[1]} is not a verb of this CLI"
        verbs[event] = words[1]
    assert verbs == {"SessionStart": "codex-session-start", "PreToolUse": "codex-git-guard", "PreCompact": "codex-compact",
                     "Stop": "codex-stop-review", "SessionEnd": "codex-session-end"}


def test_the_prompt_hook_is_the_argument_free_mailbox_peek_tool_with_a_whole_second_budget() -> None:
    (prompt,) = [h for e, h in _handlers() if e == "UserPromptSubmit"]
    assert (prompt["type"], prompt["server"], prompt["tool"], prompt["input"]) == ("mcp_tool", "nexus", "mailbox_peek", {})
    # The decision was 2.5 s; Codex counts whole seconds, so the hook declares 3 s. The tool bounds its own engine read at 1.5 s.
    assert prompt["timeout"] == 3
    # The sender-lookup allowance comes after the engine read (mail_peek docstring, "Time"): the read and the lookups fit the hook's budget.
    assert mail_peek.READ_DEADLINE_S + tuple_sender.SENDER_LOOKUP_S < prompt["timeout"]


def test_session_end_fits_the_cap_and_session_start_may_carry_what_the_hook_prints() -> None:
    by_event = {e: h for e, h in _handlers()}
    assert by_event["SessionEnd"]["timeout"] <= SESSION_END_CAP_S
    # 2,500 tokens is Codex's default and spills longer context to a file: the limit must cover the hook's own bound at 3 bytes a token.
    assert by_event["SessionStart"]["additionalContextLimit"] * 3 >= SESSION_CONTEXT_MAX_BYTES


def test_the_package_ships_the_guidance_the_session_start_hook_reads() -> None:
    assert (CODEX / "conexus/hooks/mail-wake.md").read_bytes() == (ROOT / "scripts/codex/mail-wake.md").read_bytes()
    assert (CODEX / "conexus/hooks/guidance.md").read_text(encoding="utf-8") == (ROOT / "scripts/codex/guidance.md").read_text(
        encoding="utf-8")


def test_the_claude_plugin_registers_none_of_this() -> None:
    claude = (ROOT / "conexus/hooks/hooks.json").read_text(encoding="utf-8")
    assert "codex" not in claude and "--codex" not in claude


def test_the_render_is_the_committed_tree(tmp_path: Path) -> None:
    subprocess.run([sys.executable, str(ROOT / "scripts/build_codex_plugins.py"), "--output", str(tmp_path), "--skip-ref-check"],
                   cwd=tmp_path, check=True)
    for rel in ("conexus/plugin.json", "conexus/hooks/hooks.json", "conexus/hooks/guidance.md", "conexus/hooks/mail-wake.md"):
        assert (tmp_path / "codex" / rel).read_bytes() == (CODEX / rel).read_bytes(), rel


def test_no_rendered_text_says_codex_runs_no_hook_that_the_package_registers() -> None:
    """The package registers hooks, so the guidance in every skill cannot say hook events do not apply or that Codex runs no start
    hook; it says what the six hooks do and that an untrusted one is skipped silently."""
    stale = ("hook events, channels and automatic session cleanup do not apply", "Codex runs no start hook", "runs no start hook")
    offenders = [str(p.relative_to(ROOT)) for p in (ROOT / "codex").rglob("*.md") if any(s in p.read_text(encoding="utf-8") for s in stale)]
    assert offenders == []
    guidance = (ROOT / "codex" / "conexus" / "hooks" / "guidance.md").read_text(encoding="utf-8")
    for needle in ("six Codex hooks", "threads-board entry", "mail notice", "checkpoint", "NX_CODEX_REQUIRE_REVIEWS=1", "/hooks",
                   "without a message", "nx doctor"):
        assert needle in guidance, needle
