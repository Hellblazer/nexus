Part 1 of 1 of catalog
This part ends with the line `End of skill catalog`. If this output begins with `Warning: truncated output`, or does not end with that line, it was cut: stop, and read the file again in line ranges.

---
name: catalog
description: "Use when working with catalog entries, resolving tumblers, creating links, understanding what's linked to a file, or seeding link context for the auto-linker. Covers resolve, link, context, and seed operations."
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

# Catalog Manipulation

Agent-friendly operations for the document catalog and link graph. Use these instead of raw MCP calls when you need to find, link, or understand documents.

## Resolve: Find a Document

Given a file path, title, or RDR name, find its catalog tumbler.

```
# By file path (relative)
mcp__nexus_catalog__search(query="src/app/scoring.py")
# → Extract tumbler from first result

# By title or RDR name
mcp__nexus_catalog__search(query="<RDR title or number>")
# → Extract tumbler from first result

# By content type
mcp__nexus_catalog__search(query="catalog", content_type="code")
```

The result includes `tumbler`, `title`, `content_type`, `file_path`. Use the `tumbler` for all subsequent operations.

**Quick resolve pattern** (copy-paste):
```
result = mcp__nexus_catalog__search(query="<file-or-title>", limit=1)
# Parse tumbler from result
```

## Context: What's Linked to This File?

Before modifying a file, understand its design context:

```bash
# CLI (fast, human-readable)
nx catalog links-for-file src/app/scoring.py
```

```
# MCP (for agents)
mcp__nexus_catalog__search(query="src/app/scoring.py", limit=1)
# → get tumbler
mcp__nexus_catalog__links(tumbler="<tumbler>", direction="both")
# → {"nodes": [...], "edges": [...]}
```

This shows which RDRs discuss the file, what other code it's linked to, and through what link types.

**To retrieve linked RDR *content*** (not just the graph structure), use query with link traversal:
```
mcp__nexus__query(question="<topic>", follow_links="implements", subtree="<owner>")
```
This returns document content from linked RDRs ranked by relevance — typically more useful than raw graph metadata.

## Link: Connect Two Documents

Create a typed link between documents. Accepts tumblers or titles.

```
# By tumbler
mcp__nexus_catalog__link(
    from_tumbler="1.1.115",
    to_tumbler="1.1.440",
    link_type="implements",
    created_by="<your-agent-name>"
)

# By title (resolve first)
# 1. Search for source: mcp__nexus_catalog__search(query="scoring.py") → tumbler "1.1.115"
# 2. Search for target: mcp__nexus_catalog__search(query="<RDR title or number>") → tumbler "1.1.440"
# 3. Link: mcp__nexus_catalog__link(from_tumbler="1.1.115", to_tumbler="1.1.440", ...)
```

**Link types** (use the right one):
| Type | Meaning | When to use |
|------|---------|-------------|
| `implements` | Code implements design | Code file ← RDR that specifies it |
| `cites` | Document references another | Paper citing another paper or RDR |
| `relates` | General relationship | Two related docs without directional meaning |
| `supersedes` | Replaces an older version | New RDR superseding old one |
| `formalizes` | Higher abstraction → raw source | Extracted entities / triples pointing back to an L0 text chunk |

Do NOT use `implements-heuristic`: it is a legacy type that no current code writes. Edges written earlier remain, and graph traversal excludes them by default.

## Seed: Set Up Auto-Linker Context

Before storing findings via `store_put`, seed T1 scratch so the auto-linker creates links automatically:

```
# 1. Resolve the target document
mcp__nexus_catalog__search(query="<RDR title or number>", limit=1)
# → tumbler "1.1.440"

# 2. Seed link-context in T1 scratch
mcp__nexus__scratch(
    action="put",
    content='{"targets": [{"tumbler": "1.1.440", "link_type": "relates"}], "source_agent": "<agent-name>"}',
    tags="link-context"
)

# 3. Now store_put — auto-linker fires automatically
mcp__nexus__store_put(content="...", collection="<subject>", title="...", agent="<your-role>")
# → auto-linker reads link-context and creates: new_doc → 1.1.440 (relates)
```

**Multiple targets**: add more items to the `targets` array:
```json
{"targets": [
    {"tumbler": "1.1.440", "link_type": "implements"},
    {"tumbler": "1.1.383", "link_type": "cites"}
], "source_agent": "my-agent"}
```

**Skip seeding when**: no relevant RDR/document exists for what you're storing. The auto-linker handles empty context gracefully (zero links created, no error).

## Discovery: Find What Needs Linking

```bash
nx catalog orphans --no-links     # entries with zero links
nx catalog coverage               # % linked by content type
nx catalog suggest-links           # unlinked code-RDR pairs
nx catalog session-summary         # recently modified files + linked RDRs
```

## When to Create Links

- **Implementing an RDR**: link code files → RDR with `implements`
- **Storing research findings**: seed link-context before `store_put` with `cites` or `relates`
- **Architectural decisions**: link decision doc → related RDRs with `relates`
- **Consolidating knowledge**: link new → old with `supersedes`

Links are permanent and idempotent — creating the same link twice is a no-op.


End of skill catalog
