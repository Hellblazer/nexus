#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Render the Codex Git subdirectories from the client tree before tagging.

Only Git inputs are eligible for distribution. Never package an editor backup,
a virtual environment, an installed plugin or an untracked local skill.
"""
from __future__ import annotations

import argparse
import ast
import functools
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tomllib

ROOT: Path = Path(__file__).resolve().parents[1]
ADAPTERS: Path = ROOT / "scripts/codex"
CATALOG: str = ".agents/plugins/marketplace.json"
DESCRIPTIONS: dict[str, str] = {
    "conexus": "Search Nexus, use session and project memory, and run research, planning and review workflows.",
    "sn": "Navigate symbols with Serena and look up current library documentation with Context7.",
    "conexus-prose-edit": "Propose and review line edits with Nexus memory and MarkupEditor.",
}
#: The packages that declare hooks (RDR-268 Steps 4 and 7); the hooks live in scripts/codex/hooks.json.
HOOK_PACKAGES: frozenset[str] = frozenset({"conexus"})
#: nexus-e7rm4: the Codex Git guard (``nx-hook codex-git-guard``) runs the Claude plugin's subagent Git rule script from the installed
#: Codex package, so the package carries that script and every hook script it imports under ``hooks/scripts/``, same layout. The
#: client's wheel carries none of the nine as a file of its own, but six of them have a counterpart in the client that a fix must keep
#: in step (``BYTE_PAIRED`` and ``BEHAVIOUR_PAIRED``); only the rule script, ``routing/_user_git_seatbelt.py`` and ``_interpreter.py``
#: can change alone in a plugin-only release.
GUARD_SCRIPT: str = "routing/subagent_git_write_requires_orchestrator.py"
#: Package scripts whose bytes are also a file in the wheel, held equal by ``tests/hooks/test_audience_parity.py``.
BYTE_PAIRED: dict[str, str] = {
    "_audience.py": "src/nexus/hooks/_audience.py",
    "_audience_profile.py": "src/nexus/hooks/_audience_profile.py",
}
#: Package scripts held to a client module's answers by a parity test, with no shared bytes: script -> (client module, the test).
BEHAVIOUR_PAIRED: dict[str, tuple[str, str]] = {
    "_exec_path.py": ("nexus.util.nx_argv", "tests/test_off_cwd_resolver_parity.py"),
    "_append_atomic.py": ("nexus._append_atomic", "tests/test_append_atomic.py"),
    "_endpoint_resolve.py": ("nexus.hooks.telemetry_endpoint", "tests/hooks/test_pinned_endpoint_parity.py"),
    "routing/_lib.py": ("nexus.dropped_writes", "tests/test_routing_hooks.py"),
}
HOOK_SCRIPTS_SOURCE: str = "hooks/scripts"
SCRIPTS_MANIFEST: str = "hooks/scripts-manifest.json"


def guard_script_files(scripts: Path) -> list[str]:
    """The rule script and every hook script under *scripts* it imports, directly or through another, relative to *scripts*.

    The one list of what the Codex package carries: the walk follows ``import x``, ``from x import y`` and ``from . import y`` in the
    whole file, function bodies included (a deferred import still runs), and matches a name against the files under *scripts* by
    stem. A stem two scripts share is an error, because the match could not tell them apart."""
    by_stem: dict[str, str] = {}
    for path in sorted(scripts.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        stem = path.stem
        if stem in by_stem:
            raise ValueError(f"two hook scripts share the name {stem}: {by_stem[stem]} and {path.relative_to(scripts).as_posix()}")
        by_stem[stem] = path.relative_to(scripts).as_posix()
    found: set[str] = set()
    todo = [GUARD_SCRIPT]
    while todo:
        name = todo.pop()
        if name in found:
            continue
        found.add(name)
        for node in ast.walk(ast.parse((scripts / name).read_text(encoding="utf-8"))):
            parts: list[str] = []
            if isinstance(node, ast.Import):
                parts = [x for a in node.names for x in a.name.split(".")]
            elif isinstance(node, ast.ImportFrom):
                parts = [*(node.module or "").split("."), *(a.name for a in node.names)]
            todo += [by_stem[x] for x in parts if x in by_stem]
    return sorted(found)


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2) + "\n"


ARGUMENTS_PHRASE: str = "the user's request text"
ARGUMENTS_BLOCK: str = ("The user's request text: the words that follow the skill name in the user's message "
                        "(ask for them when there are none).")


def _adapt(text: str, roles: dict[str, tuple[str, ...]] | None = None) -> str:
    """Rewrite names and paths; with roles, also translate Claude-only constructs (see RULES)."""
    text = re.sub(r"mcp__plugin_(?:conexus|sn)_([a-zA-Z0-9-]+)",
                  lambda m: "mcp__" + m[1].replace("-", "_"), text)
    text = re.sub(r"\$\{?CLAUDE_PLUGIN_ROOT\}?/agents/([\w-]+)\.md",
                  r"${PLUGIN_ROOT}/skills/\1/SKILL.md", text)
    # A relative link to an agent file lands on the role skill: Codex has no agents/ directory.
    text = re.sub(r"\[agents/([\w-]+)\.md\]\(((?:\.\./)+)agents/\1\.md\)",
                  r"[skills/\1/SKILL.md](\2skills/\1/SKILL.md)", text)
    text = re.sub(r"\]\(((?:\.\./)+)agents/([\w-]+)\.md(#[^)]*)?\)", r"](\1skills/\2/SKILL.md\3)", text)
    text = re.sub(r"\$\{?CLAUDE_PLUGIN_ROOT\}?", "${PLUGIN_ROOT}", text)
    text = re.sub(r"^!(`nx [^`]+`)$", r"Run \1 to gather context.", text, flags=re.M)
    # A Codex skill takes no arguments: the model reads what follows the skill name in the user's message.
    text = re.sub(r"^\$ARGUMENTS$", ARGUMENTS_BLOCK, text, flags=re.M)
    text = text.replace('"$ARGUMENTS"', ARGUMENTS_PHRASE).replace("$ARGUMENTS", ARGUMENTS_PHRASE)
    text = "\n".join(line.rstrip() for line in text.rstrip().splitlines()) + "\n"
    return translate(text, roles) if roles is not None else text


# --- Claude-to-Codex translation table -------------------------------------
# One ordered list of (name, pattern, replacement). A replacement is a string
# (regex syntax, may use \1 and friends) or a function of (match, roles). The
# table is applied to Markdown and YAML text only; Python sources are copied.
# tests/test_codex_residue.py holds the matching denylist: a Claude-only
# construct that no rule here removes, and that its allowlist does not excuse
# with a reason, fails the build's test.
TIER_EFFORT: dict[str, str] = {"opus": "high", "sonnet": "medium", "haiku": "low"}
# Claude role frontmatter grants a role its tools. Codex children inherit the
# parent's tools, so the dispatch message states the restriction as text.
_DENIED = {"mcp__plugin_sn_serena": "the Serena tools (`mcp__serena__*`)",
           "mcp__plugin_sn_context7": "the Context7 tools (`mcp__context7__*`)"}


def _roles(root: Path) -> dict[str, tuple[str, ...]]:
    """role name -> (plugin that ships it, tool restrictions in words[, the source agent's effort when it sets one])."""
    roles: dict[str, tuple[str, ...]] = {}
    for plugin, directory in (("conexus", "conexus/agents"), ("conexus-prose-edit", "prose-edit/agents")):
        for path in sorted((root / directory).glob("*.md")):
            front = path.read_text(encoding="utf-8").split("---\n", 2)[1]
            denied = re.search(r"^disallowedTools: \[(.*)\]$", front, re.M)
            allowed = re.search(r"^tools: \[(.*)\]$", front, re.M)
            rules = []
            if allowed:
                rules.append("use only the read, search and file-listing tools and change nothing")
            if path.stem in READ_ONLY_ROLES:
                rules.append("read-only: change no file and make no Nexus write, because your parent stores every record")
            if denied:
                rules.extend("do not call " + _DENIED[t.strip()] for t in denied[1].split(",") if t.strip() in _DENIED)
            effort = re.search(r"^effort: (\w+)$", front, re.M)
            roles[path.stem] = (plugin, "; ".join(rules) or "no tool restrictions") + ((effort[1],) if effort else ())
    return roles


_WAIT = ("then call `wait_agent`: it sleeps until a message arrives or its timeout passes and returns no content, "
         "because the child's final answer comes to you as a message (if it woke without one, call it again)")


def _parent_stores(role: str) -> str:
    """What the parent does with a reviewer's record: the reviewer writes none, so the parent builds it and stores it as itself."""
    return (f"A `{role}` reviewer writes no record to Nexus (it returns one in its final message), so once you accept its verdict "
            f"you store the record yourself, as you: build it from that message's `## Gate record` section with "
            f"`mcp__nexus__procedure_run(name=\"gate_record\", args={{...}})` (the section's `kind`, `bead`, `sha`, `outcome` and "
            f"`round`, its record text as `body`, `rdr` when the bead serves one, and `role` set to `{role}`, which keeps the two "
            f"reviewers' round-2 records under different titles), then write it with `mcp__nexus__memory_put` passing the returned "
            f"`project`, `title`, `tags` and `content` unchanged and no `ttl`. When a reviewer's final message has no `## Gate record` "
            f"section, build the record from that reviewer's Verdict and findings, still passing `role`.")


def _spawn(role: str | None, roles: dict[str, tuple[str, ...]]) -> str:
    """The Codex form of dispatching a role: independent child, agent profile or role skill, brief, restrictions, wait."""
    base = 'call `spawn_agent` with `fork_turns` set to `"none"` (the default forks your whole conversation and ends independence)'
    if role not in roles:
        return base + f", a `message` that carries the full brief, {_WAIT}"
    plugin, restrict, *rest = roles[role]
    name = role.replace("-", "_")
    profile = ROLE_PREFIX + role
    # A profile sets no effort (a role's own would lock the child's), so the effort the source agent states is passed here.
    effort = (f", `reasoning_effort` set to `{rest[0]}` when the tool lists that property (the role's effort; the profile leaves it to "
              f"this call; a `spawn_agent` that does not list it keeps the child on your effort, so omit it there)" if rest else "")
    brief = (f"Build the brief with `nx codex review-brief --role {role} --worktree <the checkout under review> --task <task> "
             f"--ship-when <acceptance> [--pin <uncommitted file>]... [--committed-only]` (it names the worktree, the full "
             f"revision and a digest of each pinned file, it refuses a tree with uncommitted changes you did not pin unless you "
             f"pass `--committed-only` for a review of the committed tree alone, and the child checks all of it before it "
             f"reviews; a tracked file you deleted is pinned with `--pin` as DELETED). The reviewers may share the worktree, "
             f"so leave nothing in it while they run. When you dispatch both reviewers, pass what has come back to `nx codex "
             f"review-collect --revision <the full revision the brief names> --child <task_name> --child <task_name> --sent <task_name>...` with every final message on standard "
             f"input, each after a header line `=== verdict <task_name> ===` (`=== failed <task_name> ===` for a child that closed "
             f"or errored with no verdict). Name with `--sent` each child whose message you pipe in, and no other: the command "
             f"refuses input whose headers are not exactly those children, because a child's own text may contain a line that "
             f"imitates another child's header. Pipe it with `printf %s '<text>' | nx codex review-collect ...` (write each `'` inside the text as "
             f"`'\\''`; use no here document, because a read-only parent's shell cannot create the temporary file it needs). It "
             f"writes no file, so it runs in a read-only parent; call "
             f"it again with all the messages known each time. Act on the first word it prints: HOLD (a target mismatch, or a verdict without the exact `TARGET_OK` line review-check prints for that revision: dispatch "
             f"a new reviewer for that child only, resend the sibling's verdict, and call again with the new reviewer named in `--child` and `--sent` in place of the ended one), "
             f"FAILED (no verdict, or no `## Verdict` block), WAIT (call `wait_agent` again) or DONE. Hold on every verdict "
             f"until it prints DONE. {_parent_stores(role)} " if role in READ_ONLY_ROLES else "")
    return (base + f", a unique `task_name` (lowercase letters, digits and underscores only; a finished child keeps its name, "
            f"so each dispatch needs its own) that begins `{name}_` and ends with the round number, `{name}_r1` for the first "
            f"dispatch and `{name}_r2` for a confirmation pass (never reuse a name){effort}, and a `message` as follows. "
            f"{brief}"
            f"When `spawn_agent` lists the `{profile}` agent type (the profile is installed with `nx codex install-agents`; "
            f"the tool says to omit `agent_type` unless asked, and this is the ask), pass `agent_type` set to `{profile}`: "
            f"the profile is already the child's whole role, so the message carries the brief alone and does not name a role "
            f"skill. When `spawn_agent` does not list it, omit `agent_type` and have the message tell the child to open and "
            f"follow the `{plugin}:{role}` role skill (Codex reads no `$skill` mention in a spawn message, so name the skill, "
            f"give the path of that skill's SKILL.md from your own skill list, and have the child read its SKILL.md and every "
            f"`full-skill-N.md` it lists), then carry the "
            f"brief. Either way the message states the role's tool restrictions as text (the child has all your tools; "
            f"{restrict}), {_WAIT}")


#: A reviewer writes no record in Codex, so a skill that tells its reader what the reviewer produces says that the reader, its parent,
#: stores it. Each entry is an exact replacement; the build fails when the source no longer holds the text (nexus-c6t9v.2.18).
_PARENT_HEADER = ("The substantive-critic agent writes nothing to Nexus in Codex; it returns these in its final message and you, "
                  "its parent, store them as yourself")
PARENT_STORES: dict[str, list[tuple[str, str]]] = {
    "substantive-critique": [
        ("Outputs generated by the substantive-critic agent:", _PARENT_HEADER + ":"),
        ("and `role` as the value you pass as `agent=`;", "and `role` set to `substantive-critic`;"),
        ("the critique as `body`", "the `## Gate record` section of the critic's final message as `body`"),
        ('- **T1 scratch**: Critique notes during analysis via scratch tool: action="put", content="Critique note: {finding}", '
         'tags="critique,review" (promoted to T2 on completion)',
         "- **T1 scratch**: none from the critic, which writes no scratch note"),
        ("- [ ] T2 memory updated with session findings (if multi-session work)",
         "- [ ] The gate record is stored by you from the critic's `## Gate record` section (the critic stores none)"),
        ("**Session Scratch (T1)**: Agent uses scratch tool for ephemeral working notes during the session. Flagged items "
         "auto-promote to T2 at session end.",
         "**Session Scratch (T1)**: the critic only reads it."),
    ],
    "rdr-gate-checklist": [("Outputs generated by the substantive-critic agent (Layer 3):", _PARENT_HEADER + " (Layer 3):")],
    "rdr-fix-checklist": [("Outputs generated by the substantive-critic agent (fix check):", _PARENT_HEADER + " (fix check):")],
    "orchestration": [
        ("Each reviewer's confirmation is its own T2 record: the reviewers pass `role` to `gate_record`, so the two titles differ "
         "and both stay readable.",
         "Each reviewer's confirmation is its own T2 record, which you store from the reviewer's `## Gate record` section (a Codex "
         "reviewer writes none): pass `role` (`code-review-expert` or `substantive-critic`) to `gate_record`, so the two titles "
         "differ and both stay readable.")],
    "orchestration/reference.md": [
        ("(the value the writer passes as `agent=`)", "(the reviewer's role name, `code-review-expert` or `substantive-critic`)"),
        ("because the code reviewer and the critic each write a round-2 confirmation of one commit",
         "because you store one round-2 confirmation for the code reviewer and another for the critic on one commit")],
}


#: The keys of ``PARENT_STORES`` that a build has applied; a build of this repository refuses to finish with one
#: missing (a renamed skill). A build of another tree (a test fixture) carries only some skills, so it is not checked.
_PARENT_APPLIED: set[str] = set()


def _assert_parent_stores_applied() -> None:
    unused = sorted(set(PARENT_STORES) - _PARENT_APPLIED)
    if unused:
        raise ValueError(f"PARENT_STORES entries that no rendered file used: {unused}; the skill or file was renamed or removed")


def _parent_stores_text(key: str, text: str) -> str:
    """*text* of the skill (or file) *key* with its reviewer-writes sentences turned into 'you, the parent, store it'."""
    for old, new in PARENT_STORES.get(key, ()):
        if text.count(old) != 1:
            raise ValueError(f"expected one {old!r} in {key}, found {text.count(old)}: the source moved, update PARENT_STORES")
        text = text.replace(old, new)
    if key in PARENT_STORES:
        _PARENT_APPLIED.add(key)
    return text


def _by_role(template: str):
    return lambda m, roles: template.format(spawn=_spawn(m["r"], roles), **m.groupdict())


def _section(title: str, body: str, until: str) -> tuple[str, str, str]:
    return (f"section {title}", rf"^{title}\n.*?(?=^{until})", body)


RULES: list[tuple[str, str, object]] = [
    # -- sub-agent dispatch: Claude's Agent tool -> Codex spawn_agent + wait_agent
    ("dispatch-role-parenthetical",
     r"Dispatch the \*\*(?P<r>[\w-]+)\*\* agent \(Agent tool, `subagent_type: conexus:(?P=r)`\) with the following relay\.",
     _by_role("Dispatch the **{r}** agent: {spawn}. The `message` carries the following relay.")),
    ("dispatch-line-editor",
     r"Dispatch the `(?P<r>[\w-]+)` agent with the Agent tool \(`subagent_type` `conexus-prose-edit:(?P=r)`, "
     r"`run_in_background` false\)\. The prompt is the text",
     _by_role("Dispatch the `{r}` agent: {spawn}. The `message` is that role line, then the text")),
    ("dispatch-invoke-bold",
     r"Use the Agent tool to invoke \*\*(?P<r>[\w-]+)\*\*:", _by_role("Invoke **{r}**: {spawn}:")),
    ("dispatch-via-backtick",
     r"Dispatch the `(?P<r>[\w-]+)` agent via Agent tool with this relay:",
     _by_role("Dispatch the `{r}` agent: {spawn}. The relay is:")),
    ("dispatch-general-purpose",
     r"Use the Agent tool with `subagent_type=\"general-purpose\"`\.",
     lambda m, roles: "Dispatch it: " + _spawn(None, roles) + "."),
    ("dispatch-general-purpose-tutorial",
     r"Start the agent with the Agent tool, subagent type `general-purpose`, and this prompt:",
     lambda m, roles: "Start the agent: " + _spawn(None, roles) + "; the prompt is:"),
    ("dispatch-general-purpose-agents",
     r"`general-purpose` (agents|subagent) with the Agent tool", r"\1 with `spawn_agent` (no role skill)"),
    ("agent-isolation-worktree",
     r"`isolation: \"worktree\"` on the Agent tool",
     "a git worktree you create first (`git worktree add`), named in the brief as the child's working directory"),
    ("agent-isolation-supports",
     r"The Agent tool supports `isolation: \"worktree\"` natively — it creates a temporary git worktree automatically "
     r"and cleans up if no changes are made\. Prefer this for parallel agent work over manual worktree management\.",
     "`spawn_agent` has no isolation option: create the git worktree yourself before dispatch and name it in the brief "
     "as the child's working directory."),
    ("agent-isolation-prose",
     r"An `isolation: \"worktree\"` dispatch", "A dispatch into a worktree"),
    ("agent-isolation-use",
     r"Use `isolation: \"worktree\"` on Agent tool", "Create the worktree before dispatch and name it in the brief"),
    ("agent-tool-call", r"on the Agent tool call", "on the `spawn_agent` call"),
    ("agent-tool", r"\(?(?:the )?Agent tool\b(?:'s)?", lambda m, roles: m[0].replace("the Agent tool", "`spawn_agent`")
        .replace("Agent tool", "`spawn_agent`")),
    # -- model tiers: Claude model names -> spawn_agent reasoning_effort
    ("model-selection-default",
     r"Default: \*\*(\w+)\*\* \(`[^`]+` pins `model: \w+` in its\s+frontmatter, and an agent's own\s+declaration beats the session "
     r"default, so\s+omitting `model` on\s+`spawn_agent`\s+gets \w+\)\. Pass `model: (\w+)`\s+explicitly for the (\w+) end of the table\s*below:",
     lambda m, roles: (f"Default: **{TIER_EFFORT[m[1]]}** reasoning effort (a Codex child inherits your model and effort "
                       f"unless `spawn_agent` is given `reasoning_effort`, so pass `reasoning_effort: \"{TIER_EFFORT[m[1]]}\"` "
                       f"for this role). Pass `reasoning_effort: \"{TIER_EFFORT[m[2]]}\"` explicitly for the {m[3]} end of the table below:")),
    ("model-selection-critic",
     r"defaults to \*\*sonnet\*\* \(its frontmatter pins it; omitting `model` gets sonnet\)\. Escalate at dispatch time via "
     r"`spawn_agent`'s `model` parameter:",
     "defaults to **medium** reasoning effort (pass `reasoning_effort: \"medium\"`). Escalate at dispatch time with `spawn_agent`'s "
     "`reasoning_effort` parameter:"),
    ("dev-model-label", r"dev-model:(\w+)", lambda m, roles: "dev-effort:" + TIER_EFFORT.get(m[1], m[1])),
    ("model-param", r"model:( ?)(\")?(opus|sonnet|haiku)(\")?",
     lambda m, roles: f"reasoning_effort:{m[1]}{m[2] or ''}{TIER_EFFORT[m[3]]}{m[4] or ''}"),
    ("model-column", r"\| Model \|", "| Effort |"),
    ("model-heading", r"^## Model Selection$", "## Effort Selection"),
    ("model-bold", r"\*\*(Developer )?[Mm]odel\.\*\*", lambda m, roles: f"**{m[1] or ''}{'effort' if m[1] else 'Effort'}.**"),
    ("model-options-comment", r"# Model options: opus \(complex reasoning\), sonnet \(balanced\), haiku \(fast/cheap\)",
     "# Reasoning effort options: high (complex reasoning), medium (balanced), low (fast/cheap)"),
    ("model-summary", r"^model_summary:", "effort_summary:"),
    ("tier-key", r"^  (opus|sonnet|haiku):", lambda m, roles: f"  {TIER_EFFORT[m[1]]}:"),
    ("tier-word", r"\b(opus|sonnet|haiku)\b", lambda m, roles: TIER_EFFORT[m[1]]),
    ("tier-word-capital", r"\b(Opus|Sonnet|Haiku)\b(?! \d)",
     lambda m, roles: TIER_EFFORT[m[1].lower()].capitalize() + "-effort"),
    # -- Claude hooks that Codex does not run for these packages
    ("hook-relay", r"The SubagentStart hook lists its fields and ", "This package registers no hook at the start of a dispatched agent to list the fields; "),
    ("hook-context",
     r"the SubagentStart hook injects T2 memory context into a dispatched agent; SessionStart does not print T2 notes "
     r"\(read them with",
     "this package registers no hook at the start of a dispatched agent, so none injects T2 context into it (whether the thread-start hook runs in a spawned child was not tested); session start does not print T2 notes (read them with"),
    ("hook-not-injected", r"\(not injected by SubagentStart hook\)", "(not injected in Codex)"),
    ("hook-checklist-injection",
     r" \(the SubagentStart hook injects the first five of these questions into every implementer dispatch\)", ""),
    ("hook-start-rules", r"the agent's start-hook rules tell it to re-check its inbox", "tell it in the brief to re-check its inbox"),
    ("hook-sessionstart-routing", r"\(what the SessionStart text points here for\)", "(what the skill list points here for)"),
    ("hook-sessionstart-text", r"Keep any SessionStart text to", "Keep any session-start text to"),
    ("hook-sessionstart-preamble", r"SessionStart", "session start"),
    ("hook-subagentstart", r"SubagentStart", "sub-agent start"),
    # -- conversation tools
    ("ask-user-question-unavailable",
     r"When `AskUserQuestion` is not available \(a headless `claude -p` session\)",
     "When the question tool is not available (a headless `codex exec` session)"),
    ("ask-user-question-the", r"the `?AskUserQuestion`?( tool)?", "the `request_user_input_async` tool"),
    ("ask-user-question-article", r"\ban `?AskUserQuestion`?", "a `request_user_input_async`"),
    ("ask-user-question", r"`?AskUserQuestion`?( tool)?", "`request_user_input_async`"),
    ("handback-orchestration", r"SubagentHandback \(or SendMessage\) to orchestrator", "Your final message to the orchestrator"),
    ("handback-developer",
     r"through SubagentHandback where you have it \(plain final text is not delivered there\), else SendMessage, else your final message",
     "through your final message (Codex returns a child's last message to its caller)"),
    ("send-message", r"`?SendMessage`?", "`send_message`"),
    ("background-verification",
     r"Never `run_in_background`, never `Monitor`\. A dispatched subagent cannot receive Monitor events or "
     r"background-task-completion notifications; those route to the MAIN loop only\. Waiting on either strands the agent\.",
     "Never leave a verification command running in a background terminal session: wait for it to finish inside the turn "
     "and read its output before you hand back."),
    ("background-idle",
     r"Never idle on `run_in_background` or `Monitor` waiting for your own verification to finish\. A dispatched subagent "
     r"cannot receive `Monitor` events or background-task-completion notifications — those route to the MAIN loop only, "
     r"never to you\. Waiting on either strands your turn with no way to resume\.",
     "Never leave your own verification running in a background terminal session and stop: wait for it to finish inside "
     "your turn and read its output before you hand back."),
    ("harness-background",
     r"The harness may run the agent in the background even so: then the tool result only says the agent started, and the "
     r"reply comes later as a message from the agent\. Wait for that message and do nothing else meanwhile\.",
     "Call `wait_agent` to sleep until that message arrives (it returns no content) and do nothing else meanwhile."),
    ("section-resume",
     r"(?s)^## Resuming a Worktree Agent After a `/clear`\n.*?(?=^## )",
     "## Resuming a Worktree Agent\n\nAfter the session is cleared or restarted, prefer a fresh child over resuming the old one: "
     "dispatch it into the same worktree and relay the old one's last-known state (branch, file list, what it had done) in the brief. "
     "Read the worktree's state with `git -C <worktree-path> diff` and `git -C <worktree-path> status --short`, never a bare "
     "`git diff` from another directory. If the coordinator must commit for it, commit pathspec-limited after reading that diff.\n\n"),
    # -- tool discovery
    ("toolsearch-block",
     r"(?s)\*\*Tool names vary by backend \(JetBrains vs LSP\)\.\*\* Load with both variants.*?```\n\n"
     r"Then call `mcp__serena__initial_instructions` for full backend-specific parameter docs\.",
     "**Codex starts Serena with its LSP backend.** Its tools are listed under the `serena` server with the "
     "names below (`mcp__serena__find_symbol` and the like); there is no loading step. Call "
     "`mcp__serena__initial_instructions` for the parameter docs when the server offers it."),
    ("toolsearch-gotcha", r"- \*\*All tools are deferred\.\*\* They do not exist until loaded via `ToolSearch`\. Do Setup above before any call\.",
     "- **Tools come from the `serena` server.** If a tool named here is missing from your tool list, the server did not start or the tool is hidden: say so and fall back to Grep."),
    ("toolsearch-again", r"search for the tools again with ToolSearch when they are not listed, call", "check the tool list again, call"),
    ("toolsearch-parenthetical", r" \(search for (?:it|them|the tools) with ToolSearch when (?:it is|they are) not (?:loaded|listed)\)", ""),
    ("toolsearch-registry", r"\[ToolSearch, ", "["),
    ("jetbrains-names", r"mcp__serena__jet_brains_\w+,\s*", ""),
    ("serena-not-exposed", r"\(its (pattern|file) search is not exposed under Claude Code\)",
     r"(its \1 search is not part of the Codex Serena context)"),
    # -- project instructions, paths and invocations
    ("instructions-file-either", r"AGENTS\.md or CLAUDE\.md", "AGENTS.md"),
    ("instructions-file", r"CLAUDE\.md( files)?", lambda m, roles: "AGENTS.md" + (" files" if m[1] else "")),
    ("section-transcripts",
     r"(?s)^## Main-Session PRE-STEP \(NOT DELEGATABLE\)\n.*?(?=^## Bead Sweeps)",
     "## Transcript Pre-Step\n\nCodex keeps no per-project transcript tree that this audit can mine, so the transcript pre-step "
     "is skipped as if `--no-transcripts` was passed: leave `{transcript_excerpts}` empty and dispatch. The canonical prompt "
     "supports the empty case.\n\n"),
    ("transcripts-fast-path",
     r"if the target project has no `~/\.claude/projects/\*` directory, or `--no-transcripts` was passed, skip the entire pre-step and dispatch",
     "the transcript pre-step is always skipped under Codex (no per-project transcript tree), as it is when `--no-transcripts` is passed: dispatch"),
    ("transcripts-checklist", r"do NOT attempt to glob `~/\.claude/projects/\*` from within the subagent context",
     "do NOT attempt to mine session transcripts from within the subagent context"),
    ("transcripts-prompt", r"Do NOT attempt to glob `~/\.claude/projects/\*` yourself — that tree is not efficiently scannable from a subagent context, and the main session is authoritative",
     "Do NOT attempt to mine session transcripts yourself: the main session is authoritative"),
    ("agent-memory", r"\(`memory: user`, under `~/\.claude/agent-memory/`\)", "(a per-role memory store that Codex does not provide)"),
    ("invocation", r"(?<![\w/])/conexus(-prose-edit)?:([a-z][\w-]*)", r"$conexus\1:\2"),
    ("headless-invocation", r"`claude -p '([^']*)'`", r"`codex exec '\1'`"),
    ("headless-session", r"headless `claude -p`", "headless `codex exec`"),
    ("llm-backend-prerequisite", r"each a `?claude -p`? subprocess",
     "each a headless LLM subprocess (it needs the `claude` CLI on PATH or `anthropic_api_key` set in Nexus config; with "
     "neither, `nx_answer` plan steps fail with \"no LLM backend is available\")"),
    ("llm-backend", r"`?claude -p`? (subprocess|planner|call)", r"headless LLM \1"),
    ("llm-backend-bare", r"`?claude -p`?", "headless LLM"),
    # Codex has no ``continuation-check`` hook, so the command's account of a resume check is dropped
    ("continuation-resume-check", r" With the `restart_continuation_check` setting on,[^\n]*", ""),
    ("claude-code-in-claude-code", r"in Claude Code its full name is `([^`]+)`", r"its full name is `\1`"),
    ("claude-code-mcp", r"in Claude Code look at `/mcp`", "look at `/mcp`"),
    # ``nx dt path`` refuses by the Claude Code markers alone, so the rename below would promise Codex a
    # refusal it does not get (nexus-1gmnm)
    ("dt-path-refusal",
     r"The command refuses a record excluded from AI, or a sensitive document, only when Claude Code runs it; "
     r"there the refusal is final\. When it says it could not check, retry later\. In both cases do not look for "
     r"the file another way\.",
     "Under Codex the command does not refuse. A printed path is not permission to read a record excluded from AI "
     "in DEVONthink, or a sensitive one."),
    ("claude-code", r"Claude Code", "Codex"),
    # -- Claude's scheduled-session and CI vocabulary, and the word "slash command" for a command skill
    ("ccr-agent-list", r", CCR remote agent", ""),
    ("ccr-scheduled", r"scheduled remote CCR", "scheduled runs"),
    ("ccr-schedule-skill",
     r"scheduled remote sessions \(CCR via the `schedule` skill\), GitHub Actions via `anthropics/claude-code-action@v1`,",
     "scheduled sessions, CI jobs,"),
    # the lookbehind leaves a search phrase quoted in a Nexus reference ("retain slash commands") alone
    ("slash-command", r"(?<!retain )\bslash command(s)?\b", r"command skill\1"),
    ("disable-model-invocation",
     r"\(`disable-model-invocation: true`\), so it is out of the model's skill listing;",
     "(`allow_implicit_invocation: false`), so the model does not pick it by itself;"),
]
_COMPILED = [(name, re.compile(pattern, re.M), replacement) for name, pattern, replacement in RULES]


def translate(text: str, roles: dict[str, tuple[str, ...]]) -> str:
    """Apply the Claude-to-Codex table in order."""
    for _name, pattern, replacement in _COMPILED:
        text = pattern.sub((lambda m, r=replacement: r(m, roles)) if callable(replacement) else replacement, text)
    return text


def _host_line(text: str, prefix: str, replacement: str) -> str:
    """Replace one host-specific instruction and fail the build if its source moved."""
    lines = [line for line in text.splitlines() if line.startswith(prefix)]
    if len(lines) != 1:
        raise ValueError(f"expected one Codex adapter input starting with {prefix!r}, found {len(lines)}")
    return re.sub(r"^" + re.escape(lines[0]) + r"$", lambda _: replacement, text, count=1, flags=re.M)


def _tutorial_identity(body: str) -> str:
    """Keep the tutorial workspace UUID separate from the thread's MCP mailbox."""
    body = _host_line(body, "(a) On a host without", "(a) The tutorial needs shell access. Stop if it is unavailable.")
    body = _host_line(body, "The one source of a session id",
        "Use the current thread's `CODEX_THREAD_ID` as the lower-case UUID for the tutorial's `session:` line, "
        "title prefixes and cleanup guard. If absent or malformed, stop before writing. Never address mail to it.")
    body = body.replace("(d) Run `nx identity show`, then look",
        "(d) Read this thread's `mailbox/i…` with `mcp__nexus__tuple_subscriptions`. "
        "For progress naming only, run `nx identity show`. Stop on a mismatched identity or service error. "
        "An unbound shell alone is normal. Then look")
    body = body.replace("when `nx identity show` reports kind `seat`",
                        "when the CLI reports kind `seat` for that same bound identity")
    body = body.replace("no identity in lessons 4 and 5,", "no identity in lessons 4 and 5, no shell identity in lesson 5,")
    body = _host_line(body, "- `asks-record`:",
        "- `asks-record` requires project `asks`, exact title `<identity id>/tutorial-practice/<version>` and the "
        "thread's current `mcp__nexus__tuple_subscriptions` identity. Before removal read the exact record "
        "in project `asks` and require its `tuple_id` to match the corresponding `created: mail` line "
        "from this run. Check this pair before removing either line. Skip the delete and report any uncertain, "
        "missing or replaced record. Never delete a whole project.")
    body = body.replace(" (or by the drain hook first, which the lesson reports)", "")
    return _host_line(body, "- Mail goes to",
        "- Address mail only to this thread's identity from `mcp__nexus__tuple_subscriptions`. Without one, "
        "lessons 4 and 5 are expected skips. Write no lesson data and mark each skip as done.")


def _board_lesson(body: str) -> str:
    body = _host_line(body, "Run `nx identity show`",
        "Read your `mailbox/i…` identity with `mcp__nexus__tuple_subscriptions`. Without one, write nothing "
        "and take the expected skip. Run `nx identity show` before the CLI exercise. If it says "
        "'this process holds no identity', take the read-only path. Inspect the board with `nx ask list` "
        "and, if an ask exists, `nx ask show` on one ref. Skip all writes and answers and go to Check. "
        "A different identity or service error is a failure. Stop and report it. Only continue with matching identities.")
    body = _host_line(body, "Run `nx ask show` on that ref and read",
        "Read `nx ask show REF --json` for that practice ref. If an answer already exists, stop without touching it. "
        "Ask the user for a few words choosing option 1. With their explicit answer run "
        "`nx ask answer REF 1 --expect VERSION --via mediator --user-words \"USER WORDS\"` for this ref alone, "
        "passing the exact words as one literal argument. On refusal or failure, report it and leave the answer "
        "record alone. Only after success add `created: asks-record asks/<your id>/tutorial-practice/<version>` "
        "and `created: mail mailbox/<your id> <tuple id>` with the tuple ID printed by the command.")
    body = _host_line(body, "The answer sent a reply",
        "Claim once with `mcp__nexus__tuple_in` as in lesson 4. Match `tuple.id` to the tuple ID printed by "
        "`nx ask answer` and check "
        "`dims.correlation_id` of `ask:tutorial-practice@<version>`. Only for that reply call "
        "`mcp__nexus__tuple_ack` with its `claim_id` and `claimant`. On a mismatch or error, return any "
        "unhandled claim immediately with `mcp__nexus__tuple_release` using the same pair. A missing or "
        "unmatched claim is inconclusive. Never consume other mail.")
    body = _host_line(body, "No identity: pass.",
        "No mailbox is an expected skip. With a mailbox but no shell identity, a successful read-only walkthrough "
        "is also an expected skip. Report which one and record `lesson_done:` without creating an ask. A failed read fails the lesson.")
    body = _host_line(body, "Not-found path: run `nx ask show`",
        "Not-found path: verify the current answer with `nx ask show REF --json` as in `$conexus:mailbox`. "
        "Require choice 1 and the expected version, a successful ack and a fresh `mcp__nexus__tuple_rd` on "
        "`mailbox/<your id>` with `n` 100 without the reply. A full page is inconclusive. A refused answer fails.")
    body = _host_line(body, "Delete the two records this lesson wrote",
        "Only remove records confirmed created by this run. Check the cleanup guards before deleting each one. "
        "Require the answer's current `tuple_id` to match the saved mail ID. Never remove an answer after a "
        "refusal or replacement. Skip its command and retain any uncertain entries for review.")
    return _host_line(body, "Then run `nx memory get --project threads",
        "For each deletion you performed, run `nx memory get --project PROJECT --title TITLE` with its exact "
        "project and title and verify that record is gone. Report retained records separately. Leave the reply "
        "mail alone if it was not acknowledged.")


#: Codex 0.179.0-alpha.5.1 injects a selected plugin skill as its first 8,000 BYTES (frontmatter included) and says nothing when it
#: cuts, and one shell tool call returns at most 40,000 characters of output (measured on this build with gpt-5.5: a 32 KB file comes
#: back whole, a 48 KB one is cut to 40,000 with a "Warning: truncated output" line at the head of the output; the cap is unverified
#: for other models; nexus-kw1qs, tests/test_codex_skill_window.py). ``PART_BYTES`` is 16,000 because three parts of that size in one
#: command would pass the cap, so the stub says to read each part on its own. So a skill whose rendered text is over
#: ``SKILL_TARGET_BYTES`` (the first cap less a margin) is written as a stub SKILL.md, the same frontmatter and an instruction to
#: read its parts in order, and the rendered text goes unchanged into parts of at most ``PART_BYTES`` each (the framing lines below
#: included), split at a heading, else a blank line, else a line end. The parts sit beside SKILL.md, not under ``references/``, so
#: every relative link in the text still resolves; Codex lists a skill only by its SKILL.md.
SKILL_INJECT_CAP_BYTES: int = 8000
SKILL_TARGET_BYTES: int = 7000
PART_BYTES: int = 16000
PART_NAME: str = "full-skill-{n}.md"
#: A region of a skill's rendered text between these two lines is copied into its stub (the rules that must hold even when the model
#: reads nothing else). The markers stay in the text: an HTML comment.
#: ``scripts/codex/hard-stops/<skill>.md`` holds a region (markers included) that the renderer puts at the head of that skill's text. A
#: skill's rules are marked here, on the Codex side, so the Claude skill sources stay as they are.
HARD_STOPS_DIR: Path = ADAPTERS / "hard-stops"
HARD_STOPS_OPEN: str = "<!-- hard-stops -->\n"
HARD_STOPS_CLOSE: str = "<!-- /hard-stops -->\n"
_HARD_STOPS = re.compile(re.escape(HARD_STOPS_OPEN) + r"(.*?)" + re.escape(HARD_STOPS_CLOSE), re.S)


def _tail_line(name: str, k: int, n: int) -> str:
    return f"Next: {PART_NAME.format(n=k + 1)}" if k < n else f"End of skill {name}"


def _part_head(name: str, k: int, n: int) -> str:
    """The two lines that open part *k* of *n*, and the blank line after them."""
    return (f"Part {k} of {n} of {name}\nThis part ends with the line `{_tail_line(name, k, n)}`. If this output begins with "
            f"`Warning: truncated output`, or does not end with that line, it was cut: stop, and read the file again in line ranges.\n\n")


def _part_tail(name: str, k: int, n: int) -> str:
    return f"\n\n{_tail_line(name, k, n)}\n"


def _frame(payload: str, name: str, k: int, n: int) -> str:
    return _part_head(name, k, n) + payload + _part_tail(name, k, n)


def _split_parts(text: str, limit: int = PART_BYTES) -> list[str]:
    """``text`` as consecutive pieces of at most ``limit`` UTF-8 bytes whose concatenation is ``text``. A piece ends before a heading
    line when one falls in its second half, else after a blank line, else after any line end, else at a character boundary."""
    lines = text.splitlines(keepends=True)
    parts: list[str] = []
    piece: list[str] = []
    size = 0

    def flush(upto: int) -> None:
        nonlocal piece, size
        parts.append("".join(piece[:upto]))
        piece = piece[upto:]
        size = sum(len(x.encode("utf-8")) for x in piece)

    for line in lines:
        while len(line.encode("utf-8")) > limit:  # a single line longer than a part: cut it at a character boundary
            room = limit - size
            cut = len(line.encode("utf-8")[:max(room, 0)].decode("utf-8", "ignore")) if room > 0 else 0
            if cut == 0:
                flush(len(piece))
                continue
            piece.append(line[:cut])
            flush(len(piece))
            line = line[cut:]
        n = len(line.encode("utf-8"))
        while piece and size + n > limit:
            sizes = [len(x.encode("utf-8")) for x in piece]
            heads = [i for i, x in enumerate(piece) if i and x.startswith("#") and sum(sizes[:i]) * 2 >= limit]
            blanks = [i + 1 for i, x in enumerate(piece) if x.strip() == "" and i + 1 < len(piece) and sum(sizes[:i + 1]) * 2 >= limit]
            flush(heads[-1] if heads else blanks[-1] if blanks else len(piece))
        piece.append(line)
        size += n
    if piece:
        flush(len(piece))
    return [x for x in parts if x]


def _hard_stops(text: str) -> str:
    """The regions of *text* marked as hard stops, in order, one blank line apart ("" when it has none)."""
    return "\n".join(m.strip("\n") + "\n" for m in _HARD_STOPS.findall(text))


def _skill_files(text: str) -> dict[str, str]:
    """The files of one rendered skill, by name: SKILL.md alone when it fits, else its stub and the numbered parts."""
    if len(text.encode("utf-8")) <= SKILL_TARGET_BYTES:
        return {"SKILL.md": text}
    raw = text.split("---\n", 2)[1]
    front = "---\n" + raw + "---\n"
    name = next(line.removeprefix("name: ").strip() for line in raw.splitlines() if line.startswith("name: "))
    # the framing of a part is at most this long (a three-digit number of parts is far past what a skill reaches)
    overhead = max(len((_part_head(name, k, 999) + _part_tail(name, k, 999)).encode("utf-8")) for k in (998, 999))
    payloads = _split_parts(text, PART_BYTES - overhead)
    assert len(payloads) < 100, f"{name}: {len(payloads)} parts"
    parts = {PART_NAME.format(n=i): _frame(payload, name, i, len(payloads)) for i, payload in enumerate(payloads, 1)}
    listed = ", ".join(f"`{n}`" for n in parts)
    first = next(iter(parts))
    many = len(parts) > 1
    where = (f"{'these files, which sit' if many else 'this file, which sits'} in the directory that contains this SKILL.md "
             "(the `<path>` line above this text gives this SKILL.md's path)")
    if many:
        how = (f"Read every part, in that order, from the first line to the last, with a shell command of its own for each, such as "
               f"`cat <that directory>/{first}`, before you act on this skill. Never read two parts in one command: the tool cuts a long "
               f"output. Each part starts with `Part k of {len(parts)} of {name}` and ends with `Next: full-skill-<k+1>.md`, or with "
               f"`End of skill {name}` for the last.")
    else:
        how = (f"Read it from the first line to the last, with a shell command such as `cat <that directory>/{first}`, before you act "
               f"on this skill. It starts with `Part 1 of 1 of {name}` and ends with `End of skill {name}`.")
    stub = (f"This skill is long, and Codex shows only the start of a long skill file, so its full text is in {where}: {listed}. {how} "
            "Output that begins with `Warning: truncated output`, or that does not end with that last line, is cut: read the part again "
            "in line ranges, such as `sed -n '1,100p' <file>`, then 101 to 200, and so on. If you cannot read every part, or a part "
            "still shows a truncation marker, stop and tell the user, or, as a spawned child with no user, report it as your result: "
            "take no action this skill describes (no write, send, push, delete, install or Nexus claim or acknowledge). Do not act on "
            "the description alone.\n")
    if stops := _hard_stops(text):
        stub += f"\nHard stops, which hold whatever else you read (they are repeated in the full text):\n\n{stops}"
    return {"SKILL.md": front + "\n" + stub, **parts}


def _skill(path: Path, name: str, role: bool, roles: dict[str, tuple[str, ...]]) -> str:
    _, raw, body = path.read_text(encoding="utf-8").split("---\n", 2)
    # Command argument hints follow Claude syntax and can be invalid YAML.
    description = next(line.removeprefix("description: ").strip() for line in raw.splitlines()
                       if line.startswith("description: "))
    if description.startswith('"'):
        description = json.loads(description)
    if role:
        description = f"Apply the {name} role when explicitly requested. {description}"
    if name in {"mailbox", "peer-messaging"}:
        description = ("Read, claim and acknowledge Nexus mailbox messages in a Codex thread." if name == "mailbox"
                       else "Coordinate with Codex children and Nexus peers across hosts, send requests and wait for replies.")
        body = (ADAPTERS / "messaging.md").read_text(encoding="utf-8")
    if name == "tutorial":
        body = _tutorial_identity(body)
    if name == "asks":
        body = _host_line(body, "- Not for raising an ask",
            "- For raising an ask follow the project's board rules. For incoming mail, use `$conexus:mailbox` "
            "and verify the current answer including its answer and tuple IDs via `nx ask show REF --json` before acting.")
        body = _host_line(body, "`nx ask answer --via mediator` resolves",
            "The shell needs its own Nexus session to record a mediated answer. The MCP mailbox alone cannot "
            "establish this. Never set a session variable from a Codex thread UUID or a mailbox ID.")
    if name in {"prose-edit", "prose-cut"}:
        start = body.index("Run every command from the directory")
        end = body.index("| Name | Command prefix |", start)
        body = body[:start] + ("Run the scripts from the project directory. Resolve each path against the installed "
                              "plugin and pass each argument separately, quoting paths with spaces.\n\n") + body[end:]
    if name == "prose-edit":
        start = body.index("3. `allow_rules.missing`")
        end = body.index("3b. The MarkupEditor check", start)
        body = body[:start] + "3. Use Codex permissions for temporary files. Skip the Claude permissions step.\n" + body[end:]
    if name == "proactive-work":
        body = _host_line(body, "Use the host's session scheduler",
            "In Codex Desktop, use the available automation tool for a heartbeat in the current thread. "
            "List or inspect existing schedules first. Reuse the matching heartbeat or update it by ID. "
            "Keep the device and Desktop available. If thread scheduling is unavailable, report that and "
            "offer pickup on the next ordinary turn. Never substitute a separate job or a background service. "
            "The optional `nx codex wake --idle-only` watcher handles receipts separately. "
            "For a pre-existing handoff, read only this thread's relevant mail turns with tool outputs "
            "when available. Use the task records across compaction.")
    if name == "setup":
        # The Claude text assumes a running server; Codex also needs the CLI first and writes user-level servers.
        body = body.replace("# Set up Nexus\n", (ADAPTERS / "setup-prerequisite.md").read_text(encoding="utf-8") + "# Set up Nexus\n", 1)
        body = body.rstrip() + "\n" + (ADAPTERS / "setup-servers.md").read_text(encoding="utf-8")
    header = _adapt(json.dumps(description, ensure_ascii=False), roles).strip()
    guidance = (ADAPTERS / "guidance.md").read_text(encoding="utf-8")
    body = _parent_stores_text(name, _adapt(body.lstrip(), roles))
    if name == "orchestration":
        body = _host_line(body, "To send a directive or other message",
            "For your own active Codex child use `send_message` with its task name or agent ID, then `wait_agent` "
            "for its reply. For Nexus mail, have the recipient confirm its own `mailbox/i…` with "
            "`mcp__nexus__tuple_subscriptions`. Never address Nexus mail to a Codex task name or thread UUID. "
            "Follow `$conexus:peer-messaging` for host delivery and `$conexus:mailbox` for claims.")
    if (stops := HARD_STOPS_DIR / f"{name}.md").exists():
        body = stops.read_text(encoding="utf-8") + "\n" + body
    if role:
        guidance += (f"\n**Tool restrictions for this role (advisory in Codex, so the dispatching message repeats them):** "
                     f"{roles[name][1]}.\n")
    if role and name in READ_ONLY_ROLES:
        # The skill is the fallback when no profile is installed, so it carries the profile's rule and trims, not a mandatory write.
        assert PERSIST_SENTENCE in guidance, "the shared guidance no longer says how a note is kept; update PERSIST_SENTENCE"
        guidance = guidance.replace(PERSIST_SENTENCE, READ_ONLY_SCRATCH) + "\n" + reviewer_rule(nexus_write_tools(), marked=True)
        body = _reviewer_trim(body)
    return f"---\nname: {name}\ndescription: {header}\n---\n\n{guidance}\n{body}"


# --- Codex agent profiles (RDR-268 Steps 9, 10 and 12) -----------------------
# A Codex role file may carry `name`, `description` and `developer_instructions` and little else that we want: any key
# Codex does not know drops the whole role (agent-roles/src/agent_role_config.rs at rust-v0.177.4), `model` and
# `model_reasoning_effort` are applied AFTER spawn_agent's own `model` and `reasoning_effort` and would lock them (so a
# conductor could no longer escalate a role's effort, and a model the parent lacks fails the spawn), and `mcp_servers` and
# `disabled_tools` are ignored or reject the role. So a profile is these three keys and the role's body.
ROLE_PREFIX = "nexus-"
MANAGED_MARKER = "# conexus-managed role file"
READ_ONLY_ROLES = ("code-review-expert", "substantive-critic")
#: The sentence of ``scripts/codex/guidance.md`` that tells a skill's reader to promote a scratch note; a reviewer writes none.
PERSIST_SENTENCE = ("Scratch is for the session. Persist anything you need after it ends with\n`scratch_manage` `promote`; a "
                    "`flag` is written to T2 only when the server stops or lets the store go.")
READ_ONLY_SCRATCH = "Scratch is for the session. You write nothing to it: your parent keeps anything that has to outlast it."

CODEX_CONTEXT = """## Codex role context

You run as a child agent started with `spawn_agent`. Your final message is your handback to the agent that started you,
so it carries everything the caller needs. Tool restrictions for this role (advisory: a child has all of its parent's
tools): {restrict}. The shared reference files named below (the Shared Context Protocol and the Relay Template) ship in the
conexus plugin's `resources/agent-shared` directory, next to its skills; read one only when you need it.
"""

REVIEWER_RULE_TITLE = "## Read-only reviewer (Codex)"
#: The one Nexus tool that both reads and writes; its read actions stay the reviewer's.
READ_ACTIONS: dict[str, tuple[str, ...]] = {"scratch": ("search", "list", "get")}
_WRITE_TOOLS_PROBE = """
import asyncio, json
from nexus.mcp import catalog, core

async def wire(server):
    return [t.model_dump(mode="json", by_alias=True, exclude_none=True) for t in await server.list_tools()]

print(json.dumps({s.name: [t["name"] for t in asyncio.run(wire(s)) if not (t.get("annotations") or {}).get("readOnlyHint")]
                  for s in (core.mcp, catalog.mcp)}))
"""


@functools.lru_cache(maxsize=4)
def nexus_write_tools(root: Path = ROOT) -> tuple[str, ...]:
    """The model-visible names of every tool the Codex-served Nexus servers do not mark read-only (``readOnlyHint`` not true).

    Read from the servers themselves (a child process with ``NX_MCP_HOST=codex``, the tool list a Codex host is shown), so a
    tool added to the servers lands in the reviewer rule without an edit here."""
    env = {**os.environ, "NX_MCP_HOST": "codex", "PYTHONPATH": os.pathsep.join(filter(None, [str(root / "src"), os.environ.get("PYTHONPATH")]))}
    done = subprocess.run([sys.executable, "-c", _WRITE_TOOLS_PROBE], env=env, cwd=root, capture_output=True, text=True, timeout=240)
    if done.returncode:
        raise SystemExit(f"cannot list the Nexus servers' tools for the reviewer rule:\n{done.stderr[-1500:]}")
    served = json.loads(done.stdout.splitlines()[-1])
    return tuple(sorted("mcp__" + server.replace("-", "_") + "__" + tool for server, tools in served.items() for tool in tools))


def reviewer_rule(write_tools: tuple[str, ...], marked: bool = False) -> str:
    """The read-only rule of the two reviewer profiles; the tools it forbids are the servers' non-read-only ones. With *marked*,
    the paragraphs that must hold when nothing else is read sit between hard-stop markers (a skill's stub copies them)."""
    assert write_tools, "no Nexus write tool was listed: the reviewer rule would forbid nothing"
    mixed_names = {f"mcp__nexus__{name}" for name in READ_ACTIONS}
    listed = ", ".join(f"`{t}`" for t in write_tools if t not in mixed_names)
    mixed = "; ".join(f"`mcp__nexus__{name}` has read and write actions: its {', '.join(f'`{a}`' for a in actions)} actions are yours "
                      f"and every other action is not" for name, actions in READ_ACTIONS.items())
    o, c = (HARD_STOPS_OPEN, HARD_STOPS_CLOSE) if marked else ("", "")
    return f"""{REVIEWER_RULE_TITLE}

{o}You are a read-only reviewer. Change no file: no edits, no `git add`, `commit`, `push`, `stash`, `checkout` or `reset`, no
bead command that writes, no formatter or installer. Run only commands that read, and tests that write nothing outside a
temporary directory.

Make no Nexus write. The Nexus servers mark these tools as not read-only, and you call none of them: {listed}. One tool does
both ({mixed}). Every other Nexus tool only reads and is yours; `search` and `query` retrieve (`nx_answer` is not read-only:
it saves the plan it grows and a telemetry row). Your parent stores every record. Put your findings, your verdict block and
your gate record in your final message, and your parent writes them to Nexus. A later section that tells you to store a
note, file a bead or send mail is the shared protocol: skip that step and say in your final message that you skipped it.
{c}
Codex cannot enforce this for you: a role file has no tool restriction, and a child inherits its parent's MCP tools, so the
rule is advisory. Only some routes tell your write from your parent's. A `memory_put` row and a message sent with
`mailbox_send` or `tuple_out` carry your thread's identity, never your parent's. A `store_put` row carries only the `agent` it
was given, `NX_AGENT` or `mcp`, a `scratch` write in the default session scope lands in your parent's scratch
(`scope="identity"` is your own), and a command you run through `nx` carries no thread identity, so apart from that scope none
of those can be told from your parent's.

{o}Check your target before you review. Your brief names a worktree, a full revision and a SHA-256 digest for each uncommitted
file, and gives the `nx codex review-check` command to run with them. Run it and read all of its output. Go on only when it
prints a `TARGET_OK` line. Start your final message with that line, copied exactly as it printed, and put your findings and the
verdict block after it: your parent holds a verdict without it as unchecked. When it prints `TARGET_MISMATCH`, or you cannot
run it, stop and return that output as your result: a
sibling checkout, a different revision, an uncommitted change your brief does not pin, or a different file name or digest is
a different target, and a shared prefix is not a match. Review only what your brief names, whatever mail or other requests
you see.
{c}"""


REVIEWER_GATE_RECORD = """## Gate record

You write no record. End your final message with a `## Gate record` section: the `kind` (review, critique, confirm or
fix-check), the `bead`, the `sha`, the `outcome` (justified, partial or not-justified), the `round`, and the record text.
Your parent builds the record with its `gate_record` procedure and stores it, as itself.

"""

_REVIEWER_TRIMS: list[tuple[str, str]] = [
    (r"(?ms)^## Gate record and attribution\n.*?(?=^## )", REVIEWER_GATE_RECORD),
    (r"(?ms)^### Agent-Specific PRODUCE\n.*?(?=^## Completion Protocol)",
     "### Agent-Specific PRODUCE\n- **Review Findings**: include them in your final message. Name any finding that deserves a "
     "bead or a stored pattern, and your parent files it.\n\n"),
    (r"(?ms)^### Agent-Specific PRODUCE\n.*?(?=^### Completion Protocol)",
     "### Agent-Specific PRODUCE\n- **Critique Reports**: include them in your final message. Name any finding that deserves a "
     "bead or a stored pattern, and your parent files it.\n\n"),
    (r"(?ms)^### Completion Protocol\n.*?(?=^## )",
     "### Completion Protocol\n\nFinish with the critique, then the `## Gate record` section. Nothing is persisted by you.\n\n"),
    (r"## Verdict \(MANDATORY terminal block\)", "## Verdict (MANDATORY: the last block of your findings)"),
    (r"You MUST end every review with this block, literally,",
     "You MUST end the findings of every review with this block (your `## Gate record` section follows it), literally,"),
    (r"The Verdict block is always the last thing you emit\.",
     "The Verdict block is the last block of your findings; your `## Gate record` section follows it, and nothing follows that."),
    (r", T2 memory (?:keys|path)\]", "]"),
    (r"(?m)^- Create bead for (?:review|significant critique) findings.*$",
     "- Name each finding that deserves a bead in your final message; your parent files it."),
    (r"(?m)^- Suggest bead updates.*$", "- Name any bead update in your final message; your parent applies it."),
    (r"(?m)^- \[ \] Where the project has a `\.beads/` directory, beads created.*$",
     "- [ ] Each critical issue that needs a bead is named in your final message"),
    (r"(?m)^Store significant critique findings via store_put tool.*$",
     "Name significant findings that reveal patterns worth remembering in your final message; your parent stores them."),
]


def _reviewer_trim(body: str) -> str:
    """*body* with every step that has a reviewer write a record, file a bead or store a note turned into 'say so to your parent'."""
    for pattern, replacement in _REVIEWER_TRIMS:
        body = re.sub(pattern, replacement.replace("\\", "\\\\"), body)
    return body


def _toml_text(value: str) -> str:
    """*value* as a TOML multi-line basic string."""
    escaped = value.replace("\\", "\\\\").replace('"""', '""\\"')
    if escaped.endswith('"'):  # a quote right before the closing three would join them
        escaped = escaped[:-1] + '\\"'
    return '"""\n' + escaped + '"""'


def _role_toml(path: Path, stem: str, roles: dict[str, tuple[str, ...]], label: str) -> str:
    """The Codex role file of one shared role source: three keys, the role's body in its Codex form."""
    _, raw, body = path.read_text(encoding="utf-8").split("---\n", 2)
    description = next(line.removeprefix("description: ").strip() for line in raw.splitlines()
                       if line.startswith("description: "))
    if description.startswith('"'):
        description = json.loads(description)
    summary = json.loads(_adapt(json.dumps(description, ensure_ascii=False), roles))
    body = _adapt(body.lstrip(), roles)
    # a role file has no plugin root to resolve a resource link against: keep the link's text, drop its target
    body = re.sub(r"\[([^\]]+)\]\(\$\{PLUGIN_ROOT\}[^)]*\)", r"\1", body)
    body = re.sub(r"`\$\{PLUGIN_ROOT\}/skills/([\w-]+)/SKILL\.md`", r"the `\1` skill", body)
    instructions = CODEX_CONTEXT.format(restrict=roles[stem][1]) + "\n"
    if stem in READ_ONLY_ROLES:
        body = _reviewer_trim(body)
        instructions = reviewer_rule(nexus_write_tools()) + "\n" + instructions
    name = ROLE_PREFIX + stem
    return (f"{MANAGED_MARKER}, generated from {label} by scripts/build_codex_plugins.py; nx codex install-agents (run it "
            f"again) and nx upgrade keep it current and replace edits. Delete this line to keep your own copy.\n"
            f"name = {json.dumps(name)}\ndescription = {json.dumps(summary, ensure_ascii=False)}\n"
            f"developer_instructions = {_toml_text(instructions + body)}")


def _servers(plugin: str, root: Path = ROOT) -> dict:
    if plugin == "sn":
        source = json.loads((root / "sn/.mcp.json").read_text(encoding="utf-8"))
        serena = source["serena"]
        pin = serena["args"][serena["args"].index("--from") + 1]
        return {
            "serena": {"type": "stdio", "command": serena["command"],
                       "args": ["--from", pin, "serena", "start-mcp-server", "--context", "codex",
                                "--enable-web-dashboard", "false", "--enable-gui-log-window", "false"]},
            "context7": {"type": "streamable-http", "url": source["context7"]["url"]},
        }

    def script(path: str) -> dict:
        return {"type": "stdio", "command": "uv",
                "args": ["run", "--no-config", "--no-project", "--python", ">=3.12",
                         "${PLUGIN_ROOT}/" + path]}

    # nx-mcp-codex is a console script of the conexus wheel: it needs no uv, no network and no version check of its
    # own, and a wheel that predates Codex support does not have it. It sets NX_MCP_HOST=codex itself.
    return {"nexus": {"type": "stdio", "command": "nx-mcp-codex", "args": []},
            "nexus-catalog": {"type": "stdio", "command": "nx-mcp-catalog", "args": [],
                              # Codex rejects other keys here; the catalog server reads its host profile from env.
                              "env": {"NX_MCP_HOST": "codex"}},
            "sequential-thinking": script("mcp/sequential_thinking.py")}


def _verify_ref(root: Path, ref: str, names: list[str]) -> None:
    """Refuse a marketplace whose ref exists but holds no Codex package.

    A ref that does not exist yet is the normal state while preparing a release:
    the tag is cut from the tree this build renders. Only local refs are read, so a clone without the tags (a shallow CI
    checkout) skips the check too: it says so on stderr and never reads as a pass.
    """
    def git(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True)

    if git("rev-parse", "-q", "--verify", f"{ref}^{{commit}}").returncode != 0:
        sys.stderr.write(f"note: ref {ref} was not found in this clone, so the check that it holds the Codex packages was "
                         f"skipped (expected before the release is cut; fetch the tags to run it)\n")
        return
    missing = [f"codex/{name}/plugin.json" for name in names
               if git("cat-file", "-e", f"{ref}:codex/{name}/plugin.json").returncode != 0]
    if missing:
        raise ValueError(
            f"ref {ref} already exists and does not contain {', '.join(missing)}, so a marketplace that "
            f"names it cannot install. The ref predates the Codex packages: bump the version, then "
            f"render again (--local renders a preview marketplace, --skip-ref-check skips this check)")


def build(output: Path, *, root: Path = ROOT, local: bool = False, verify_ref: bool = True) -> None:
    """Write a complete, relocatable marketplace under output.

    The default marketplace names the git ref of the client release and is checked
    against it. local=True writes a preview marketplace whose plugins are the
    rendered directories themselves; it names no ref and checks none.
    """
    version = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    market = json.loads((root / ".claude-plugin/marketplace.json").read_text(encoding="utf-8"))
    entries = []
    written: set[Path] = set()
    _PARENT_APPLIED.clear()
    roles = _roles(root)
    if verify_ref and not local:
        wanted = [e for e in market["plugins"] if e["name"] in DESCRIPTIONS]
        for ref in sorted({e["source"]["ref"] for e in wanted}):
            _verify_ref(root, ref, [e["name"] for e in wanted])

    def write(dest: Path, content: str, executable: bool = False) -> None:
        if dest in written:
            raise ValueError(f"two inputs produce {dest}")
        written.add(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(content, encoding="utf-8", newline="\n")
        if executable:
            dest.chmod(0o755)

    for entry in market["plugins"]:
        name = entry["name"]
        if name not in DESCRIPTIONS:
            continue
        source = entry["source"]
        if entry["version"] != version or source["ref"] != "v" + version:
            raise ValueError(f"bump the Claude marketplace to v{version} first")
        package = output / "codex" / name
        where = ({"source": "local", "path": f"./codex/{name}"} if local else
                 {"source": "git-subdir", "url": source["url"], "ref": source["ref"], "path": f"./codex/{name}"})
        entries.append({"name": name, "source": where,
                        "policy": {"installation": "AVAILABLE", "authentication": "ON_INSTALL"},
                        "category": "Productivity"})
        manifest = {
            "$schema": "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json",
            "name": name, "version": version, "description": DESCRIPTIONS[name],
            "author": market["owner"], "license": "AGPL-3.0-or-later",
        }
        if name in HOOK_PACKAGES:
            # An Agent Plugins package has no default hooks/hooks.json: Codex reads hooks only from this declaration
            # (codex-rs/core-plugins/src/agent_plugin_manifest.rs, RDR-268 H1).
            manifest["extensions"] = {"com.openai": {"hooks": "./hooks/hooks.json"}}
            write(package / "hooks/hooks.json", _json(json.loads((ADAPTERS / "hooks.json").read_text(encoding="utf-8"))))
            write(package / "hooks/guidance.md", (ADAPTERS / "guidance.md").read_text(encoding="utf-8"))
            write(package / "hooks/mail-wake.md", (ADAPTERS / "mail-wake.md").read_text(encoding="utf-8"))
            scripts = root / source["path"] / HOOK_SCRIPTS_SOURCE
            listed = {}
            for rel in guard_script_files(scripts):
                text = (scripts / rel).read_text(encoding="utf-8")
                write(package / HOOK_SCRIPTS_SOURCE / rel, text, bool((scripts / rel).stat().st_mode & 0o111))
                listed[rel] = hashlib.sha256(text.encode("utf-8")).hexdigest()
            # What the package ships under hooks/scripts, for ``nx doctor``: the plugin's contents hash covers these files, so an edited,
            # removed or extra one makes Codex ask for approval again and skip the hooks. It travels with the package, so a plugin-only
            # release that changes a script changes it too (nexus-e7rm4).
            write(package / SCRIPTS_MANIFEST, _json(listed))
        write(package / "plugin.json", _json(manifest))
        if name in {"conexus", "sn"}:
            write(package / "mcp.json", _json({
                "$schema": "https://agent-plugins.org/schemas/1.0.0/mcp.schema.json",
                "mcpServers": _servers(name, root),
            }))
        if name == "sn":
            write(package / "skills/symbol-and-docs/SKILL.md", (ADAPTERS / "symbol-and-docs.md").read_text())
            continue
        base = root / source["path"]
        files = subprocess.check_output(
            ["git", "ls-files", "-z", "--", "skills", "commands", "agents", "resources", "mcp", "registry.yaml"],
            cwd=base, text=True,
        )
        if name == "conexus":
            files += subprocess.check_output(
                ["git", "ls-files", "--error-unmatch", "-z", "--", "launch/_stdio_loop.py"], cwd=base, text=True)
        for rel in filter(None, files.split("\0")):
            path = base / rel
            if path.is_symlink() or not path.is_file():
                raise ValueError(f"expected a regular source file at {path}")
            if path.name == "SKILL.md" or path.parent.name in {"commands", "agents"}:
                skill = path.parent.name if path.name == "SKILL.md" else path.stem
                for file, text in _skill_files(_skill(path, skill, path.parent.name == "agents", roles)).items():
                    write(package / "skills" / skill / file, text)
                if path.parent.name == "agents":
                    write(package / "agents" / f"{ROLE_PREFIX}{skill}.toml", _role_toml(path, skill, roles, f"{source['path']}/{rel}"))
                # Claude keeps a user-only skill out of the model's list; Codex does that through this policy file.
                if re.search(r"^disable-model-invocation:\s*true\s*$",
                             path.read_text(encoding="utf-8").split("---\n", 2)[1], re.M):
                    write(package / "skills" / skill / "agents/openai.yaml",
                          "policy:\n  allow_implicit_invocation: false\n")
                continue
            data = path.read_text(encoding="utf-8")
            if rel == "skills/tutorial/lessons/04-a-second-session-and-mail.md":
                data = (ADAPTERS / "tutorial-mail.md").read_text(encoding="utf-8")
            if rel == "skills/tutorial/lessons/05-the-board-and-asks.md":
                data = _board_lesson(data)
            # The orchestration and RDR skills link to the pipeline order in registry.yaml.
            if path.suffix == ".md" or path.name in {"registry.yaml", "sequential_thinking.py"}:
                data = _parent_stores_text(rel.removeprefix("skills/"), _adapt(data, roles if path.suffix != ".py" else None))
            if path.name == "brief.py":
                # The Codex setup workflow has no Claude settings dependency.
                start = data.index("def allow_rules()")
                end = data.index("def folder_key(", start)
                data = data[:start] + data[end:]
                start = data.index("    needed = allow_rules()")
                end = data.index('    root = Path(str(status["root"]))', start)
                ready = '    out["ready"] = bool(out["nexus"]["found"] and out["t2"]["reachable"])\n'
                data = data[:start] + ready + data[end:]
            write(package / rel, data, bool(path.stat().st_mode & 0o111))

    if root.resolve() == ROOT.resolve():
        _assert_parent_stores_applied()
    if {e["name"] for e in entries} != DESCRIPTIONS.keys():
        raise ValueError("missing Claude marketplace entry for a Codex package")
    # Hash only the generated entry points and parts, never stale files from a previous render.
    for name in DESCRIPTIONS:
        package = output / "codex" / name
        entry_points = [p for p in written if p.is_relative_to(package / "skills")
                        and (p.name == "SKILL.md" or p.match("full-skill-*.md"))]
        # Keyed on the relative parts, not the Path: WindowsPath ordering ignores case and would reorder the committed manifest.
        files = {p.relative_to(package).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
                 for p in sorted(entry_points, key=lambda p: p.relative_to(package).parts)}
        write(package / "skill-files.json", _json(files))
    title = ("nexus-local", "Nexus Local") if local else (market["name"], "Nexus Plugins")
    write(output / CATALOG, _json({"name": title[0], "interface": {"displayName": title[1]},
                                  "plugins": entries}))
    stale = [str(p) for p in (output / "codex").rglob("*")
             if p.is_file() and p not in written and "__pycache__" not in p.parts]
    if stale:
        raise ValueError(f"review and remove obsolete generated files: {stale}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT)
    parser.add_argument("--local", action="store_true",
                        help="write a preview marketplace of local sources (name nexus-local) with no git ref")
    parser.add_argument("--skip-ref-check", action="store_true",
                        help="do not check that the named ref already contains the Codex packages")
    args = parser.parse_args()
    build(args.output.resolve(), local=args.local, verify_ref=not args.skip_ref_check)
