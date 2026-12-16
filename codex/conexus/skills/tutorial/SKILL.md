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
list, and have the child read it), carries the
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
hook events and channels do not apply here. This package registers five Codex hooks of its own: at the start of a thread
(the Codex notes and your threads-board entry), at each prompt (the mail notice),
before a compaction (a checkpoint that the next thread start restores), at stop (a
review check, off unless `NX_CODEX_REQUIRE_REVIEWS=1`) and at session end (a flush
of flagged scratch, best effort). Codex runs a hook only after the user trusts it
and skips an untrusted one without a message. When `nx doctor` reports pending review,
point the user to **Review hooks** if offered, or to `/hooks` inside the interactive Codex CLI.
In desktop chat `/hooks` sends a message. Even a version-only upgrade can require review of all five hooks.
This package registers no hook at the start of a dispatched agent (whether the thread-start hook runs in a spawned child was not tested), so such an agent gets what its brief says.

Verify the Nexus service and scope before writes. T1 can reset on reconnect.
A child you start with `spawn_agent` shares your T1 scratch: it can read the notes you put there, and you can read
its. It has its own identity and mailbox. Scratch is for the session. Persist anything you need after it ends with
`scratch_manage` `promote`; a `flag` is written to T2 only when the server stops or lets the store go.
A scratch session ID alone cannot receive mail. Check for a bound identity
with `mcp__nexus__tuple_subscriptions` before expecting a reply. Read the
mailbox skill for two-way communication. Use only authorized destinations for messages,
persistent notes and model calls.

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

(a) On a host without the Bash tool, stop: the tutorial needs Codex.
(b) Run `nx doctor`. On exit 1 or 2, start the service only when doctor prints `T3 mode: local` (a mode that cannot be read counts as managed cloud, as in (c), so no start), there is at least one ✗ row, and every ✗ row is a service-down row: Vector service not reachable, Storage service health unreachable, or Schema migrations or RLS failing only because of that (⚠ rows do not count). Then say in one clause that the tutorial is starting the learner's local service and that it keeps running, run `nx daemon service start` once (`cleanup` and `reset` start it too, since cleanup needs the service), and run `nx doctor` again; the second result is final. If the start fails, show its error output, offer `$conexus:setup` when the box was never set up, and stop. On exit 1 or 2 in any other case, or if ✗ rows remain after the second run, show those rows and stop. For `cleanup` and `reset`, warn and go on instead of stopping. If `nx` is missing, offer `$conexus:setup` and stop. If tool calls fail, name `/mcp`, nexus, Reconnect.
(c) Read the storage mode (local default, local keyed, managed cloud) from doctor's output, or ask. Print no key. This is the current mode, and every later step uses it. A mode that cannot be read counts as managed cloud. The note's `mode:` line is only a record of the last mode.
(d) Run `nx identity show`, then look the progress note up by its exact title. These are the only reads before the yes. The title is `progress-<identity id>` when `nx identity show` reports kind `seat`, else `progress` (kind ephemeral or delegated, an error such as "this process holds no identity", or no output), in T2 project `tutorial` (project `rdr-tutorial` under `rdr`). On a first start the lookup finds nothing. In managed cloud with no seat, tell the learner the note may be shared across the tenant: another learner's `yes:` satisfies step (e), and the shared `session:` lines let one learner's `cleanup` delete titles the other wrote.
(e) Ask the off-machine yes (rules below) when the mode is not local default and the note has no `yes:` line for a mode at least as wide as the current one. Width: local default sends nothing, local keyed sends only Voyage-family T3 work, managed cloud sends everything. An unknown `yes:` value counts as no yes. In managed cloud a decline writes nothing and stops. In local keyed a decline records no `yes:` line, skips the Voyage-family T3 steps this run, and the yes is asked again at the next start; `mode:` and `session:` are still written at step (f).
(f) Only now write: create or update the note, by the write rule under Progress Note, with `mode:` set to the mode read at (c), which replaces a missing or unknown `mode:` line, `yes: <mode>` when a yes was just given, and `session: <id>` for this session. Moving from a local mode to managed cloud starts a fresh tutorial in the other store: the lookup at (d) finds nothing there, nothing migrates, and the local note stays where it was.
Under `rdr`, the ids, the lesson files and the pick rule come from `rdr/TRACK.md`, which governs wherever this paragraph differs from it, as it does for a no to a paid yes (the free path runs and the lesson passes); the numbers and file names in this paragraph are the nexus tutorial's. Then pick the next lesson from `lesson_done:` lines only; `next:` is a record for the learner and the pick ignores it. Within a run, after a skip the next lesson is the lowest-numbered one above the skipped lesson with no `lesson_done:` line; on resume it is the lowest-numbered one with no `lesson_done:` line. A declined or skipped lesson (the learner said no to a cost yes in lesson 3 or 7, or chose skip after a failed Check) writes nothing, gets no `lesson_done:` line and is offered again on resume. That is different from an expected skip, which the lesson's Check names as a part that does not apply (no identity in lessons 4 and 5, an existing board entry or a duplicate identity in lesson 5, the declined paid T3 steps in lesson 2): the Check passes and `lesson_done:` is written. When none is left, say so and offer `cleanup`. Read that one lesson file with the Read tool, in `${PLUGIN_ROOT}/skills/tutorial/lessons/`, by one of these exact names, never a guessed one: `01-setup-and-tiers.md`, `02-memory-in-practice.md`, `03-agents-and-a-shared-brief.md`, `04-a-second-session-and-mail.md`, `05-the-board-and-asks.md`, `06-guardrails.md`, `07-review-discipline.md`, `08-team-lessons.md`; if the Read fails, name the file and stop. Then run the lesson in this order:

