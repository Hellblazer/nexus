Part 1 of 1 of writing-nx-skills
This part ends with the line `End of skill writing-nx-skills`. If this output begins with `Warning: truncated output`, or does not end with that line, it was cut: stop, and read the file again in line ranges.

---
name: writing-nx-skills
description: "Use when creating new conexus plugin skills, editing existing skills, verifying skill quality before committing, or promoting a memory file into a skill, script or hook"
---

## Running this workflow in Codex

Use the current project's instructions and the user's authorization. The mailbox
and peer-messaging skills use a Codex-specific workflow. In other skills,
treat Claude instructions as reference material. Resolve `${PLUGIN_ROOT}` from the
location of this SKILL.md, two directories up. Substitute the absolute path
before running commands. The shell may have no such environment variable.

Use the available Codex tools for files, shell commands and questions. Ask the
user with the `request_user_input_async` tool. If `request_user_input_async` is not in your tool list, ask in plain text and end your turn. Resolve MCP names against the
connected servers. Treat references to commands and agent roles as sibling skills, and
name a skill as `$plugin:skill` (for example `$conexus:rdr-gate`). Only delegate
when authorized, and dispatch like this: call `spawn_agent` with `fork_turns`
set to `"none"` (the default forks your whole conversation, so the child would
not be independent), a unique `task_name` (lowercase letters, digits and
underscores only; a finished child keeps its name, so end it with the round
number: `<role>_r1` for the first dispatch, `<role>_r2` for a confirmation
pass, and never reuse a name), and a `message` that tells the child to open and
follow the role skill (Codex reads no `$skill` mention in a spawn message, so
name the skill, give the path of that skill's SKILL.md from your own skill
list, and have the child read its SKILL.md and every `full-skill-N.md` it lists), carries the
full brief and states the role's tool restrictions as text (the child has all
your tools). When `spawn_agent` lists a `nexus-<role>` agent type (installed by
`nx codex install-agents`), pass it as `agent_type` and the role's effort as
`reasoning_effort` when `spawn_agent` lists that property (a profile sets neither): the profile is the role's
instructions, so the message carries only the brief. Codex tells you to omit
`agent_type` unless asked, and this line is the ask. Without the profile, use the
role skill as above. Then call `wait_agent`: it sleeps until a message arrives or its
timeout passes and returns no content; the child's final answer comes to you
as a message.

`request_user_input_async` returns `{"accepted":true}` at once, before the user
has answered. After you ask a question with it, end your turn and wait: the answer
arrives as the user's next message. Do not go on as if you had an answer.

