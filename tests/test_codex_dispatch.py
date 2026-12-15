# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: plugin
# guards: nexus-hxa24; scripts/build_codex_plugins.py sub-agent dispatch translation
# class: U
"""Claude's Agent-tool dispatch becomes Codex spawn_agent plus wait_agent in the rendered skills."""
from __future__ import annotations

from pathlib import Path
import re
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import build_codex_plugins as builder  # noqa: E402

TREE = ROOT / "codex"
ROLES = {"developer": ("conexus", "do not call the Serena tools (`mcp__serena__*`)"),
         "line-editor": ("conexus-prose-edit", "use only the read, search and file-listing tools and change nothing")}


def test_role_dispatch_becomes_an_independent_spawn_with_the_role_skill_and_restrictions() -> None:
    text = "Dispatch the **developer** agent (Agent tool, `subagent_type: conexus:developer`) with the following relay. Go."
    out = builder.translate(text, ROLES)
    assert "Agent tool" not in out and "subagent_type" not in out
    assert "`spawn_agent`" in out and '`fork_turns` set to `"none"`' in out
    assert "begins `$conexus:developer`" in out and "`wait_agent`" in out
    assert ROLES["developer"][1] in out
    assert out.endswith("carries the following relay. Go.")


def test_a_prose_edit_role_names_its_own_plugin_and_read_only_restriction() -> None:
    text = ("4. Dispatch the `line-editor` agent with the Agent tool (`subagent_type` `conexus-prose-edit:line-editor`, "
            "`run_in_background` false). The prompt is the text after `DISPATCH=`.")
    out = builder.translate(text, ROLES)
    assert "`$conexus-prose-edit:line-editor`" in out and ROLES["line-editor"][1] in out
    assert "The `message` is that role line, then the text after" in out


def test_a_dispatch_with_no_role_still_forks_nothing() -> None:
    out = builder.translate("Use the Agent tool with `subagent_type=\"general-purpose\"`. Go.", ROLES)
    assert '`fork_turns` set to `"none"`' in out and "`wait_agent`" in out and "Agent tool" not in out


def _skill_text(plugin: str, skill: str) -> str:
    return (TREE / plugin / "skills" / skill / "SKILL.md").read_text(encoding="utf-8")


@pytest.mark.parametrize(("skill", "role"), [
    ("implement", "developer"), ("review-code", "code-review-expert"),
    ("debug", "debugger"), ("test-validate", "test-validator"),
])
def test_command_skills_dispatch_their_role_through_spawn_agent(skill: str, role: str) -> None:
    text = _skill_text("conexus", skill)
    assert f"begins `$conexus:{role}`" in text
    assert '`fork_turns` set to `"none"`' in text and "`wait_agent`" in text


def test_role_skills_state_their_tool_restrictions() -> None:
    assert "do not call the Serena tools" in _skill_text("conexus", "code-review-expert")
    assert "Context7" in _skill_text("conexus", "test-validator")
    assert "change nothing" in _skill_text("conexus-prose-edit", "line-editor")


def test_no_rendered_file_names_the_claude_agent_tool() -> None:
    scanned = 0
    for path in TREE.rglob("*"):
        if path.is_file() and "__pycache__" not in path.parts:
            text = path.read_text(encoding="utf-8", errors="ignore")
            scanned += 1
            assert not re.search(r"\bAgent tool\b|subagent_type", text), path
    assert scanned > 100
