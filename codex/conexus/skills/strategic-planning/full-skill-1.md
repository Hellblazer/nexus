Part 1 of 1 of strategic-planning
This part ends with the line `End of skill strategic-planning`. If this output begins with `Warning: truncated output`, or does not end with that line, it was cut: stop, and read the file again in line ranges.

---
name: strategic-planning
description: "Use when facing multi-step development work that needs decomposition into tasks, before writing any implementation code"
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

# Strategic Planning Skill

Delegates to the **strategic-planner** agent.

## Effort Selection

Default: **high** reasoning effort (a Codex child inherits your model and effort unless `spawn_agent` is given `reasoning_effort`, so pass `reasoning_effort: "high"` for this role). Pass `reasoning_effort: "medium"` explicitly for the cheap end of the table below:

| Task Shape | Effort | When |
|-----------|-------|------|
| ≤10 beads, single-phase, clear scope | medium (pass it) | Most planning work |
| >15 beads, multi-RDR, or ambiguous requirements | high (default) | Complex decomposition |

## When This Skill Activates

- Before implementing a feature, component, or module
- After brainstorming-gate approves a design — decompose into executable tasks
- When creating beads for a multi-phase effort
- When breaking vague requirements into concrete, sequenced steps
- Before architectural changes affecting multiple files or modules

## Pre-Dispatch: Seed Link Context

Before dispatching the strategic-planner agent, seed T1 scratch with link targets so the auto-linker can create catalog links when the agent stores planning artifacts. See `$conexus:catalog` skill for full reference.

1. If the task references an RDR (pattern `RDR-\d+`), resolve it: `mcp__nexus_catalog__search(query="RDR-NNN")`
2. Check T1 scratch for `rdr-planning-context` (set by rdr-accept for RDR-driven plans)
3. Seed: `mcp__nexus__scratch(action="put", content='{"targets": [{"tumbler": "<tumbler>", "link_type": "relates"}], "source_agent": "strategic-planner"}', tags="link-context")`
4. If no RDR/document reference found, skip seeding (auto-linker handles empty context gracefully)

## Agent Invocation

Invoke **strategic-planner**: call `spawn_agent` with `fork_turns` set to `"none"` (the default forks your whole conversation and ends independence), a unique `task_name` (lowercase letters, digits and underscores only; a finished child keeps its name, so each dispatch needs its own) that begins `strategic_planner_` and ends with the round number, `strategic_planner_r1` for the first dispatch and `strategic_planner_r2` for a confirmation pass (never reuse a name), `reasoning_effort` set to `high` when the tool lists that property (the role's effort; the profile leaves it to this call; a `spawn_agent` that does not list it keeps the child on your effort, so omit it there), and a `message` as follows. When `spawn_agent` lists the `nexus-strategic-planner` agent type (the profile is installed with `nx codex install-agents`; the tool says to omit `agent_type` unless asked, and this is the ask), pass `agent_type` set to `nexus-strategic-planner`: the profile is already the child's whole role, so the message carries the brief alone and does not name a role skill. When `spawn_agent` does not list it, omit `agent_type` and have the message tell the child to open and follow the `conexus:strategic-planner` role skill (Codex reads no `$skill` mention in a spawn message, so name the skill, give the path of that skill's SKILL.md from your own skill list, and have the child read its SKILL.md and every `full-skill-N.md` it lists), then carry the brief. Either way the message states the role's tool restrictions as text (the child has all your tools; do not call the Serena tools (`mcp__serena__*`); do not call the Context7 tools (`mcp__context7__*`)), then call `wait_agent`: it sleeps until a message arrives or its timeout passes and returns no content, because the child's final answer comes to you as a message (if it woke without one, call it again):

```markdown
## Relay: strategic-planner

**Task**: [what needs to be done]
**Bead**: [ID] or 'none'

### Input Artifacts
- Files: [relevant files]

### Deliverable
Implementation plan with tasks and dependencies

### Quality Criteria
- [ ] Execution plan created
- [ ] Dependency graph established
- [ ] Success criteria defined per task
```

For full relay structure and optional fields, see [${PLUGIN_ROOT}/resources/agent-shared/RELAY_TEMPLATE.md](../../resources/agent-shared/RELAY_TEMPLATE.md).

## Planning Methodology

The agent's method:
1. Analyze codebase to understand context and constraints
2. Form hypothesis about optimal architecture approach
3. Validate approach against existing patterns
4. Break down work into logical tasks
5. Identify dependencies between tasks
6. Where the project has a `.beads/` directory, create beads for trackable work items; elsewhere skip the `bd` steps; put the task breakdown in your hand-back and, where the conexus nexus tools are available, in the T2 plan record `plan-{name}.md`.
7. Define success criteria and test strategy

**REQUIRED STEP:** Call `mcp__nexus__nx_plan_audit` after creating any plan (no agent spawn needed).

## Success Criteria

- [ ] Epic/feature breakdown documented
- [ ] Phased execution plan created
- [ ] Dependency graph established
- [ ] Where the project has a `.beads/` directory, beads created for all tasks
- [ ] Success criteria defined per task
- [ ] Risks identified and mitigated
- [ ] Plan validated via `mcp__nexus__nx_plan_audit`

## Agent-Specific PRODUCE

Outputs generated by the strategic-planner agent:

- **T3 knowledge**: Validated architectural decisions via store_put tool: content="# Decision: {topic}\n{rationale}", collection="<subject>", title="decision-planner-{topic}", tags="decision,planning"
- **T2 memory**: Continuation state via memory_put tool: content="content", project="{project}", title="continuation-state.md", ttl=14 — a genuine expiring row (a resume snapshot, not a decision of record); `ttl` is an integer number of days here, not a string
- **T1 scratch**: Analysis notes via scratch tool: action="put", content="Planning note: {consideration}", tags="planning,analysis" (flagged for T2 at plan completion)
- **Beads**: Where `.beads/` exists, epic and task beads with context links, success criteria, and file paths

**Session Scratch (T1)**: Agent uses scratch tool for ephemeral working notes during the session. Flagged items auto-promote to T2 at session end.


End of skill strategic-planning
