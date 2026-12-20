Part 1 of 1 of implement
This part ends with the line `End of skill implement`. If this output begins with `Warning: truncated output`, or does not end with that line, it was cut: stop, and read the file again in line ranges.

---
name: implement
description: "Implement feature using developer agent"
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

# Implementation Request

Run `nx command-context implement` to gather context.

### Project Context

Gather project context using MCP tools:
- Use **memory_get** tool: project="{project}", title="" to list T2 memory entries
- Use **scratch** tool: action="list" to list T1 scratch entries

## Task to Implement

The user's request text: the words that follow the skill name in the user's message (ask for them when there are none).

## Action

**PREREQUISITE**: Plan must be validated by mcp__nexus__nx_plan_audit before implementation.

Dispatch the **developer** agent: call `spawn_agent` with `fork_turns` set to `"none"` (the default forks your whole conversation and ends independence), a unique `task_name` (lowercase letters, digits and underscores only; a finished child keeps its name, so each dispatch needs its own) that begins `developer_` and ends with the round number, `developer_r1` for the first dispatch and `developer_r2` for a confirmation pass (never reuse a name), `reasoning_effort` set to `high` when the tool lists that property (the role's effort; the profile leaves it to this call; a `spawn_agent` that does not list it keeps the child on your effort, so omit it there), and a `message` as follows. When `spawn_agent` lists the `nexus-developer` agent type (the profile is installed with `nx codex install-agents`; the tool says to omit `agent_type` unless asked, and this is the ask), pass `agent_type` set to `nexus-developer`: the profile is already the child's whole role, so the message carries the brief alone and does not name a role skill. When `spawn_agent` does not list it, omit `agent_type` and have the message tell the child to open and follow the `conexus:developer` role skill (Codex reads no `$skill` mention in a spawn message, so name the skill, give the path of that skill's SKILL.md from your own skill list, and have the child read its SKILL.md and every `full-skill-N.md` it lists), then carry the brief. Either way the message states the role's tool restrictions as text (the child has all your tools; do not call the Serena tools (`mcp__serena__*`)), then call `wait_agent`: it sleeps until a message arrives or its timeout passes and returns no content, because the child's final answer comes to you as a message (if it woke without one, call it again). The `message` carries the following relay. Answer the five Brief Checklist questions in the `orchestration` skill (consumers, final point, modes, bounds, state) or mark them `UNKNOWN: resolve first`. Fill in dynamic fields from the context above:

```markdown
## Relay: developer

**Task**: Implement the user's request text using TDD methodology
**Bead**: [fill from active in_progress bead above]

### Input Artifacts
- Files: [fill from existing files to modify or target package]

### Plan Context
[fill from approved mcp__nexus__nx_plan_audit output]

### Requirements
The user's request text: the words that follow the skill name in the user's message (ask for them when there are none).

### Deliverable
Working implementation with passing tests, following TDD red-green-refactor cycle.

### Quality Criteria
- [ ] Tests written before implementation (TDD)
- [ ] All tests pass (run the project's test command from AGENTS.md)
- [ ] Code follows project conventions (check AGENTS.md)
- [ ] No regressions introduced in existing tests

**IMPORTANT**: The developer agent implements and hands back; it cannot run reviewers or commit. After it returns, you (the orchestrator) MUST drive the full tail: dispatch **code-review-expert** AND **substantive-critic** (both, they catch different issue classes), gate on both returning clean, then commit. A clean code review does not excuse skipping the critic. See the `orchestration` skill's "Review Gate" section.
```

For full relay structure and optional fields, see [RELAY_TEMPLATE.md](${PLUGIN_ROOT}/resources/agent-shared/RELAY_TEMPLATE.md).


End of skill implement
