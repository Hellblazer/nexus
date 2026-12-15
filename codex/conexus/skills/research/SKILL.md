---
name: research
description: "Research topic using deep-research-synthesizer agent"
---

## Running this workflow in Codex

Use the current project's instructions and the user's authorization. The mailbox
and peer-messaging skills use a Codex-specific workflow. In other skills,
treat Claude instructions as reference material. Resolve `${PLUGIN_ROOT}` from the
location of this SKILL.md, two directories up. Substitute the absolute path
before running commands. The shell may have no such environment variable.

Use the available Codex tools for files, shell commands and questions. Ask the
user with the `request_user_input_async` tool. Resolve MCP names against the
connected servers. Treat references to commands and agent roles as sibling skills, and
name a skill as `$plugin:skill` (for example `$conexus:rdr-gate`). Only delegate
when authorized, and dispatch like this: call `spawn_agent` with `fork_turns`
set to `"none"` (the default forks your whole conversation, so the child would
not be independent), a unique `task_name` (lowercase letters, digits and
underscores only, for example `code_review_expert_round2`; a finished child
keeps its name), and a `message` that tells the child to open and follow the
role skill (Codex reads no `$skill` mention in a spawn message, so name the
skill and have the child read its SKILL.md from its skill list), carries the
full brief and states the role's tool restrictions as text (the child has all
your tools). Then call `wait_agent`: it sleeps until a message arrives or its
timeout passes and returns no content; the child's final answer comes to you
as a message.

`request_user_input_async` returns `{"accepted":true}` at once, before the user
has answered. After you ask a question with it, end your turn and wait: the answer
arrives as the user's next message. Do not go on as if you had an answer.

At most four children run at once. Preserve independent review requirements
and report missing capabilities. Claude permissions, Claude model names,
hook events, channels and automatic session cleanup do not apply here.

Verify the Nexus service and scope before writes. T1 can reset on reconnect.
A scratch session ID alone cannot receive mail. Check for a bound identity
with `mcp__nexus__tuple_subscriptions` before expecting a reply. Read the
mailbox skill for two-way communication. Use only authorized destinations for messages,
persistent notes and model calls.

# Research Request

Run `nx command-context research` to gather context.

### Project Context

Gather project context using MCP tools:
- Use **memory_get** tool: project="{project}", title="" to list T2 memory entries
- Use **scratch** tool: action="list" to list T1 scratch entries

## Research Topic

The user's request text: the words that follow the skill name in the user's message (ask for them when there are none).

## Action

Invoke the **research-synthesis** skill with the following relay. Fill in dynamic fields from the context above:

```markdown
## Relay: deep-research-synthesizer

**Task**: Research the user's request text across all available sources
**Bead**: [fill from active bead above or 'none']

### Input Artifacts
- Files: [fill from relevant code if applicable, or 'none']

### Research Question
The user's request text: the words that follow the skill name in the user's message (ask for them when there are none).

### Deliverable
Comprehensive research synthesis that integrates findings from nx store, web, and codebase. Includes executive summary, detailed findings with source citations, contradiction resolution, and prioritized actionable recommendations.

### Quality Criteria
- [ ] All available sources consulted (nx store, web, codebase)
- [ ] Findings synthesized into coherent narrative (not just listed)
- [ ] Contradictions between sources identified and resolved
- [ ] Actionable recommendations provided with confidence levels
- [ ] All claims cite their source

**IMPORTANT**: After research completes, call `mcp__nexus__store_put` to persist findings to nx store (a direct call, no agent spawn).
```

For full relay structure and optional fields, see [RELAY_TEMPLATE.md](${PLUGIN_ROOT}/resources/agent-shared/RELAY_TEMPLATE.md).
