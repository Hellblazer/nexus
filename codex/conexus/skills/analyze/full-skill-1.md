Part 1 of 1 of analyze
This part ends with the line `End of skill analyze`. If this output begins with `Warning: truncated output`, or does not end with that line, it was cut: stop, and read the file again in line ranges.

---
name: analyze
description: "Use when synthesising across prose and code corpora or ranking candidates by a criterion — tries the analyze plan library first (search → reference-chain traversal → rank → generate), inline-plans on a miss."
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

# analyze

**Call `nx_answer` for cross-corpus synthesis or ranking that must be
reduced from many documents** — the search → extract → rank → generate
composition the analyze plans provide. A single-corpus lookup is a
`search` call — see "When direct `search` is fine" below. This is the
one verb where bundling gives the biggest wins:
a 3-op chain collapses from ~45s of per-step spawns to ~15s in a single
headless LLM call.

## The call

```
mcp__nexus__nx_answer(
    question=<caller's phrasing>,
    dimensions={"verb": "analyze"},
    context=<area, criterion, limit — as JSON string if needed>,
)
```

One tool call. `nx_answer` handles match → run → record, including the
operator-bundle optimization. Plan-miss falls through to an inline
headless LLM planner.

## Required bindings

- `area` — the subject area being analysed.
- `criterion` — the axis used to rank candidates (e.g. "recency",
  "citation count", "coverage breadth").

## Optional bindings

- `limit` — per-corpus result cap (`default_bindings` → 12).

## Typical intent shapes

- "compare how X is handled across ml-systems and networking"
- "survey approaches to Y"
- "rank options for Z by cost"

## When direct `search` is fine

If the question is a single-corpus lookup — e.g. "find the chunks that
mention algorithm X" — use `mcp__nexus__search`. Analyze
earns its latency cost when the question requires multi-corpus
alignment, ranking by a semantic criterion, or structured extraction
before synthesis.

## Anti-patterns (do not do any of these)

- **Calling `search` directly for a cross-corpus synthesis question.**
  You get top-K chunks with no composition, no cross-corpus alignment,
  no ranking. If the question requires ranking or comparing across
  multiple collections, you need `nx_answer`'s full DAG.
- **Calling `plan_match` directly instead of `nx_answer`.** You lose
  the record step, the inline-planner fallback, and use_count telemetry.
- **Using `analyze` when `research` would suffice.** `research` is
  single-concept; `analyze` implies cross-corpus / cross-approach
  synthesis. If the caller only wants to understand one thing, use
  `$conexus:research-synthesis`.
- **Using bare `criterion`.** "important" is not a criterion; pick
  an axis the ranker can actually sort by.

See `$conexus:plan-first` and the plan authoring guide (https://github.com/Hellblazer/nexus/blob/main/docs/plan-authoring-guide.md).


End of skill analyze
