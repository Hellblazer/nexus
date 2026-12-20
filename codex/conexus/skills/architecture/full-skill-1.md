Part 1 of 1 of architecture
This part ends with the line `End of skill architecture`. If this output begins with `Warning: truncated output`, or does not end with that line, it was cut: stop, and read the file again in line ranges.

---
name: architecture
description: "Use when complex features need architectural design before implementation, or when system design decisions span multiple modules"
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

# Architecture Skill

Delegates to the **architect-planner** agent.

## Effort Selection

Default: **high** reasoning effort (a Codex child inherits your model and effort unless `spawn_agent` is given `reasoning_effort`, so pass `reasoning_effort: "high"` for this role). Pass `reasoning_effort: "medium"` explicitly for the cheap end of the table below:

| Task Shape | Effort | When |
|-----------|-------|------|
| Single-module design, extension of existing pattern | medium (pass it) | Most architecture work |
| Multi-phase, novel architecture, or system-wide redesign | high (default) | Greenfield, cross-cutting concerns |

## Code Navigation

**REQUIRED SUB-SKILL (main session):** Use **$conexus:serena-code-nav** for symbol-level architecture discovery before dispatching, and put the symbol map in the relay: architect-planner's frontmatter denies the shared Serena. Combine with `nx search --hybrid` for semantic discovery — Serena for precision, nx search for conceptual queries.

`--hybrid` and `--lexical` are different flags doing different jobs, and the names invite conflating them. `--hybrid` RE-RANKS vector results by git frecency for code corpora; it never changes which rows come back. `--lexical` ADDS hits from the engine's exact-text indexes (full-text + trigram) to the vector results; it changes which rows come back and is what finds a rare identifier a semantic search misses (measured 0.167 -> 0.698 precision@10 on rare tokens). Reach for `--lexical` when you know the token; `--hybrid` when you want recently-touched code ranked higher.

- **Map system structure**: `get_symbols_overview` for class/interface inventories without reading files
- **Find architectural patterns**: `find_referencing_symbols` to trace abstraction usage across the codebase
- **Understand module boundaries**: `find_referencing_symbols` to track cross-module calls
- **Interface analysis**: `jet_brains_type_hierarchy` (JetBrains backend only) to see the full implementation tree
- **Serena for precision, nx search for semantic discovery**

### Architecture Discovery Workflow
```
1. nx search --corpus code --hybrid (30-50 results) for semantic discovery
2. get_symbols_overview to map key classes in discovered files
3. jet_brains_type_hierarchy (JetBrains only) to trace abstraction patterns
4. find_referencing_symbols to understand cross-module usage
5. Synthesize findings
6. Design architecture with clear boundaries
```

## When This Skill Activates

- Before implementing complex features requiring architecture design
- When planning multi-step implementations
- Before major refactoring efforts
- When system design decisions are needed
- When establishing module boundaries or interfaces

## Pipeline Position

```
strategic-planner -> nx_plan_audit -> architect-planner -> developer
```

## Pre-Dispatch: Seed Link Context

Before dispatching the architect-planner agent, seed T1 scratch with link targets so the auto-linker can create catalog links when the agent stores findings:

1. If the task references an RDR (pattern `RDR-\d+`) or a known document, resolve it: `mcp__nexus_catalog__search(query="RDR-NNN or document title")`
2. Check T1 scratch for `rdr-planning-context`
3. Write link context to scratch:
   ```
   mcp__nexus__scratch(action="put", content='{"targets": [{"tumbler": "<resolved-tumbler>", "link_type": "relates"}], "source_agent": "architect-planner"}', tags="link-context")
   ```
4. If no RDR/document reference found, skip seeding (the auto-linker handles empty context gracefully)

## Agent Invocation

Invoke **architect-planner**: call `spawn_agent` with `fork_turns` set to `"none"` (the default forks your whole conversation and ends independence), a unique `task_name` (lowercase letters, digits and underscores only; a finished child keeps its name, so each dispatch needs its own) that begins `architect_planner_` and ends with the round number, `architect_planner_r1` for the first dispatch and `architect_planner_r2` for a confirmation pass (never reuse a name), `reasoning_effort` set to `high` when the tool lists that property (the role's effort; the profile leaves it to this call; a `spawn_agent` that does not list it keeps the child on your effort, so omit it there), and a `message` as follows. When `spawn_agent` lists the `nexus-architect-planner` agent type (the profile is installed with `nx codex install-agents`; the tool says to omit `agent_type` unless asked, and this is the ask), pass `agent_type` set to `nexus-architect-planner`: the profile is already the child's whole role, so the message carries the brief alone and does not name a role skill. When `spawn_agent` does not list it, omit `agent_type` and have the message tell the child to open and follow the `conexus:architect-planner` role skill (Codex reads no `$skill` mention in a spawn message, so name the skill, give the path of that skill's SKILL.md from your own skill list, and have the child read its SKILL.md and every `full-skill-N.md` it lists), then carry the brief. Either way the message states the role's tool restrictions as text (the child has all your tools; do not call the Serena tools (`mcp__serena__*`)), then call `wait_agent`: it sleeps until a message arrives or its timeout passes and returns no content, because the child's final answer comes to you as a message (if it woke without one, call it again):

```markdown
## Relay: architect-planner

**Task**: [what needs to be done]
**Bead**: [ID] or 'none'

### Input Artifacts
- Files: [relevant files]

### Deliverable
Architecture design with execution plan

### Quality Criteria
- [ ] Component boundaries clearly defined
- [ ] Interfaces specified
- [ ] Execution plan created (with beads where the project has a `.beads/` directory)
```

For full relay structure and optional fields, see [${PLUGIN_ROOT}/resources/agent-shared/RELAY_TEMPLATE.md](../../resources/agent-shared/RELAY_TEMPLATE.md).

## Architecture Methodology

The architect-planner uses `nx search --corpus code --hybrid` for discovery (30-50 results), then:
1. Understand system architecture and integration patterns
2. Synthesize findings into architectural approach
3. Define component boundaries and interfaces
4. Create execution plan with beads
5. Identify risks and mitigations

## Success Criteria

- [ ] All requirements addressed in design
- [ ] Component boundaries clearly defined
- [ ] Interfaces specified
- [ ] Execution plan created (with beads where the project has a `.beads/` directory)
- [ ] Where the project has a `.beads/` directory, beads created for trackable work
- [ ] Risks identified with mitigations
- [ ] Ready for `mcp__nexus__nx_plan_audit` validation

## Agent-Specific PRODUCE

- **Architecture Designs**: Store in T3 via store_put tool: content="# Architecture: {component}\n{design}", collection="<subject>", title="architecture-{project}-{component}", tags="architecture,design"
- **Execution Plans**: Store in T2 memory via memory_put tool: content="plan", project="{project}", title="plan-{component}.md" — omit `ttl` (permanent); a plan future sessions must find is a record of record, not a row that should expire
- **Design Decisions**: Store in T3 via store_put tool: content="# Decision: {topic}\n{rationale}", collection="<subject>", title="decision-architect-{topic}", tags="decision,architecture"
- **Beads**: Epic → Phase → Task hierarchy with `bd dep add` for dependencies
- **Design Notes**: Use T1 scratch for working notes during architecture analysis:
  - scratch tool: action="put", content="Design consideration: {note}", tags="architecture,design"
  - scratch_manage tool: action="flag", entry_id="<id>", project="{project}", title="architecture-notes.md"


End of skill architecture
