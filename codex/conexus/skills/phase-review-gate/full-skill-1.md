Part 1 of 1 of phase-review-gate
This part ends with the line `End of skill phase-review-gate`. If this output begins with `Warning: truncated output`, or does not end with that line, it was cut: stop, and read the file again in line ranges.

---
name: phase-review-gate
description: "Use when a phase boundary is being closed — cross-walk RDR §Approach against closing beads to catch silent scope reduction before it is discovered mid-implementation"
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

# Phase Review Gate Skill

A manual checklist for the phase boundary. Before a phase is declared closed, every numbered item in the RDR's phase structure (§Approach, or the `### Phase N` / `#### Step N` headings under §Implementation Plan) has an evidence pointer: a closing bead ID, or an explicit deferral.

**Root cause it prevents**: silent scope reduction found mid-implementation. One phase once shipped T2-only work and §Approach item 2 (T3 daemon) was dropped without a word. A bead acceptance criterion (`mcp_infra.get_t3() -> T3Client`) could not compile three closed phases later. Cost: 2-3 days of replanning. The cross-walk takes about 15 minutes.

## When to Use

- A phase-review bead (title contains "P{N}.review" or "Phase {N} gate") is about to close.
- The implementation plan changed during the phase, or a phase was paused and resumed weeks later.

## Steps

1. Read the RDR's phase structure and list every numbered item for the phase being closed.
2. For each item, find the closing bead (`bd show <id>`) whose acceptance criteria cover it. Write `Item N = <bead-id>`.
3. An item with no closing bead is either unfinished or deferred. Finish it, or write `Item N = none` with a one-line reason (for example "T1 stays put, no work needed").
4. Do not close the phase while an item has no pointer and no stated deferral.
5. When the phase closes, mark its heading in the RDR: `### Phase N (CLOSED, YYYY-MM-DD): <title>`. `nx memory curate --t2` reads that marker to list the phase's gate records that still have no TTL.
6. Run `nx memory gate-rollup --rdr N --phase P --beads <the Item N bead ids>` with `--dry-run` first and tell the user its count; the real run (`--counted N`, TTL 30) waits for their word.

Nothing enforces this. No command checks the list and nothing blocks the close. The reviewer is accountable for every `none`.

## Limits

- It checks coverage, not correctness: a bead pointer passes even when that bead's acceptance criteria are weak. Open the evidence and read it.
- It does not check that code paths between accounted-for items work together. One phase covered every item and still shipped a production regression, caught only by a second code review that named boundary-spanning suspect categories. Where the phase ships integration-seam code (process spawning, supervisor interaction, RPC wiring, env-var resolution), also dispatch `code-review-expert` with the suspect categories from the `orchestration` skill's Review Gate § first-pass reviewer brief.

## Relationship to Other Gates

| Gate | Scope | When |
|------|-------|------|
| `$conexus:rdr-gate` | Whole RDR structure, assumptions, AI critique | Before RDR acceptance |
| `$conexus:rdr-close` | Status flip, post-mortem, T3 archival | At RDR close |
| this checklist | Phase items against closing beads | At each phase boundary |


End of skill phase-review-gate
