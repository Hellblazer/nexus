# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: plugin
# guards: nexus-hxa24; scripts/build_codex_plugins.py
# class: U
"""Every rule of the Claude-to-Codex translation table has a sample, and every rule fires on the real sources.

``tests/test_codex_residue.py`` checks the rendered tree for what the table leaves behind. These tests check the table
itself: each rule, applied alone to a sample line written out below, gives exactly the stated text (so a rule that is
loosened, narrowed or broken fails by name), and each rule rewrites something in the sources the build reads (so a rule
that an earlier one shadows is found, not kept as dead text). The six dispatch rules end in the long ``spawn_agent``
instruction; their sample states the text around it, and :func:`test_a_dispatch_names_its_role_skill_task_and_restrictions`
checks the instruction.
"""
from __future__ import annotations

import collections
import re
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import build_codex_plugins as builder  # noqa: E402

ROLES = {"developer": ("conexus", "do not call the Serena tools (`mcp__serena__*`)"),
         "line-editor": ("conexus-prose-edit", "use only the read, search and file-listing tools and change nothing")}


@dataclass(frozen=True)
class Spawn:
    """The text a dispatch rule leaves before and after the ``spawn_agent`` instruction."""

    before: str
    after: str


# (rule name, a sample line the rule matches, the text it gives when it is the only rule applied)
SAMPLES: list[tuple[str, str, "str | Spawn"]] = [
    ('dispatch-role-parenthetical', 'Dispatch the **developer** agent (Agent tool, `subagent_type: conexus:developer`) with the following relay.',
     Spawn('Dispatch the **developer** agent: ', '. The `message` carries the following relay.')),
    ('dispatch-line-editor', 'Dispatch the `line-editor` agent with the Agent tool (`subagent_type` `conexus-prose-edit:line-editor`, `run_in_background` false). The prompt is the text below.',
     Spawn('Dispatch the `line-editor` agent: ', '. The `message` is that role line, then the text below.')),
    ('dispatch-invoke-bold', 'Use the Agent tool to invoke **developer**: the plan.',
     Spawn('Invoke **developer**: ', ': the plan.')),
    ('dispatch-via-backtick', 'Dispatch the `developer` agent via Agent tool with this relay:',
     Spawn('Dispatch the `developer` agent: ', '. The relay is:')),
    ('dispatch-general-purpose', 'Use the Agent tool with `subagent_type="general-purpose"`.',
     Spawn('Dispatch it: ', '.')),
    ('dispatch-general-purpose-tutorial', 'Start the agent with the Agent tool, subagent type `general-purpose`, and this prompt:',
     Spawn('Start the agent: ', '; the prompt is:')),
    ('dispatch-general-purpose-agents', 'Run `general-purpose` agents with the Agent tool in parallel.',
     'Run agents with `spawn_agent` (no role skill) in parallel.'),
    ('agent-isolation-worktree', 'Dispatch with `isolation: "worktree"` on the Agent tool for it.',
     "Dispatch with a git worktree you create first (`git worktree add`), named in the brief as the child's working directory for it."),
    ('agent-isolation-supports', 'The Agent tool supports `isolation: "worktree"` natively — it creates a temporary git worktree automatically and cleans up if no changes are made. Prefer this for parallel agent work over manual worktree management.',
     "`spawn_agent` has no isolation option: create the git worktree yourself before dispatch and name it in the brief as the child's working directory."),
    ('agent-isolation-prose', 'An `isolation: "worktree"` dispatch gets its own tree.',
     'A dispatch into a worktree gets its own tree.'),
    ('agent-isolation-use', 'Use `isolation: "worktree"` on Agent tool for parallel edits.',
     'Create the worktree before dispatch and name it in the brief for parallel edits.'),
    ('agent-tool-call', 'Pass it on the Agent tool call.',
     'Pass it on the `spawn_agent` call.'),
    ('agent-tool', "Use the Agent tool, or (Agent tool) or the Agent tool's result.",
     "Use `spawn_agent`, or (`spawn_agent`) or `spawn_agent`'s result."),
    ('model-selection-default', "Default: **sonnet** (`developer` pins `model: sonnet` in its\nfrontmatter, and an agent's own\ndeclaration beats the session default, so\nomitting `model` on\n`spawn_agent`\ngets sonnet). Pass `model: opus`\nexplicitly for the opus end of the table\nbelow:",
     'Default: **medium** reasoning effort (a Codex child inherits your model and effort unless `spawn_agent` is given `reasoning_effort`, so pass `reasoning_effort: "medium"` for this role). Pass `reasoning_effort: "high"` explicitly for the opus end of the table below:'),
    ('model-selection-critic', "The critic defaults to **sonnet** (its frontmatter pins it; omitting `model` gets sonnet). Escalate at dispatch time via `spawn_agent`'s `model` parameter:",
     'The critic defaults to **medium** reasoning effort (pass `reasoning_effort: "medium"`). Escalate at dispatch time with `spawn_agent`\'s `reasoning_effort` parameter:'),
    ('dev-model-label', 'label dev-model:opus here',
     'label dev-effort:high here'),
    ('model-param', 'pass model: "haiku" or `model:sonnet`',
     'pass reasoning_effort: "low" or `reasoning_effort:medium`'),
    ('model-column', '| Task | Model |',
     '| Task | Effort |'),
    ('model-heading', '## Model Selection',
     '## Effort Selection'),
    ('model-bold', '**Model.** and **Developer model.**',
     '**Effort.** and **Developer effort.**'),
    ('model-options-comment', '# Model options: opus (complex reasoning), sonnet (balanced), haiku (fast/cheap)',
     '# Reasoning effort options: high (complex reasoning), medium (balanced), low (fast/cheap)'),
    ('model-summary', 'model_summary:\n  opus: x',
     'effort_summary:\n  opus: x'),
    ('tier-key', '  opus: heavy\n  sonnet: mid\n  haiku: light',
     '  high: heavy\n  medium: mid\n  low: light'),
    ('tier-word', 'use opus here, sonnet there and haiku elsewhere; sonnets stay',
     'use high here, medium there and low elsewhere; sonnets stay'),
    ('tier-word-capital', 'Opus is slow, Sonnet is middling, Haiku is quick; Opus 5.5 stays',
     'High-effort is slow, Medium-effort is middling, Low-effort is quick; Opus 5.5 stays'),
    ('hook-relay', 'The SubagentStart hook lists its fields and RELAY_TEMPLATE.md defines them.',
     'This package registers no hook at the start of a dispatched agent to list the fields; RELAY_TEMPLATE.md defines them.'),
    ('hook-context', 'the SubagentStart hook injects T2 memory context into a dispatched agent; SessionStart does not print T2 notes (read them with `memory_get`)',
     'this package registers no hook at the start of a dispatched agent, so none injects T2 context into it (whether the thread-start hook runs in a spawned child was not tested); session start does not print T2 notes (read them with `memory_get`)'),
    ('hook-not-injected', 'a list (not injected by SubagentStart hook)',
     'a list (not injected in Codex)'),
    ('hook-checklist-injection', 'Check the brief (the SubagentStart hook injects the first five of these questions into every implementer dispatch) before editing.',
     'Check the brief before editing.'),
    ('hook-start-rules', "the agent's start-hook rules tell it to re-check its inbox",
     'tell it in the brief to re-check its inbox'),
    ('hook-sessionstart-routing', 'the router (what the SessionStart text points here for)',
     'the router (what the skill list points here for)'),
    ('hook-sessionstart-text', 'Keep any SessionStart text to one line.',
     'Keep any session-start text to one line.'),
    ('hook-sessionstart-preamble', 'It runs at SessionStart.',
     'It runs at session start.'),
    ('hook-subagentstart', 'It runs at SubagentStart.',
     'It runs at sub-agent start.'),
    ('ask-user-question-unavailable', 'When `AskUserQuestion` is not available (a headless `claude -p` session), print the question.',
     'When the question tool is not available (a headless `codex exec` session), print the question.'),
    ('ask-user-question-the', 'Use the `AskUserQuestion` tool, then the AskUserQuestion.',
     'Use the `request_user_input_async` tool, then the `request_user_input_async` tool.'),
    ('ask-user-question-article', 'Make an `AskUserQuestion` call or an AskUserQuestion.',
     'Make a `request_user_input_async` call or a `request_user_input_async`.'),
    ('ask-user-question', 'Call `AskUserQuestion` tool now, or AskUserQuestion.',
     'Call `request_user_input_async` now, or `request_user_input_async`.'),
    ('handback-orchestration', 'Return via SubagentHandback (or SendMessage) to orchestrator.',
     'Return via Your final message to the orchestrator.'),
    ('handback-developer', 'Hand your write-back to the orchestrator through SubagentHandback where you have it (plain final text is not delivered there), else SendMessage, else your final message.',
     "Hand your write-back to the orchestrator through your final message (Codex returns a child's last message to its caller)."),
    ('send-message', 'Use `SendMessage` or SendMessage.',
     'Use `send_message` or `send_message`.'),
    ('background-verification', 'Never `run_in_background`, never `Monitor`. A dispatched subagent cannot receive Monitor events or background-task-completion notifications; those route to the MAIN loop only. Waiting on either strands the agent.',
     'Never leave a verification command running in a background terminal session: wait for it to finish inside the turn and read its output before you hand back.'),
    ('background-idle', 'Never idle on `run_in_background` or `Monitor` waiting for your own verification to finish. A dispatched subagent cannot receive `Monitor` events or background-task-completion notifications — those route to the MAIN loop only, never to you. Waiting on either strands your turn with no way to resume.',
     'Never leave your own verification running in a background terminal session and stop: wait for it to finish inside your turn and read its output before you hand back.'),
    ('harness-background', 'The harness may run the agent in the background even so: then the tool result only says the agent started, and the reply comes later as a message from the agent. Wait for that message and do nothing else meanwhile.',
     'Call `wait_agent` to sleep until that message arrives (it returns no content) and do nothing else meanwhile.'),
    ('section-resume', '## Before\n\ntext\n\n## Resuming a Worktree Agent After a `/clear`\n\nold advice\nmore old advice\n\n## After\n\nkept\n',
     "## Before\n\ntext\n\n## Resuming a Worktree Agent\n\nAfter the session is cleared or restarted, prefer a fresh child over resuming the old one: dispatch it into the same worktree and relay the old one's last-known state (branch, file list, what it had done) in the brief. Read the worktree's state with `git -C <worktree-path> diff` and `git -C <worktree-path> status --short`, never a bare `git diff` from another directory. If the coordinator must commit for it, commit pathspec-limited after reading that diff.\n\n## After\n\nkept\n"),
    ('toolsearch-block', '**Tool names vary by backend (JetBrains vs LSP).** Load with both variants:\n\n```\nToolSearch("select:a,b")\n```\n\nThen call `mcp__serena__initial_instructions` for full backend-specific parameter docs.',
     '**Codex starts Serena with its LSP backend.** Its tools are listed under the `serena` server with the names below (`mcp__serena__find_symbol` and the like); there is no loading step. Call `mcp__serena__initial_instructions` for the parameter docs when the server offers it.'),
    ('toolsearch-gotcha', '- **All tools are deferred.** They do not exist until loaded via `ToolSearch`. Do Setup above before any call.',
     '- **Tools come from the `serena` server.** If a tool named here is missing from your tool list, the server did not start or the tool is hidden: say so and fall back to Grep.'),
    ('toolsearch-again', 'when they are not listed, search for the tools again with ToolSearch when they are not listed, call the tool',
     'when they are not listed, check the tool list again, call the tool'),
    ('toolsearch-parenthetical', 'the tool (search for it with ToolSearch when it is not loaded) and the set (search for them with ToolSearch when they are not listed)',
     'the tool and the set'),
    ('toolsearch-registry', 'tools: [ToolSearch, Read]',
     'tools: [Read]'),
    ('jetbrains-names', 'tools: mcp__serena__jet_brains_find_symbol, mcp__serena__find_symbol',
     'tools: mcp__serena__find_symbol'),
    ('serena-not-exposed', '(its pattern search is not exposed under Claude Code) and (its file search is not exposed under Claude Code)',
     '(its pattern search is not part of the Codex Serena context) and (its file search is not part of the Codex Serena context)'),
    ('instructions-file-either', 'Read AGENTS.md or CLAUDE.md first.',
     'Read AGENTS.md first.'),
    ('instructions-file', 'Read CLAUDE.md and the CLAUDE.md files.',
     'Read AGENTS.md and the AGENTS.md files.'),
    ('section-transcripts', '## Intro\n\nx\n\n## Main-Session PRE-STEP (NOT DELEGATABLE)\n\nmine ~/.claude/projects\nmore\n\n## Bead Sweeps\n\nkept\n',
     '## Intro\n\nx\n\n## Transcript Pre-Step\n\nCodex keeps no per-project transcript tree that this audit can mine, so the transcript pre-step is skipped as if `--no-transcripts` was passed: leave `{transcript_excerpts}` empty and dispatch. The canonical prompt supports the empty case.\n\n## Bead Sweeps\n\nkept\n'),
    ('transcripts-fast-path', 'if the target project has no `~/.claude/projects/*` directory, or `--no-transcripts` was passed, skip the entire pre-step and dispatch',
     'the transcript pre-step is always skipped under Codex (no per-project transcript tree), as it is when `--no-transcripts` is passed: dispatch'),
    ('transcripts-checklist', 'do NOT attempt to glob `~/.claude/projects/*` from within the subagent context',
     'do NOT attempt to mine session transcripts from within the subagent context'),
    ('transcripts-prompt', 'Do NOT attempt to glob `~/.claude/projects/*` yourself — that tree is not efficiently scannable from a subagent context, and the main session is authoritative',
     'Do NOT attempt to mine session transcripts yourself: the main session is authoritative'),
    ('agent-memory', 'a role (`memory: user`, under `~/.claude/agent-memory/`) here',
     'a role (a per-role memory store that Codex does not provide) here'),
    ('invocation', 'Run /conexus:rdr-gate and /conexus-prose-edit:prose-edit but not a/conexus:x or the path x/conexus:y',
     'Run $conexus:rdr-gate and $conexus-prose-edit:prose-edit but not a/conexus:x or the path x/conexus:y'),
    ('headless-invocation', "cron runs `claude -p '/conexus:x y'` nightly",
     "cron runs `codex exec '/conexus:x y'` nightly"),
    ('headless-session', 'safe from a headless `claude -p` session',
     'safe from a headless `codex exec` session'),
    ('llm-backend-prerequisite', 'plan steps, each a `claude -p` subprocess',
     'plan steps, each a headless LLM subprocess (it needs the `claude` CLI on PATH or `anthropic_api_key` set in Nexus config; with neither, `nx_answer` plan steps fail with "no LLM backend is available")'),
    ('llm-backend', 'a `claude -p` subprocess, claude -p planner, `claude -p` call',
     'a headless LLM subprocess, headless LLM planner, headless LLM call'),
    ('llm-backend-bare', 'runs `claude -p` once, or claude -p twice',
     'runs headless LLM once, or headless LLM twice'),
    ('continuation-resume-check', 'The new session resumes. With the `restart_continuation_check` setting on, a resume checks it.',
     'The new session resumes.'),
    ('claude-code-in-claude-code', 'in Claude Code its full name is `mcp__x__y`',
     'its full name is `mcp__x__y`'),
    ('claude-code-mcp', 'in Claude Code look at `/mcp`',
     'look at `/mcp`'),
    ('dt-path-refusal',
     'The command refuses a record excluded from AI, or a sensitive document, only when Claude Code runs it; there the refusal is final. When it says it could not check, retry later. In both cases do not look for the file another way.',
     'Under Codex the command does not refuse. A printed path is not permission to read a record excluded from AI in DEVONthink, or a sensitive one.'),
    ('claude-code', 'Start Claude Code now.',
     'Start Codex now.'),
    ('ccr-agent-list', 'interactive, headless `codex exec`, CCR remote agent',
     'interactive, headless `codex exec`'),
    ('ccr-scheduled', 'headless, scheduled remote CCR, GitHub Actions',
     'headless, scheduled runs, GitHub Actions'),
    ('ccr-schedule-skill', 'including scheduled remote sessions (CCR via the `schedule` skill), GitHub Actions via `anthropics/claude-code-action@v1`, and interactive sessions',
     'including scheduled sessions, CI jobs, and interactive sessions'),
    ('slash-command', 'Standalone slash commands that do not delegate; a slash command; retain slash commands',
     'Standalone command skills that do not delegate; a command skill; retain slash commands'),
    ('disable-model-invocation', "it is user-only (`disable-model-invocation: true`), so it is out of the model's skill listing; run it",
     'it is user-only (`allow_implicit_invocation: false`), so the model does not pick it by itself; run it'),
]


