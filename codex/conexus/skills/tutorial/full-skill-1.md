Part 1 of 2 of tutorial
This part ends with the line `Next: full-skill-2.md`. If this output begins with `Warning: truncated output`, or does not end with that line, it was cut: stop, and read the file again in line ranges.

---
name: tutorial
description: "Use when the user asks to learn nexus or the RDR loop, to be taught or walked through nexus, or to resume, reset or clean up the nexus tutorial"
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

# Nexus Tutorial

Teaches nexus by doing, one lesson at a time, in a sandbox the learner can remove. Each lesson is one file under `${PLUGIN_ROOT}/skills/tutorial/lessons/` with five parts: Do, Check, Why, Undo, Deeper.

## When This Skill Activates

- The user runs `$conexus:tutorial`, with `rdr`, `reset` or `cleanup`, or with none of them.
- The user asks to learn nexus, to be taught it or walked through it, or to resume, reset or clean up the tutorial.
- The user asks to learn the RDR loop (research, gate, fix, accept, close), which is the `rdr` track.

## Arguments

- none: start, or resume from the progress record.
- `reset`: run `cleanup`, then delete the progress note by its exact title, but only when no `created:` line is left except guard-skipped ones and `mail` lines. List those by name; `reset` deletes the note with the `mail` lines in it. If any other line remains, keep the note and say what remains.
- `cleanup`: walk the progress note's `created:` lines and remove each thing by its kind, under the cleanup guards. Leave the `lesson_done:` lines. It never runs a lesson's Undo section.
- `rdr`: the RDR track, for learners who design changes: research, gate, fix, accept and close, on a toy decision in a sandbox. Read `${PLUGIN_ROOT}/skills/tutorial/rdr/TRACK.md` before the loop's pick: it holds the lesson ids and file names, the pick rule, the sandbox bounds and the paid steps. The loop, the ledger, the guards and the off-machine rule below apply, with the changes each marks as under `rdr`. `reset` or `cleanup` after `rdr` act on the track's note, in project `rdr-tutorial`. Under `rdr`, any clause in this skill that names a nexus lesson number does not apply, though the rest of the rule that holds the clause stands; every sentence marked as under `rdr` stands; where this skill and `rdr/TRACK.md` differ, `rdr/TRACK.md` governs, and it states the track's own.

`cleanup` and `reset` run loop steps (a) to (d) only. Step (e) is satisfied only by an existing `yes:` line, never asked anew to create a note. In managed cloud, a note without that `yes:` stops them: say so. In local keyed without a `yes:`, they act on every kind that does not reach Voyage and report the Voyage-family `collection` and `store` lines as skipped. A hard `nx doctor` failure at (b) is a warning for them, not a stop, so local kinds can still be removed. They create no note and write no `session:` line.

## The Loop

On every start and every resume, in this order:

(a) The tutorial needs shell access. Stop if it is unavailable.
(b) Run `nx doctor`. On exit 1 or 2, start the service only when doctor prints `T3 mode: local` (a mode that cannot be read counts as managed cloud, as in (c), so no start), there is at least one ✗ row, and every ✗ row is a service-down row: Vector service not reachable, Storage service health unreachable, or Schema migrations or RLS failing only because of that (⚠ rows do not count). Then say in one clause that the tutorial is starting the learner's local service and that it keeps running, run `nx daemon service start` once (`cleanup` and `reset` start it too, since cleanup needs the service), and run `nx doctor` again; the second result is final. If the start fails, show its error output, offer `$conexus:setup` when the box was never set up, and stop. On exit 1 or 2 in any other case, or if ✗ rows remain after the second run, show those rows and stop. For `cleanup` and `reset`, warn and go on instead of stopping. If `nx` is missing, offer `$conexus:setup` and stop. If tool calls fail, name `/mcp`, nexus, Reconnect.
(c) Read the storage mode (local default, local keyed, managed cloud) from doctor's output, or ask. Print no key. This is the current mode, and every later step uses it. A mode that cannot be read counts as managed cloud. The note's `mode:` line is only a record of the last mode.
(d) Read this thread's `mailbox/i…` with `mcp__nexus__tuple_subscriptions`. For progress naming only, run `nx identity show`. Stop on a mismatched identity or service error. An unbound shell alone is normal. Then look the progress note up by its exact title. These are the only reads before the yes. The title is `progress-<identity id>` when the CLI reports kind `seat` for that same bound identity, else `progress` (kind ephemeral or delegated, an error such as "this process holds no identity", or no output), in T2 project `tutorial` (project `rdr-tutorial` under `rdr`). On a first start the lookup finds nothing. In managed cloud with no seat, tell the learner the note may be shared across the tenant: another learner's `yes:` satisfies step (e), and the shared `session:` lines let one learner's `cleanup` delete titles the other wrote.
(e) Ask the off-machine yes (rules below) when the mode is not local default and the note has no `yes:` line for a mode at least as wide as the current one. Width: local default sends nothing, local keyed sends only Voyage-family T3 work, managed cloud sends everything. An unknown `yes:` value counts as no yes. In managed cloud a decline writes nothing and stops. In local keyed a decline records no `yes:` line, skips the Voyage-family T3 steps this run, and the yes is asked again at the next start; `mode:` and `session:` are still written at step (f).
(f) Only now write: create or update the note, by the write rule under Progress Note, with `mode:` set to the mode read at (c), which replaces a missing or unknown `mode:` line, `yes: <mode>` when a yes was just given, and `session: <id>` for this session. Moving from a local mode to managed cloud starts a fresh tutorial in the other store: the lookup at (d) finds nothing there, nothing migrates, and the local note stays where it was.
Under `rdr`, the ids, the lesson files and the pick rule come from `rdr/TRACK.md`, which governs wherever this paragraph differs from it, as it does for a no to a paid yes (the free path runs and the lesson passes); the numbers and file names in this paragraph are the nexus tutorial's. Then pick the next lesson from `lesson_done:` lines only; `next:` is a record for the learner and the pick ignores it. Within a run, after a skip the next lesson is the lowest-numbered one above the skipped lesson with no `lesson_done:` line; on resume it is the lowest-numbered one with no `lesson_done:` line. A declined or skipped lesson (the learner said no to a cost yes in lesson 3 or 7, or chose skip after a failed Check) writes nothing, gets no `lesson_done:` line and is offered again on resume. That is different from an expected skip, which the lesson's Check names as a part that does not apply (no identity in lessons 4 and 5, no shell identity in lesson 5, an existing board entry or a duplicate identity in lesson 5, the declined paid T3 steps in lesson 2): the Check passes and `lesson_done:` is written. When none is left, say so and offer `cleanup`. Read that one lesson file with the Read tool, in `${PLUGIN_ROOT}/skills/tutorial/lessons/`, by one of these exact names, never a guessed one: `01-setup-and-tiers.md`, `02-memory-in-practice.md`, `03-agents-and-a-shared-brief.md`, `04-a-second-session-and-mail.md`, `05-the-board-and-asks.md`, `06-guardrails.md`, `07-review-discipline.md`, `08-team-lessons.md`; if the Read fails, name the file and stop. Then run the lesson in this order:

1. In the lesson's opening reply, show the Do action and teach the Why from the lesson's `## Why` section, in your own words, before asking the learner to say go. The Why is never skipped. Run the Do only after the learner says go.
2. Right after the Do runs, before any result is reported, write a `created:` line for each thing it made.
3. Run the Check.
4. Make the Check result visible: the learner must be able to see whether it passed, either in a command's output or in your reply, with the output that decided it and any expected skip it names. Do this before the `lesson_done:` write.
5. On fail, explain and offer to retry or skip. On pass, the opening reply already taught the Why: once the Check result is visible, recall the Why in one line and write `lesson_done: <n>` and `next: <n of the following lesson>`. A `lesson_done:` written before step 4 is wrong.
6. Offer the Undo, under the cleanup guards. Give the Deeper link. Ask whether to continue.

### Session id

Use the current thread's `CODEX_THREAD_ID` as the lower-case UUID for the tutorial's `session:` line, title prefixes and cleanup guard. If absent or malformed, stop before writing. Never address mail to it.



Next: full-skill-2.md
