---
name: review-code
description: "Review code changes using code-review-expert agent"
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
not be independent), a `task_name`, and a `message` that begins with the role
skill (`$conexus:<role>`), carries the full brief and states the role's tool
restrictions as text (the child has all your tools), then call `wait_agent`.
At most four children run at once. Preserve independent review requirements
and report missing capabilities. Claude permissions, Claude model names,
hook events, channels and automatic session cleanup do not apply here.

Verify the Nexus service and scope before writes. T1 can reset on reconnect.
A scratch session ID alone cannot receive mail. Check for a bound identity
with `mcp__nexus__tuple_subscriptions` before expecting a reply. Read the
mailbox skill for two-way communication. Use only authorized destinations for messages,
persistent notes and model calls.

# Code Review Request

Run `nx command-context review-code` to gather context.

### Project Context

Gather project context using MCP tools:
- Use **memory_get** tool: project="{project}", title="" to list T2 memory entries
- Use **scratch** tool: action="list" to list T1 scratch entries

## Focus Areas

The user's request text: the words that follow the skill name in the user's message (ask for them when there are none).

## Action

Dispatch the **code-review-expert** agent: call `spawn_agent` with `fork_turns` set to `"none"` (the default forks your whole conversation and ends independence), a `task_name` of `code-review-expert` and a `message` that begins `$conexus:code-review-expert` (so the child reads that role skill), carries the full brief and states the role's tool restrictions as text (the child has all your tools; do not call the Serena tools (`mcp__serena__*`)), then `wait_agent` for the result. The `message` carries the following relay. First state the acceptance bar in Context Notes ("Ship when <X>"); the `orchestration` skill's Review Gate section has the rounds, triage and the second reviewer (`substantive-critic`). Fill in dynamic fields from the context above:

```markdown
## Relay: code-review-expert

**Task**: Review the code changes for quality, security, and best practices
**Bead**: [fill from the active bead or tracking id above, or 'none']

### Input Artifacts
- Files: [fill from modified files list above]

### Deliverable
Structured code review with severity-rated findings, grouped by category (correctness, security, maintainability, performance).

### Quality Criteria
- [ ] All changed files reviewed
- [ ] Findings categorized by severity (critical, important, suggestion)
- [ ] Actionable fix recommendations for each finding

### Focus Areas
The user's request text: the words that follow the skill name in the user's message (ask for them when there are none).
```

For full relay structure and optional fields, see [RELAY_TEMPLATE.md](${PLUGIN_ROOT}/resources/agent-shared/RELAY_TEMPLATE.md).