def _alone(name: str, text: str) -> str:
    (rule,) = [r for r in builder.RULES if r[0] == name]
    pattern, replacement = re.compile(rule[1], re.M), rule[2]
    return pattern.sub((lambda m: replacement(m, ROLES)) if callable(replacement) else replacement, text)


def test_every_rule_has_one_sample_and_every_sample_names_a_rule() -> None:
    names = [name for name, _, _ in SAMPLES]
    assert names == [rule[0] for rule in builder.RULES], "the samples follow the table, rule for rule and in order"
    assert len(set(names)) == len(names) >= 70


@pytest.mark.parametrize(("name", "sample", "expected"), SAMPLES, ids=[s[0] for s in SAMPLES])
def test_a_rule_applied_alone_gives_its_stated_text(name: str, sample: str, expected: "str | Spawn") -> None:
    got = _alone(name, sample)
    assert got != sample, f"{name} did not match its own sample"
    if isinstance(expected, Spawn):
        assert got.startswith(expected.before) and got.endswith(expected.after), got
        middle = got[len(expected.before):len(got) - len(expected.after)]
        assert middle.startswith("call `spawn_agent` with `fork_turns` set to `\"none\"`") and "`wait_agent`" in middle
    else:
        assert got == expected


def test_a_dispatch_names_its_role_skill_task_and_restrictions() -> None:
    spawn = builder._spawn("developer", ROLES)  # noqa: SLF001
    assert "begins `developer_` and ends with the round number, `developer_r1`" in spawn
    assert "open and follow the `conexus:developer` role skill" in spawn
    assert "(the child has all your tools; do not call the Serena tools (`mcp__serena__*`))" in spawn
    assert builder._spawn("line-editor", ROLES).count("`line_editor_r1`") == 1  # noqa: SLF001 — a hyphen is not a task-name character
    unknown = builder._spawn("not-a-role", ROLES)  # noqa: SLF001
    assert "role skill" not in unknown and "a `message` that carries the full brief" in unknown and "`wait_agent`" in unknown


