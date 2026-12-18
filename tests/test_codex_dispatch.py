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
ROLES: dict[str, tuple[str, ...]] = {"developer": ("conexus", "do not call the Serena tools (`mcp__serena__*`)"),
         "line-editor": ("conexus-prose-edit", "use only the read, search and file-listing tools and change nothing")}


def test_role_dispatch_becomes_an_independent_spawn_with_the_role_skill_and_restrictions() -> None:
    text = "Dispatch the **developer** agent (Agent tool, `subagent_type: conexus:developer`) with the following relay. Go."
    out = builder.translate(text, ROLES)
    assert "Agent tool" not in out and "subagent_type" not in out
    assert "`spawn_agent`" in out and '`fork_turns` set to `"none"`' in out
    assert "tell the child to open and follow the `conexus:developer` role skill" in out and "`wait_agent`" in out
    assert ROLES["developer"][1] in out
    assert out.endswith("carries the following relay. Go.")


def test_a_prose_edit_role_names_its_own_plugin_and_read_only_restriction() -> None:
    text = ("4. Dispatch the `line-editor` agent with the Agent tool (`subagent_type` `conexus-prose-edit:line-editor`, "
            "`run_in_background` false). The prompt is the text after `DISPATCH=`.")
    out = builder.translate(text, ROLES)
    assert "`conexus-prose-edit:line-editor` role skill" in out and ROLES["line-editor"][1] in out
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
    assert f"open and follow the `conexus:{role}` role skill" in text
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


TASK_NAME = re.compile(r"[a-z0-9_]+")
EXAMPLE = re.compile(r"ends with the round number, `([^`]+)` for the first dispatch")


@pytest.mark.parametrize("role", ["code-review-expert", "architect-planner", "developer", "line-editor"])
def test_the_task_name_a_dispatch_suggests_is_one_codex_accepts_and_is_not_the_role_alone(role: str) -> None:
    """Codex takes a task_name of lowercase letters, digits and underscores (protocol/src/agent_path.rs) and
    refuses a name an earlier child still holds, so the text asks for a per-dispatch suffix."""
    roles = {role: ("conexus", "no tool restrictions")}
    out = builder.translate(f"Dispatch the **{role}** agent (Agent tool, `subagent_type: conexus:{role}`) with the following relay. Go.", roles)
    example = EXAMPLE.search(out)
    assert example, out
    assert TASK_NAME.fullmatch(example[1]), example[1]
    assert example[1] != role.replace("-", "_"), "the bare role name collides on the second dispatch"
    # the first dispatch is round 1: a name that says round 2 collides with the confirmation pass
    assert example[1].endswith("_r1"), example[1]
    assert "_r2" in out and "never reuse" in out
    assert "round2" not in out


def test_every_rendered_task_name_example_is_valid() -> None:
    found = 0
    for path in TREE.rglob("SKILL.md"):
        for example in EXAMPLE.findall(path.read_text(encoding="utf-8")):
            found += 1
            assert TASK_NAME.fullmatch(example), (path, example)
    assert found >= 11


def test_no_rendered_text_says_wait_agent_returns_the_reply() -> None:
    """wait_agent wakes on a message, user input or its timeout and returns no content (multi_agents_v2/wait.rs)."""
    scanned = 0
    for path in list(TREE.rglob("*.md")) + [ROOT / "scripts" / "codex" / "guidance.md"]:
        text = path.read_text(encoding="utf-8")
        scanned += 1
        assert not re.search(r"wait_agent`? (for the result|returns its reply)", text), path
    assert scanned > 100


def test_the_child_is_told_to_open_the_role_skill_because_spawn_does_not_inject_it() -> None:
    text = _skill_text("conexus", "review-code")
    assert "role skill" in text and "reads no `$skill` mention" in text
    # the parent passes the SKILL.md path from its own skill list instead of leaving the child to find it
    assert "the path of that skill's SKILL.md from your own skill list" in text


def test_no_rendered_text_names_round_two_as_the_example_for_a_first_dispatch() -> None:
    scanned = 0
    for path in list(TREE.rglob("*.md")) + [ROOT / "scripts" / "codex" / "guidance.md"]:
        scanned += 1
        assert "round2" not in path.read_text(encoding="utf-8"), path
    assert scanned > 100


def test_the_guidance_every_skill_carries_says_to_end_the_turn_after_asking_the_user() -> None:
    """request_user_input_async returns {"accepted":true} at once (handlers/request_user_input_async.rs): a skill written
    for a blocking question needs to be told the answer comes in the next turn."""
    text = _skill_text("conexus", "review-code")
    assert '`request_user_input_async` returns `{"accepted":true}` at once' in text
    assert "end your turn and wait" in text


def test_the_guidance_says_what_to_do_when_the_question_tool_is_not_listed() -> None:
    """request_user_input_async is registered only when the model catalog lists it and the root is not capability
    restricted (spec_plan.rs): without it the skill asks in plain text and ends the turn."""
    text = _skill_text("conexus", "review-code")
    assert "If `request_user_input_async` is not in your tool list, ask in plain text and end your turn" in text


# --- agent profiles (nexus-c6t9v.2.6, .2.7): spawn_agent's `agent_type` names the installed profile ------------------------

AGENT_TYPE = re.compile(r"`agent_type` set to `(nexus-[\w-]+)`")


PROFILE_BRANCH = re.compile(r"When `spawn_agent` lists the `(nexus-[\w-]+)` agent type(.*?)When `spawn_agent` does not list it(.*?)Either way", re.S)


