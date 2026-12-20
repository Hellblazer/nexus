Part 1 of 1 of plan-first
This part ends with the line `End of skill plan-first`. If this output begins with `Warning: truncated output`, or does not end with that line, it was cut: stop, and read the file again in line ranges.

---
name: plan-first
description: "Use when starting a retrieval task whose answer must be reduced from many documents — routes through nx_answer, which matches the plan library first and inline-plans on a miss. Raw search/query covers file:line or single-fact lookups, in seconds."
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

# plan-first

**Gate for reduce-from-many-documents retrieval.** A retrieval task
whose answer must be reduced from many documents routes through
`mcp__nexus__nx_answer`. The plan-match-first logic
(library match → execute → inline planner on miss → auto-save) lives
INSIDE `nx_answer` — there are no separately exposed `plan_match` /
`plan_run` MCP tools. Do not attempt to call them.

## Rule

1. Optional pre-check: `mcp__nexus__answer_plan_search(query=<intent>, limit=3)`
   to see whether a reusable plan exists (presentational only — `nx_answer`
   re-matches internally either way).
2. Dispatch `mcp__nexus__nx_answer(question=<intent>,
   dimensions={verb: "<verb>"} when known)`. On a library hit it executes the
   matched plan; on a miss it inline-plans and auto-saves the new plan, so the
   next identical intent is a cache hit.
3. Raw `search`/`query` covers file:line, single-fact, or keyword lookups
   ("find X in collection Y") — reach for `nx_answer` only when the answer
   must be reduced from many documents.

## When to pass bindings

`bindings` supplies typed plan values `nx_answer` will not infer from the
question. Plans requiring one are not offered unless it is supplied.

| Question carries | Pass |
|---|---|
| an artefact kind ("search **RDRs** for X", "in the **code**") | `bindings={"content_type": "rdr"}` |
| a named author ("what did **Gupta** write about Y") | `bindings={"author": "Gupta"}` |
| no such cue | omit — do not guess |

- Catalog `content_type` is open-ended: `code`, `prose`, `rdr`, `paper`,
  `knowledge`, `blog_post` all occur. Values are not validated, so a wrong
  one retrieves nothing.
- Omitting is always safe — type-agnostic plans still match.

## When to pin dimensions

- **From a verb skill** (e.g. `$conexus:design-to-code-trace`): pass
  `dimensions={"verb": "research"}` — narrows the match pool to that verb's
  plans.
- **From the top-level agent**: omit `dimensions` and let the semantic match
  rank across verbs.

## Exit conditions

- `nx_answer` returned → present its answer; the run is recorded and any new
  plan is auto-saved (no manual `answer_plan_save` needed for retrieval pipelines).
- `nx_answer` errored → surface the error verbatim; do not retry with a
  reworded question more than once.


End of skill plan-first