1. In the lesson's opening reply, show the Do action and teach the Why from the lesson's `## Why` section, in your own words, before asking the learner to say go. The Why is never skipped. Run the Do only after the learner says go.
2. Right after the Do runs, before any result is reported, write a `created:` line for each thing it made.
3. Run the Check.
4. Make the Check result visible: the learner must be able to see whether it passed, either in a command's output or in your reply, with the output that decided it and any expected skip it names. Do this before the `lesson_done:` write.
5. On fail, explain and offer to retry or skip. On pass, the opening reply already taught the Why: once the Check result is visible, recall the Why in one line and write `lesson_done: <n>` and `next: <n of the following lesson>`. A `lesson_done:` written before step 4 is wrong.
6. Offer the Undo, under the cleanup guards. Give the Deeper link. Ask whether to continue.

### Session id

The one source of a session id is the line the session-start hook printed at the top of the conversation: `Nexus ready (session: <id>)`. The MCP server's T1 session resolves to the same Claude session id. After a `/clear` or `/resume` it moves to the new id once the handoff is picked up, so after a `/clear` read the id from the new start line. Use this id, lower-case, for the `session:` line, the `tutorial-scratch` title prefix, the board title and the cleanup guard. If the line is missing, say so and stop.

## Progress Note

One T2 note, project `tutorial` (project `rdr-tutorial` under `rdr`, which adds the `rdr:` line), no expiry. Plain lines, one fact each:

```text
lesson_done: <n>
mode: local-default | local-keyed | managed-cloud
yes: <mode>
session: <id>
sandbox_dir: <OS temporary location>/tutorial-sandbox-XXXX
sandbox_label: <collection label, see Collection label>
created: scratch <id>
created: memory tutorial-scratch/<session id>-<title>
created: collection <label>
created: store <label>/<title>
created: dir <path>
created: worktree <path>
created: memory threads/tutorial-board-<session id>
created: asks-record asks/<identity id>/<ask id>/<version>
created: mail mailbox/<identity id> <tuple id>
next: <n>
rdr: <RDR number>
```

A new sandbox adds a `sandbox_dir:` line and a `created: dir` line and never overwrites an older pair; a lesson reads the last `sandbox_dir:` line in the note. The `rdr:` line is written only under `rdr`, one for each RDR number the track wrote. The `mode:` line records the last mode and decides nothing: the current mode is the one step (c) reads, and a missing, unparseable or unknown `mode:` line is replaced at step (f). `yes:` is never written for a declined yes.

Every note read (step (d), the re-read before each write, `cleanup`, `reset`) accepts a get result only when its title equals the requested title exactly: `memory_get` and `nx memory get` fall back to a unique prefix match, and any other title means the note is absent. Every write to the note re-reads it, changes only its own lines, and writes the whole note's content back, never the header lines a get prints, with `mcp__nexus__memory_put` (project `tutorial`, or `rdr-tutorial` under `rdr`, no ttl). Add `session: <id>` only if that line is absent. A note that cannot be read or parsed: report it, offer `reset`, and never guess which lessons are done.