Codex allows four active agents in all, and the one you are counts as one, so at most three children run at once. Preserve independent review requirements
and report missing capabilities. Claude permissions, Claude model names, Claude
hook events and channels do not apply here. This package registers six Codex hooks of its own: at the start of a thread
(the Codex notes and your threads-board entry), at each prompt (the mail notice),
before a shell command (a check of a dispatched agent's destructive Git commands),
before a compaction (a checkpoint that the next thread start restores), at stop (a
review check, off unless `NX_CODEX_REQUIRE_REVIEWS=1`) and at session end (a flush
of flagged scratch, best effort). Codex runs a hook only after the user trusts it
and skips an untrusted one without a message. When `nx doctor` reports pending review,
point the user to **Review hooks** if offered, or to `/hooks` inside the interactive Codex CLI.
In desktop chat `/hooks` sends a message. Even a version-only upgrade can require review of all six hooks.
This package registers no hook at the start of a dispatched agent (whether the thread-start hook runs in a spawned child was not tested), so such an agent gets what its brief says.

Verify the Nexus service and scope before writes. T1 can reset on reconnect.
A child you start with `spawn_agent` shares your T1 scratch: it can read the notes you put there, and you can read
its. It has its own identity and mailbox. Scratch is for the session. Persist anything you need after it ends with
`scratch_manage` `promote`; a `flag` is written to T2 only when the server stops or lets the store go.
A scratch session ID alone cannot receive mail. Check for a bound identity
with `mcp__nexus__tuple_subscriptions` before expecting a reply. Read the
mailbox skill for two-way communication. Use only authorized destinations for messages,
persistent notes and model calls.

A push to develop from a Codex shell may end with three `PUSH_CLAIM` lines, a `ci_push_claim` call with a one-time code. Without the call, a CI failure your push causes goes to the board's leader. If you are the thread the user talks to and the tool is in your list, call it once, then stay in this turn on the `nx ci wait` command the lines name until CI ends. If the tool is not in your list, skip it. A delegated agent does not call it: it hands the lines back in its report. If the engine mails you that you own a red, read the board before you act, and use the calls the mail names to ack it or to say it is not yours.

# Writing Conexus Skills

## Overview

Guide for authoring skills in the conexus Codex plugin. Skills are reference guides for proven techniques, patterns, or tools that help future Claude instances find and apply effective approaches.

**Methodology:** TDD-for-documentation — write pressure scenarios (test cases), verify baseline behavior without the skill, then write the skill and verify compliance.

## Skill Conventions

### Frontmatter

Three fields. Max 1024 characters total:

```yaml
---
name: skill-name-with-hyphens
description: Use when [specific triggering conditions]
effort: low|medium|high
---
```

- `name`: Letters, numbers, hyphens only
- `description`: MUST start with "Use when". Describe triggering conditions, NEVER summarize workflow.
- `effort`: Reasoning depth hint — `low` (reference/lookup), `medium` (guided workflow), `high` (deep analysis/critique)

### Skill Types

**Agent-delegating skills** (majority): Invoke a specific agent via `spawn_agent` relay. Expected sections:
- **Agent Invocation** heading (or **Relay Template** heading) — cross-reference to RELAY_TEMPLATE.md
- `## Success Criteria`
- `## Agent-Specific PRODUCE` — T1/T2/T3 outputs
- Mention of `scratch` (T1 scratch tier acknowledgment)
- `## When This Skill Activates`

**Hybrid skills**: Do significant direct work AND dispatch agents. These are still agent-delegating: if a skill dispatches agents at any point, it carries all the sections above.

**Standalone skills** (nexus, serena-code-nav, cli-controller, brainstorming-gate, writing-nx-skills): Provide guidance directly without agent delegation. Sections: `## When This Skill Activates`, and `## Success Criteria` (optional for pure reference).

**Discipline skills** (brainstorming-gate): Enforce process rules. Sections: `<HARD-GATE>` or `<EXTREMELY-IMPORTANT>` blocks, a rationalization prevention table, a red flags list.

### Cross-References

Use explicit markers, not file paths:
- `**REQUIRED SUB-SKILL:** Use /conexus:<skill-name> for [purpose]`
- `**REQUIRED BACKGROUND:** Understand /conexus:<skill-name> before using this skill`

Never use `@` syntax (force-loads files, burns context).

### Relay Cross-Reference

Agent-delegating skills reference the canonical relay template:
```markdown
## Agent Invocation

Use `spawn_agent` with standardized relay format.
See [${PLUGIN_ROOT}/resources/agent-shared/RELAY_TEMPLATE.md](../../resources/agent-shared/RELAY_TEMPLATE.md) for required fields and examples.
```

Do NOT inline the relay template. One source of truth: `${PLUGIN_ROOT}/resources/agent-shared/RELAY_TEMPLATE.md`.

### Storage Tier References

Skills that produce outputs must document which tiers they use:
- **T1 scratch**: scratch tool: action="put", content="...", tags="..." — session-scoped ephemeral notes
- **T2 memory**: memory_put tool: content="...", project="{repo}", title="file.md" — cross-session state
- **T3 knowledge**: store_put tool: content="...", collection="<subject>", title="..." — permanent validated findings

### Registering and routing a skill

If your project keeps a plugin registry or a routing table, add the new skill there so it is discoverable. Keep any session-start text to the situations and the few skills that answer them: it is not a menu, and a skill that only dispatches an agent the model already dispatches directly does not earn a place in it.

## Promoting a Memory File

When a memory file's "How to apply" is a procedure, ordered steps, over about 8 KB, or a bright line, promote it: read `promotion.md` in this skill's directory for the criterion, the target table, citing sources, the loss check and the empty-list rule.

## Known Pitfalls

### bd update --description silently corrupts multi-line content

Only where the project has a `.beads/` directory. Without one, skip this: record notes with `memory_put` or in the hand-back.

**Never** instruct agents to use `bd update <id> --description "..."` for multi-line or markdown content. Shell escaping silently destroys backticks (executed as command substitution), `$variables` (expanded to empty), and nested quotes (break argument boundaries). No error is raised — the command reports success with mangled data.

**Correct pattern**: Write the content to a temp file with the Write tool, then append it through command substitution:

```
bd update <id> --append-notes "$(cat /tmp/bead-<id>.md)"
```

`$(cat ...)` inside double quotes keeps the file's backticks and `$variables` literal. Inline multi-line `--notes` or `--design` has the same problem: use `--design-file` or the pattern above. **Never use `--body-file` or `--description` to add to a bead**: both REPLACE the description.

## Quality Checklist

- [ ] Frontmatter has `name`, `description`, and `effort` — only these three fields
- [ ] Description starts with "Use when" and describes triggering conditions, not the workflow; no YAML comments in frontmatter
- [ ] Agent-delegating: an **Agent Invocation** heading (or Relay Template heading), an `## Agent-Specific PRODUCE` section, and `scratch` mentioned somewhere
- [ ] Has a `## Success Criteria` section
- [ ] All `../../resources/agent-shared/` cross-references resolve to existing files
- [ ] `effort` matches the skill type (low=reference, medium=workflow, high=analysis)
- [ ] Registered and routed wherever your project lists its skills

Before committing, run your project's plugin-structure checks: whatever validates skill frontmatter, required sections and cross-references in the repository that holds the plugin.

## Testing Skills

Run your project's plugin-structure checks for structural validation. For behavioral testing, follow TDD-for-documentation — create pressure scenarios, test baseline without skill, verify compliance with skill.


End of skill writing-nx-skills
