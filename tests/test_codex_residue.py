# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: plugin
# guards: nexus-hxa24; scripts/build_codex_plugins.py translation table, codex/
# class: U
"""The rendered Codex tree must carry no Claude-only construct the table can translate.

The denylist below is independent of the build's translation table: a construct
the table fails to rewrite shows up here. Anything that stays on purpose is
allowlisted with the reason it is harmless in Codex.
"""
from __future__ import annotations

import json
from pathlib import Path
import re
import sys

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import build_codex_plugins as builder  # noqa: E402

TREE = ROOT / "codex"

# name -> (pattern, a line the pattern must match, so a typo cannot make the scan vacuous)
DENYLIST: dict[str, tuple[str, str]] = {
    "claude-md": (r"CLAUDE\.md", "Read CLAUDE.md first"),
    "agent-tool": (r"\bAgent tool\b|subagent_type", "Dispatch via the Agent tool, subagent_type: conexus:x"),
    "tool-search": (r"ToolSearch", 'ToolSearch("select:x")'),
    "ask-user-question": (r"AskUserQuestion", "ask with AskUserQuestion"),
    "send-message": (r"\bSendMessage\b|\bSubagentHandback\b", "else SendMessage"),
    "background": (r"run_in_background|`Monitor`|\bMonitor (?:events|tool)\b", "never `Monitor`"),
    "claude-home": (r"~/\.claude|(?<![\w.])\.claude/", "see ~/.claude/projects/x"),
    "slash-invocation": (r"(?<![\w/])/conexus(?:-prose-edit)?:[a-z]", "run `/conexus:rdr-gate`"),
    "serena-jetbrains": (r"mcp__serena__jet_brains", "mcp__serena__jet_brains_find_symbol"),
    "claude-p": (r"claude -p", "runs as a `claude -p` subprocess"),
    "claude-model-tier": (r"(?i)\b(?:opus|sonnet|haiku)\b", "model: sonnet"),
    "claude-hooks": (r"SubagentStart|SessionStart", "the SubagentStart hook"),
    "claude-code": (r"\bClaude Code\b", "start Claude Code"),
    "claude-isolation": (r"isolation: ?\"worktree\"", 'isolation: "worktree"'),
    "claude-skill-flag": (r"disable-model-invocation", "disable-model-invocation: true"),
    "slash-command": (r"\bslash commands?\b", "run the slash command"),
    "ccr": (r"\bCCR\b|claude-code-action", "scheduled remote CCR, GitHub Actions via claude-code-action@v1"),
    "arguments-token": (r"\$ARGUMENTS", "Research \"$ARGUMENTS\" across all sources"),
    "claude-plugin-names": (r"CLAUDE_PLUGIN_ROOT|mcp__plugin_", "mcp__plugin_conexus_nexus__search"),
}