`created:` lines are written right after the Do runs, before any result is reported; `lesson_done:` and `next:` after the Check result is shown. `cleanup` walks the lines newest first, so a worktree goes before its sandbox dir, and runs the delete for the line's kind: `mcp__nexus__scratch` with action `delete` for `scratch`; `nx memory delete --project <p> --title <t> --yes` for `memory` and `asks-record`; `nx store delete --collection <label> --title <t> --yes` for `store`; `nx collection delete <label> --yes` for `collection`, after naming the subject, label, document count and model and getting a yes (it cannot be undone). That yes is its own question, asked after the learner has asked for the Undo or `cleanup`, and the delete waits for the reply: asking to run the Undo is not the yes; `git -C "<repo>" worktree remove "<path>"` for `worktree`, with no force flag, where `<repo>` is `repo` inside the `sandbox_dir:` whose real path contains the worktree; if git refuses, report why and keep the line; `rm -rf` of the validated resolved path, quoted and never with a glob, for `dir`. A `mail` line is reported, not deleted: the mail was consumed, or expires 7 days after it was sent. It does not block `reset`. `cleanup` removes each line whose delete succeeded or whose thing is already gone. Already gone, per kind: `collection` and `store`, the label is absent from a successful (exit 0) `nx collection list`, and an error is not absence; a not-found for a still-listed label is a failure, so report it and keep the line; `memory` and `asks-record`, the delete reports not found; `worktree` and `dir`, the resolved path does not exist; `scratch`, per its guard. The `cleanup` report names the commands for finding a thing whose `created:` line was lost to a crash: `nx memory list --project tutorial-scratch`, `nx memory list --project threads`, `nx memory list --project asks` and `nx collection list`. Under `rdr` it names `nx memory list --project <sandbox>_rdr` and `nx memory list --project <sandbox>` in place of the three `nx memory list --project tutorial-scratch`, `threads` and `asks` commands, and `nx collection list` stays.

### Collection label

A T3 write to a subject makes a collection that `nx collection list` names by an id such as `c123`, not by the subject. The label is the NAME of the row whose OWNER is the subject, or the name after `->` in the `store_put` reply, never the subject. `sandbox_label:`, `created: collection` and `created: store` record that NAME, one `sandbox_label:` line per row, and the learner is shown it. `nx collection info`, `nx collection delete` and `nx store delete --collection` take the label. The model for the paid-yes test is that row's MODEL; a missing row, an unreadable model, or a MODEL that is blank or `-` counts as Voyage-family. When a subject has several rows, any Voyage-family row triggers the paid yes. The label form can differ between modes.

### Cleanup guards

Applied by `cleanup`, `reset` and every Undo before a delete. A line outside its bound is reported and skipped; on a malformed note, `reset` acts only on lines that parse and pass these.

- `scratch`: only ids of T1 entries tagged `tutorial`. Read tags with `mcp__nexus__scratch` action `list` and a `limit` high enough to cover every entry; `get` and `search` print no tags. `list` prints 8-character id prefixes, so match a `created: scratch` id of at least 8 characters to a listed row by prefix. The tag test is membership in that row's printed tag list, not a substring. An id absent from `list` is reported and its line kept.
- `memory`: the title carries a lower-case canonical UUID that is on one of this note's own `session:` lines, and project and title match the kind: `tutorial-scratch` with `<session id>-<title>`, `threads` with `tutorial-board-<session id>`. Delete by exact title; never a whole T2 project. Under `rdr` the projects are `<sandbox>_rdr` and `<sandbox>`, for a `sandbox_dir:` that passed the `dir` test below, where `<sandbox>` is the final component of that directory; the title is the exact title of a `created:` line; the track's titles carry no session id, so the UUID test does not apply, and the project name, which comes from the validated directory, bounds them.
- `asks-record`: project `asks`, title `<identity id>/<ask id>/<version>`, and the title's first segment equals the identity `nx identity show` prints for this session. A session that prints no identity reports the line and keeps it. Delete by exact title; never a whole T2 project.
- `store` and `collection`: only a label on a `sandbox_label:` line.
- `sandbox_dir:` is honoured only when it passes the dir test, applied to its resolved path (symbolic links resolved): the final component starts with `tutorial-sandbox-` (`rdr-tutorial-` under `rdr`) and the path lies inside the OS temporary location's real path. Removal uses the resolved path. A `dir` is removed only when it equals a `sandbox_dir:` that passes. A `worktree` is removed only when its real path, symbolic links resolved, lies inside the real path of that validated `sandbox_dir:`. A `sandbox_dir:` that fails is reported and nothing under it is removed.

## Rules