def test_every_rule_rewrites_something_in_the_sources_the_build_reads(monkeypatch: pytest.MonkeyPatch) -> None:
    """A rule that no source line reaches (an earlier rule takes the text first, or the source changed) is dead text that
    would hide a real gap: it fails here and is deleted or made reachable."""
    hits: collections.Counter[str] = collections.Counter()

    def counting(text: str, roles: dict) -> str:
        for name, pattern, replacement in builder._COMPILED:  # noqa: SLF001
            text, count = pattern.subn((lambda m, r=replacement: r(m, roles)) if callable(replacement) else replacement, text)
            hits[name] += count
        return text

    monkeypatch.setattr(builder, "translate", counting)
    with tempfile.TemporaryDirectory() as out:
        builder.build(Path(out), verify_ref=False)
    assert sum(hits.values()) > 300  # the build ran the table over the real sources
    assert [name for name, _, _ in builder.RULES if not hits[name]] == []


def test_the_codex_continuation_skill_claims_no_resume_check() -> None:
    """Codex has no ``continuation-check`` hook, so its copy of the command must not say a resume checks the file."""
    skill = ROOT / "codex" / "conexus" / "skills" / "continuation"
    text = "".join(path.read_text(encoding="utf-8") for path in sorted(skill.glob("*.md")))
    assert "Target file" in text and "restart_continuation_check" not in text
