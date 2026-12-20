Part 1 of 1 of serena-code-nav
This part ends with the line `End of skill serena-code-nav`. If this output begins with `Warning: truncated output`, or does not end with that line, it was cut: stop, and read the file again in line ranges.

---
name: serena-code-nav
description: "Use when navigating code by symbol — finding definitions, all callers, type hierarchies, renaming safely, or editing a method body without reading the whole file. Use instead of Grep for any symbol-level task."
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

# Serena Code Navigation

Serena provides LSP-backed code intelligence: it understands symbols, not text.
Use it for symbol-level tasks. Use Grep for text-pattern tasks.

## MANDATORY Setup

**Codex starts Serena with its LSP backend.** Its tools are listed under the `serena` server with the names below (`mcp__serena__find_symbol` and the like); there is no loading step. Call `mcp__serena__initial_instructions` for the parameter docs when the server offers it.

Project is auto-activated via `--project-from-cwd`. No `activate_project` call needed.

## Decision Guide

Tool names below show `LSP name` / `JetBrains name`. Use whichever resolved in Setup.

| Task | Use | Not |
|------|-----|-----|
| Find where a symbol is defined | `find_symbol` / `jet_brains_find_symbol` | Grep (finds comments/strings too) |
| Find all callers of a function | `find_referencing_symbols` / `jet_brains_find_referencing_symbols` | Grep (misses aliased calls) |
| Inventory all methods in a file | `get_symbols_overview` / `jet_brains_get_symbols_overview` | Read (reads entire file body) |
| Understand class inheritance | `jet_brains_type_hierarchy` (JetBrains only; the LSP backend has none) | Manual import tracing |
| Replace an entire function body | `replace_symbol_body` | Read + Edit (line arithmetic) |
| Insert code before/after a method | `insert_before/after_symbol` | Read + Edit (fragile on large files) |
| Rename a symbol across codebase | `rename_symbol` / `jet_brains_rename` | Grep + Edit (corrupts comments/strings) |
| Pattern search across files | Grep | Serena (its pattern search is not part of the Codex Serena context) |
| Find files by name | Glob | Serena (its file search is not part of the Codex Serena context) |
| Semantic/conceptual search | `mcp__nexus__search` | Serena (no semantic search) |
| Exact text, comments, config | Grep | Serena |

## Workflow Patterns

Examples use short names — substitute whichever variant resolved in Setup.

### A — Find a symbol definition

```
find_symbol("ClassName")                      # locate the class
get_symbols_overview("path/to/file.py")       # see all methods
# then Read only the specific method if needed
```

### B — Impact analysis before refactoring

```
find_symbol("method_name")                    # confirm the right symbol
find_referencing_symbols("method_name")       # all callers — LSP-accurate
# review each call site before changing the signature
```

### C — Surgical method replacement

```
get_symbols_overview("path/to/file.py")       # confirm symbol exists
replace_symbol_body("method_name", new_body)  # replace precisely
```

### D — Codebase structure pass (context-efficient)

```
get_symbols_overview("path/to/file.py")       # symbols without file body
jet_brains_type_hierarchy("ClassName")        # inheritance tree (JetBrains only)
# read only the methods you actually need after this
```

### E — Safe cross-codebase rename

```
find_symbol("old_name")                       # confirm target
find_referencing_symbols("old_name")          # preview scope
rename_symbol("old_name", "new_name")         # LSP-safe: skips comments/strings
```

## Gotchas

- **Project auto-activated.** Via `--project-from-cwd` when `.serena/project.yml` exists.
- **Tools come from the `serena` server.** If a tool named here is missing from your tool list, the server did not start or the tool is hidden: say so and fall back to Grep.
- **Stale index after bulk external edits.** If many files were edited via Edit/Write (not Serena), symbol results may be stale. Re-indexing is automatic on next tool use.
- **Large reference sets.** `find_referencing_symbols` on widely-used names (e.g., `put`, `search`) may return hundreds of results. Scope by file or type when possible.


End of skill serena-code-nav