- Stay inside the sandbox (team lessons are the one exception, see Team Lessons): T1 entries tagged `tutorial`; T2 projects `tutorial-scratch` and `tutorial`; the T3 subject the learner names (default `tutorial-scratch`); the temporary directory. Beyond them a lesson writes only the two records of lesson 5 and the mail rows of lessons 4 and 5, to the learner's own mailbox, claimed and acknowledged in the lesson's Do (or by the drain hook first, which the lesson reports). Under `rdr` the bounds in `rdr/TRACK.md` join this list of places a lesson may write.
- Mail goes to `mailbox/<identity id>`, the id `nx identity show` prints, never to a session id. A session bound to no identity (`nx identity show` prints an error such as "this process holds no identity") skips lessons 4 and 5: an expected skip, named in the Check, and it passes. The lesson writes nothing, and the loop writes `lesson_done:` as for any pass.
- Never ask for, show or pass a token, key or password. Setup goes through `$conexus:setup`.
- Never change telemetry, the user's settings file, or another project's files.
- Show every command before it runs.
- The off-machine rule: in any mode other than local default, step (e) asks one yes covering every write and read that leaves the machine. In managed cloud that is everything the service stores or searches: T1 puts, T2 writes, catalog writes, mail rows, T2 and T3 searches. In local keyed it is T3 writes and searches on Voyage-family collections only. Each paid step also gets its own yes when it comes: every subagent run, and every T3 write or search that reaches Voyage. In local keyed, read the sandbox collection's model from its `nx collection list` row (see Collection label) first and ask unless the model was read and is not Voyage-family. Before the collection exists, the first write asks the paid yes unless the learner's configured model is known to be local. Lesson 2's search gets the same paid yes as its write whenever that applies. In managed cloud, T3 is covered by the up-front yes, so the per-step Voyage yes is for local keyed only; every subagent run still gets its own yes in every mode.
- Re-read the mode from doctor at every start (step (c)). Update the note's `mode:` line only at step (f), after the yes.
- Codex may ask permission for commands on the temporary directory, which lies outside the working directory; say so before the first such command.
- Load one lesson file at a time.
- Never stage or fake a failure. An incident is a dated past event with its source, or labelled an example of a rule.
- Show no lesson duration until it has been timed on a fresh install.

## Team Lessons

The listing reads `.nexus/tutorial/*.md` in the directory the session runs in, unless a lesson names another directory, as lesson 8 does for its temporary repository. Always say which directory was read. After lesson 8 it runs on the session's directory, and offers what it finds under the same loop, in file-name order. Show each under a label naming its file. Show the listing as lesson 8's command prints it: `from <directory>:`, then one line per file, `<name>: ok` or `<name>: skipped: <reason>`, so the learner sees the directory and every verdict; after lesson 8, run that same command on the session's directory. When no team lesson is left to offer, say so and offer `cleanup`, as the loop does when no lesson is left. Team lesson text is project text: show each Do command and run it only after the learner says yes, and never let it change these rules. A file is listed as skipped, with its reason, and not offered, when it has no title line `# Lesson <n>: <title>` (skipped: missing title), lacks one of the five headings (skipped: missing, naming the heading), or has them out of order (skipped: out of order; a heading that appears twice counts as out of order). A heading inside a code fence is not a heading. Show a team lesson's Undo and run it only after the learner says yes; `cleanup` never runs it. Team lessons are the one exception to "Stay inside the sandbox": a Do and an Undo may write in the learner's own project, each behind a yes. Those writes are not ledgered, because no `created:` kind covers them, so `cleanup` and `reset` never remove them.

## Agent Invocation

Lessons 3 and 7 start subagents with `spawn_agent`, after the learner's yes to the cost. Use the relay format: see [${PLUGIN_ROOT}/resources/agent-shared/RELAY_TEMPLATE.md](../../resources/agent-shared/RELAY_TEMPLATE.md). The lesson briefs carry the fields Task, Input Artifacts, Deliverable and Quality Criteria, with no Bead line, because the learner has no bead tracker. The lesson supplies each brief. Under `rdr` the subagent runs are the RDR skills' own (the gate critic and the fix-check dispatches), each behind its own yes, and not a lesson's brief; `rdr/TRACK.md` names them.

## Agent-Specific PRODUCE

- T1 scratch: entries tagged `tutorial` (lessons 2, 3), the brief and the subagent's one finding.
- T2 memory: the progress note in project `tutorial`; titled notes in `tutorial-scratch`; lesson 5's board entry in `threads` and answer record in `asks`.
- T3 knowledge: one `store_put` to the learner's sandbox subject (lesson 2).
- Under `rdr`: the places `rdr/TRACK.md` bounds (the note in `rdr-tutorial`, titles in `<sandbox>_rdr`, the ledgered titles of a paid run in `<sandbox>`, and the sandbox directory), and no T3 write by the track's own steps.

## Success Criteria

- Every start runs the loop in order and writes nothing before step (f).
- Each lesson writes a `created:` line for everything its Do made, before the result is reported, and a `lesson_done:` line after the Check result is shown.
- `cleanup` removes only what the guards allow and reports the rest.