# (path under codex/, denylist name, regex the matching line must satisfy, reason)
ALLOW: list[tuple[str, str, str, str]] = [
    ("conexus-prose-edit/skills/prose-edit/scripts/memory.py", "claude-md", r"CLAUDE\.md",
     "a script comment about a repository file named CLAUDE.md that the markdown conversion leaves alone; behaviour, not an instruction"),
    ("conexus-prose-edit/skills/prose-edit/scripts/brief.py", "claude-home", r"\.claude/skills/site-page",
     "a path the script reads when the repository has one; an absent file is handled"),
    ("conexus-prose-edit/skills/prose-edit/scripts/brief.py", "claude-code", r"@ file mention",
     "the script drops a leading @ that an editor's file mention adds; harmless when no host adds it"),
    ("conexus/launch/_stdio_loop.py", "claude-code", r"records each stderr line",
     "a code comment on why the server writes nothing to stderr; true or harmless on any host"),
    ("conexus/mcp/sequential_thinking.py", "claude-code", r"Claude Code (?:still connects|records every stderr)",
     "code comments on the initialize call and on stderr; not shown to the model"),
    ("conexus/hooks/hooks.json", "claude-hooks", r'"SessionStart": \[',
     "the name of the Codex event the hook file registers a handler for; Codex has an event of this name"),
    ("conexus/skills/nexus/reference.md", "slash-command", r"retain slash commands",
     "a search phrase quoted in an example of document search; it names no Claude construct"),
    ("conexus/skills/orchestration/reference.md", "claude-model-tier", r"Opus 5\.5",
     "a dated measurement that names the Claude model it ran on; a fact, not an instruction"),
    ("conexus/hooks/scripts/_audience.py", "claude-hooks", r"SessionStart notice|SubagentStart byte budget",
     "comments and docstrings in a Claude plugin script the package runs for the Git guard; the model never reads them"),
    ("conexus/hooks/scripts/_endpoint_resolve.py", "claude-home", r"\.claude/settings\.json",
     "a docstring naming the Claude settings file whose proxy setting this resolver ignores; the script is code, not shown to the model"),
    ("conexus/hooks/scripts/_exec_path.py", "claude-code", r"Claude Code",
     "a docstring on why the off-directory lookup exists; the file is a script the package runs and the model never reads"),
    ("conexus/hooks/scripts/_interpreter.py", "claude-code", r"Claude Code treats|not under Claude Code",
     "comments on how the plugin host treats a hook error and on its working directory; code the package runs, not model text"),
    ("conexus/hooks/scripts/_interpreter.py", "claude-plugin-names", r"CLAUDE_PLUGIN_ROOT",
     "a comment on the launch command the Claude plugin uses; the script reads the variable only when set and Codex sets its own name"),
    ("conexus/hooks/scripts/routing/_lib.py", "claude-code", r"Claude Code",
     "docstrings and comments in the Claude plugin's routing library the Git guard imports; the model never reads them"),
    ("conexus/hooks/scripts/routing/_lib.py", "claude-p", r"claude -p",
     "comments about unattended Claude sessions in the shared routing library; they describe behaviour and run no such command"),
    ("conexus/hooks/scripts/routing/_lib.py", "claude-model-tier", r"haiku",
     "a comment recording which model a measurement ran on, inside code the package runs; not an instruction to anyone"),
]

ROLES = {"developer": ("conexus", "do not call the Serena tools (`mcp__serena__*`)"),
         "line-editor": ("conexus-prose-edit", "use only the read, search and file-listing tools and change nothing")}


def _lines(tree: Path = TREE) -> list[tuple[str, int, str]]:
    found = []
    for path in sorted(tree.rglob("*")):
        if not path.is_file() or "__pycache__" in path.parts:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        rel = str(path.relative_to(tree))
        found.extend((rel, number, line) for number, line in enumerate(text.splitlines(), 1))
    return found


@pytest.mark.parametrize("name", sorted(DENYLIST))
def test_each_denylist_pattern_matches_its_sample(name: str) -> None:
    pattern, sample = DENYLIST[name]
    assert re.search(pattern, sample), name


