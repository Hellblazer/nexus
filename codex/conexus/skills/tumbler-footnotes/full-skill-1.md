Part 1 of 1 of tumbler-footnotes
This part ends with the line `End of skill tumbler-footnotes`. If this output begins with `Warning: truncated output`, or does not end with that line, it was cut: stop, and read the file again in line ranges.

---
name: tumbler-footnotes
description: "Use when a markdown file cites the catalog as `[label](nx://catalog/TUMBLER)` links and needs those converted to footnotes that GitHub/GitLab/VS Code actually render, or checked/reversed — drives nx catalog footnotes."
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

# Tumbler Footnotes

Thin wrapper over `nx catalog footnotes` (GH #896). No mainstream
markdown renderer resolves the `nx://catalog/<tumbler>` URI scheme, so a doc
citing the catalog this way reads as a dead hyperlink everywhere except
`nx doc render`'s own `.rendered.md` sidecar. This command fixes the SOURCE
file itself, in place.

## Convert a file

```bash
nx catalog footnotes docs/rdr/rdr-<number>-example.md
```

Every `[label](nx://catalog/<tumbler>)` becomes `[label][^tumbler-<slug>]`
(the label stays bracketed, so `--to-links` restores it exactly wherever it
sits on the line), and a `## Footnotes` section is appended (or refreshed) at
the bottom with one definition per unique tumbler — title, content type,
indexed date, a working link (or a plain `(repo-relative)` label when it
can't be confirmed to resolve), any merge note, and outbound links. Fenced
code blocks, inline code spans and indented code blocks are never touched.
The file must be valid UTF-8 (it is refused otherwise, exit 2), and the
write is atomic.

Re-running is safe and idempotent: with an unchanged catalog state it's a
byte-for-byte no-op; with drift (a title edit, a merge) only the footnote
BODIES are rewritten — markers already assigned in the body never move. If
any tumbler does not resolve, NOTHING is written for that file; each one is
reported on stderr as `file:line: unresolved tumbler <tumbler>` and the
command exits 1.

## Check before committing

```bash
nx catalog footnotes docs/rdr/*.md --check
```

Exits non-zero if any file is not already in current, converted form (a
dangling reference also counts) — writes nothing. Use this as a pre-commit /
CI gate for docs that cite the catalog, mirroring `nx doc validate`'s role for
the render-time half of GH #896.

## Preview without writing

```bash
nx catalog footnotes docs/rdr/rdr-<number>.md --dry-run
```

Prints a unified diff of what would change; writes nothing.

## Refresh existing footnotes only

```bash
nx catalog footnotes docs/rdr/rdr-<number>.md --refresh
```

Rewrites the bodies of footnotes already in the file against current catalog
state and adds no new markers; a link not yet converted is left alone.

## Shorter footnote bodies

```bash
nx catalog footnotes docs/rdr/rdr-<number>.md --style short
```

`--style short` writes title and tumbler only; `long` (the default) adds
content type, indexed date, link and outbound links.

## Reverse conversion

```bash
nx catalog footnotes docs/rdr/rdr-<number>.md --to-links
```

Expands every footnote marker back into its `nx://catalog/<tumbler>` link and
drops the `## Footnotes` section — no catalog access needed, the tumbler is
read straight out of the footnote body. Use this when a doc's footnote form
needs to go back to the authoring-time link form (e.g. before a structural
edit that would otherwise fight the footnote layout).

## When to use this

- Before committing an RDR, design note, or ops brief that embeds
  `nx://catalog/<tumbler>` links — convert first, so readers on GitHub see a
  working footnote instead of a dead link.
- As a `--check` gate in CI / pre-commit for any docs tree that cites the
  catalog.
- After a catalog merge or title edit that could have staled existing
  footnote bodies in already-converted docs — re-running refreshes them.

`--check`/`--dry-run`, `--check`/`--to-links` and `--refresh`/`--to-links`
are mutually exclusive (exit 2). Full flag reference: `nx catalog footnotes --help`.

## Agent-Specific PRODUCE

No agent dispatch — this is a direct CLI invocation, not a relay. If the
conversion or check surfaces something worth remembering across the session
(e.g. a systematically dangling owner whose docs keep citing deleted
tumblers), note it in T1 scratch:

```
mcp__nexus__scratch(action="put", content="tumbler-footnotes: <finding>", tags="tumbler-footnotes")
```


End of skill tumbler-footnotes