def test_a_role_dispatch_names_the_profile_and_keeps_the_role_skill_as_the_fallback() -> None:
    out = builder.translate("Dispatch the **developer** agent (Agent tool, `subagent_type: conexus:developer`) with the following relay.",
                            ROLES)
    branch = PROFILE_BRANCH.search(out)
    assert branch, out
    assert "pass `agent_type` set to `nexus-developer`" in branch[2] and "nx codex install-agents" in branch[2]
    assert "open and follow" not in branch[2], "the profile branch never sends the child to the role skill"
    assert "open and follow the `conexus:developer` role skill" in branch[3]
    assert "omit `agent_type`" in branch[3]
    assert "review-brief" not in out, "only the two reviewers get a brief builder"


def test_the_profile_branch_gives_the_child_the_brief_alone_and_only_the_fallback_names_the_role_skill() -> None:
    """A child with the profile already has the role as its instructions: the text must not also send it to the role skill,
    whose body (before the trims) asks for writes. The two branches are separate sentences, one per case."""
    out = builder.translate("Dispatch the **code-review-expert** agent (Agent tool, `subagent_type: conexus:code-review-expert`) with the following relay.",
                            {**ROLES, "code-review-expert": ("conexus", "read-only", "high")})
    profile_side, fallback_side = out.split("When `spawn_agent` does not list it", 1)
    assert "role skill" in profile_side and "does not name a role skill" in profile_side
    assert "open and follow" not in profile_side
    assert "open and follow the `conexus:code-review-expert` role skill" in fallback_side and "omit `agent_type`" in fallback_side


def test_a_reviewer_dispatch_builds_its_brief_with_the_review_command_and_holds_for_every_verdict() -> None:
    roles = {**ROLES, "code-review-expert": ("conexus", "read-only", "high")}
    out = builder.translate("Dispatch the **code-review-expert** agent (Agent tool, `subagent_type: conexus:code-review-expert`) with the following relay.",
                            roles)
    assert "pass `agent_type` set to `nexus-code-review-expert`" in out
    assert "nx codex review-brief --role code-review-expert" in out
    assert "--worktree <the checkout under review>" in out, "the brief builder is told which checkout, not left to the current directory"
    assert "--committed-only" in out and "uncommitted changes you did not pin" in out
    assert "nx codex review-collect --revision <the full revision the brief names> --child" in out and "--state" not in out, "the skill's form is the stateless one"
    assert "--sent <task_name>" in out and "refuses input whose headers are not exactly those children" in out
    assert "=== verdict <task_name> ===" in out and "=== failed <task_name> ===" in out
    assert "printf %s" in out and "no here document" in out, "a read-only parent's zsh cannot create a here document's temporary file"
    assert "writes no file, so it runs in a read-only parent" in out
    assert "HOLD" in out and "FAILED" in out and "WAIT" in out and "DONE" in out
    assert "pinned with `--pin` as DELETED" in out and "leave nothing in it while they run" in out
    assert "Hold on every verdict until it prints DONE" in out


def test_a_dispatch_passes_the_source_agents_effort_and_the_two_reviewers_pass_high() -> None:
    """The profile leaves effort to the dispatch (a role's own would lock it, 268-research-18), so the text must pass it."""
    real = builder._roles(ROOT)
    for reviewer in ("code-review-expert", "substantive-critic"):
        out = builder.translate(f"Dispatch the **{reviewer}** agent (Agent tool, `subagent_type: conexus:{reviewer}`) with the following relay.", real)
        assert "`reasoning_effort` set to `high` when the tool lists that property" in out, reviewer
        assert "does not list it keeps the child on your effort, so omit it there" in out, reviewer
    for stem, (plugin, _restrict, *rest) in real.items():
        source = ROOT / ("prose-edit" if plugin == "conexus-prose-edit" else "conexus") / "agents" / f"{stem}.md"
        declared = re.search(r"^effort: (\w+)$", source.read_text(encoding="utf-8").split("---\n", 2)[1], re.M)
        assert rest == ([declared[1]] if declared else []), stem
    assert any(not rest for _p, _r, *rest in real.values()), "a role whose source sets no effort passes none"
    plain = builder.translate("Dispatch the **developer** agent (Agent tool, `subagent_type: conexus:developer`) with the following relay.", ROLES)
    assert "reasoning_effort" not in plain.split("`wait_agent`")[0]


def test_the_rendered_review_skills_pass_the_reviewers_effort() -> None:
    text = _skill_text("conexus", "review-code")
    assert "`reasoning_effort` set to `high`" in text and "review-collect" in text and "--worktree <the checkout under review>" in text


def test_a_dispatch_with_no_role_names_no_profile() -> None:
    out = builder.translate("Use the Agent tool with `subagent_type=\"general-purpose\"`. Go.", ROLES)
    assert "agent_type" not in out


def test_every_profile_a_rendered_skill_names_is_a_generated_profile() -> None:
    named: set[str] = set()
    for path in TREE.glob("*/skills/*/SKILL.md"):
        named.update(AGENT_TYPE.findall(path.read_text(encoding="utf-8")))
    generated = {p.stem for p in TREE.glob("*/agents/*.toml")}
    assert len(named) >= 5, "the scan examined real dispatches"
    assert named <= generated, named - generated


def test_the_shared_guidance_tells_the_parent_to_pass_the_agent_type_when_it_is_listed() -> None:
    text = (ROOT / "scripts/codex/guidance.md").read_text(encoding="utf-8")
    assert "nexus-<role>" in text and "`agent_type`" in text and "role skill" in text
    assert "nexus-<role>" in _skill_text("conexus", "implement")