@pytest.fixture(scope="module")
def fresh_render(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The tree as the table renders it now, not as it was last committed: a stale ``codex/`` cannot hide a gap."""
    out = tmp_path_factory.mktemp("render")
    builder.build(out, verify_ref=False)
    return out / "codex"


@pytest.mark.parametrize("which", ["committed", "fresh"])
def test_rendered_tree_carries_no_untranslated_claude_construct(which: str, fresh_render: Path) -> None:
    lines = _lines(TREE if which == "committed" else fresh_render)
    assert len({rel for rel, _, _ in lines}) > 100 and len(lines) > 5000  # the scan examined the real tree
    used = set()
    unexplained = []
    for rel, number, line in lines:
        for name, (pattern, _) in DENYLIST.items():
            if not re.search(pattern, line):
                continue
            hit = next((i for i, (path, rule, needle, _) in enumerate(ALLOW)
                        if path == rel and rule == name and re.search(needle, line)), None)
            if hit is None:
                unexplained.append(f"{rel}:{number} [{name}] {line.strip()[:140]}")
            else:
                used.add(hit)
    assert not unexplained, "\n".join(unexplained[:40])
    assert used == set(range(len(ALLOW))), "stale allowlist entries: " + str(
        [ALLOW[i][:3] for i in range(len(ALLOW)) if i not in used])


def test_the_fresh_render_is_the_committed_tree(fresh_render: Path) -> None:
    def files(tree: Path) -> dict[str, bytes]:
        return {str(p.relative_to(tree)): p.read_bytes() for p in tree.rglob("*") if p.is_file() and "__pycache__" not in p.parts}

    assert files(fresh_render) == files(TREE), "codex/ is stale: run scripts/build_codex_plugins.py and stage it"


def test_every_allowlist_entry_gives_a_reason() -> None:
    """An entry names a rule, a file, a line that exists and trips the rule, and says in a sentence why leaving it is harmless;
    two entries do not share a reason."""
    reasons = set()
    for path, rule, needle, reason in ALLOW:
        where = f"{path} [{rule}]"
        assert rule in DENYLIST, f"{where}: no such denylist rule"
        file = TREE / path
        assert file.is_file(), f"{where}: no such file"
        tripped = [line for line in file.read_text(encoding="utf-8").splitlines()
                   if re.search(DENYLIST[rule][0], line) and re.search(needle, line)]
        assert tripped, f"{where}: no line of the file trips the rule and matches {needle!r}"
        words = reason.split()
        assert len(words) >= 8, f"{where}: a reason is a sentence, not a label ({reason!r})"
        assert reason not in reasons, f"{where}: the reason repeats another entry's"
        reasons.add(reason)


# --- the table, as behaviour --------------------------------------------------

@pytest.mark.parametrize(("source", "expected"), [
    ("Run `/conexus:rdr-gate 12` then /conexus-prose-edit:prose-edit.", "Run `$conexus:rdr-gate 12` then $conexus-prose-edit:prose-edit."),
    ("Read CLAUDE.md and AGENTS.md or CLAUDE.md", "Read AGENTS.md and AGENTS.md"),
    ("pass `model: \"opus\"` or model: haiku", "pass `reasoning_effort: \"high\"` or reasoning_effort: low"),
    ("Ask with AskUserQuestion, an `AskUserQuestion` call", "Ask with `request_user_input_async`, a `request_user_input_async` call"),
    ("cron runs `claude -p '/conexus:rdr-audit x'`", "cron runs `codex exec '$conexus:rdr-audit x'`"),
    ("falls through to an inline `claude -p` planner", "falls through to an inline headless LLM planner"),
    ("Start Claude Code in the repo", "Start Codex in the repo"),
    ("Safe from any session: interactive, headless `codex exec`, CCR remote agent", "Safe from any session: interactive, headless `codex exec`"),
    ("(interactive Codex, headless `codex exec`, scheduled remote CCR, GitHub Actions)",
     "(interactive Codex, headless `codex exec`, scheduled runs, GitHub Actions)"),
    ("including scheduled remote sessions (CCR via the `schedule` skill), GitHub Actions via `anthropics/claude-code-action@v1`, and interactive sessions",
     "including scheduled sessions, CI jobs, and interactive sessions"),
    ("Standalone slash commands that don't delegate; a slash command", "Standalone command skills that don't delegate; a command skill"),
    ('a search for "retain slash commands" works', 'a search for "retain slash commands" works'),
])
def test_translation_table_rewrites(source: str, expected: str) -> None:
    assert builder.translate(source, ROLES) == expected


def test_arguments_become_the_users_request_text() -> None:
    adapted = builder._adapt("## Research Topic\n\n$ARGUMENTS\n\n**Task**: Research \"$ARGUMENTS\" across all sources; parse `$ARGUMENTS`.\n")
    assert "$ARGUMENTS" not in adapted
    assert adapted == ("## Research Topic\n\n" + builder.ARGUMENTS_BLOCK + "\n\n**Task**: Research the user's request text across all sources; "
                       "parse `the user's request text`.\n")


def test_translation_is_a_fixed_point() -> None:
    once = builder.translate("Use the Agent tool, `model: sonnet`, /conexus:x, CLAUDE.md, claude -p", ROLES)
    assert builder.translate(once, ROLES) == once


def test_registry_is_valid_yaml_with_effort_in_place_of_model_names() -> None:
    registry = yaml.safe_load((TREE / "conexus/registry.yaml").read_text(encoding="utf-8"))
    assert {a["reasoning_effort"] for a in registry["agents"].values() if "reasoning_effort" in a} == {"high", "medium", "low"}
    assert set(registry["effort_summary"]) == {"high", "medium", "low"}


def test_skill_headers_still_parse_after_translation() -> None:
    count = 0
    for skill in TREE.glob("*/skills/*/SKILL.md"):
        meta = yaml.safe_load(skill.read_text(encoding="utf-8").split("---", 2)[1])
        assert meta["name"] == skill.parent.name and isinstance(meta["description"], str) and meta["description"]
        count += 1
    assert count > 60
    json.loads((TREE / "conexus/mcp.json").read_text())
