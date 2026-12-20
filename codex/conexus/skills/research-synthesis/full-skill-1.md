Part 1 of 1 of research-synthesis
This part ends with the line `End of skill research-synthesis`. If this output begins with `Warning: truncated output`, or does not end with that line, it was cut: stop, and read the file again in line ranges.

---
name: research-synthesis
description: "Use when researching unfamiliar topics, comparing technology approaches, or building comprehensive understanding from multiple sources"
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

**Tier-aware discipline** — before starting, check T3 (`search`), T2 (`memory_search`), and T1 (`scratch` search) widest to narrowest so you don't duplicate work already done; check `answer_plan_search` for a saved retrieval plan (never an implementation plan) before a multi-source search. Before returning, write findings back at the tier matching their audience (`scratch` for siblings this session, `memory_put` for this project, `store_put` for permanent cross-project knowledge). Full checklist: [${PLUGIN_ROOT}/resources/tier-discipline.md](../../resources/tier-discipline.md) (shared across every skill that prescribes it).

# Research Synthesis Skill

Delegates to the **deep-research-synthesizer** agent.

## Effort Selection

Default: **low** (`${PLUGIN_ROOT}/skills/deep-research-synthesizer/SKILL.md` pins
`reasoning_effort: low` in its frontmatter, and an agent's own
declaration beats the session default, so omitting `model` on `spawn_agent`
gets low). Pass `reasoning_effort: medium` explicitly for the heavy end of the table
below:

| Task Shape | Effort | When |
|-----------|-------|------|
| Single-topic lookup, ≤3 sources | low (default) | Quick research |
| Multi-source synthesis, >5 sources, or cross-project | medium (pass it) | Comprehensive research |

## When This Skill Activates

- Researching a new topic or technology
- Investigating best practices for an unfamiliar domain
- Comparing different approaches or frameworks
- Questions requiring synthesis from multiple sources
- When T3 search returns insufficient context for a decision

## Pre-Dispatch: Seed Link Context

Before dispatching the deep-research-synthesizer agent, seed T1 scratch with link targets so the auto-linker can create catalog links when the agent stores findings:

1. If the task references an RDR (pattern `RDR-\d+`) or a known document, resolve it: `mcp__nexus_catalog__search(query="RDR-NNN or document title")`
2. Check T1 scratch for `rdr-planning-context`
3. Write link context to scratch:
   ```
   mcp__nexus__scratch(action="put", content='{"targets": [{"tumbler": "<resolved-tumbler>", "link_type": "cites"}], "source_agent": "deep-research-synthesizer"}', tags="link-context")
   ```
4. If no RDR/document reference found, skip seeding (the auto-linker handles empty context gracefully)

## Agent Invocation

Invoke **deep-research-synthesizer**: call `spawn_agent` with `fork_turns` set to `"none"` (the default forks your whole conversation and ends independence), a unique `task_name` (lowercase letters, digits and underscores only; a finished child keeps its name, so each dispatch needs its own) that begins `deep_research_synthesizer_` and ends with the round number, `deep_research_synthesizer_r1` for the first dispatch and `deep_research_synthesizer_r2` for a confirmation pass (never reuse a name), `reasoning_effort` set to `medium` when the tool lists that property (the role's effort; the profile leaves it to this call; a `spawn_agent` that does not list it keeps the child on your effort, so omit it there), and a `message` as follows. When `spawn_agent` lists the `nexus-deep-research-synthesizer` agent type (the profile is installed with `nx codex install-agents`; the tool says to omit `agent_type` unless asked, and this is the ask), pass `agent_type` set to `nexus-deep-research-synthesizer`: the profile is already the child's whole role, so the message carries the brief alone and does not name a role skill. When `spawn_agent` does not list it, omit `agent_type` and have the message tell the child to open and follow the `conexus:deep-research-synthesizer` role skill (Codex reads no `$skill` mention in a spawn message, so name the skill, give the path of that skill's SKILL.md from your own skill list, and have the child read its SKILL.md and every `full-skill-N.md` it lists), then carry the brief. Either way the message states the role's tool restrictions as text (the child has all your tools; do not call the Serena tools (`mcp__serena__*`)), then call `wait_agent`: it sleeps until a message arrives or its timeout passes and returns no content, because the child's final answer comes to you as a message (if it woke without one, call it again):

```markdown
## Relay: deep-research-synthesizer

**Task**: [what needs to be done]
**Bead**: [ID] or 'none'

### Input Artifacts
- Files: [relevant files]

### Deliverable
Research synthesis across multiple sources

### Quality Criteria
- [ ] All relevant sources consulted
- [ ] Key findings synthesized (not just listed)
- [ ] Recommendations provided with supporting evidence
```

For full relay structure and optional fields, see [${PLUGIN_ROOT}/resources/agent-shared/RELAY_TEMPLATE.md](../../resources/agent-shared/RELAY_TEMPLATE.md).

## Research Methodology

The agent's method:
1. Form hypothesis about what information is needed
2. Search nx store for existing knowledge — for scoped evidence, prefer `query(question=..., author=..., content_type=...)` over `search()` + manual scoping
3. Search web resources for current information
4. Analyze relevant code if applicable
5. Synthesize findings from all sources
6. Resolve contradictions between sources
7. Formulate actionable recommendations

## Success Criteria

- [ ] All relevant sources consulted (nx store, web, code)
- [ ] Key findings synthesized (not just listed)
- [ ] Contradictions identified and resolved
- [ ] Recommendations provided with supporting evidence
- [ ] Findings persisted to T3 store via `mcp__nexus__store_put` (direct call, no agent spawn)
- [ ] Round artifacts persisted to T2 or T3

## Agent-Specific PRODUCE

- **Research Synthesis**: Store in T3 via store_put tool: content="# Research: {topic}\n{content}", collection="<subject>", title="research-{topic}-{date}", tags="research,{domain}"
- **Source Citations**: Include in document content (not separate)
- **Knowledge Gaps**: Create research beads for follow-up
- **Cross-Reference Maps**: Document relationships in T3 document content
- **Round Artifacts**: Use T1 scratch to track findings per research round:
  - scratch tool: action="put", content="# Round {N} findings\n{content}", tags="research,round-{N}"
  - scratch_manage tool: action="flag", entry_id="<id>", project="{project}", title="research-round-{N}.md"


End of skill research-synthesis
