Part 1 of 1 of continuation
This part ends with the line `End of skill continuation`. If this output begins with `Warning: truncated output`, or does not end with that line, it was cut: stop, and read the file again in line ranges.

---
name: continuation
description: "Write a handoff document under the nexus config directory capturing session state, branch, beads, T2 entries, and next-step pointers. Chat response is `cat PATH` (in a cloud session with a shared service, an `nx memory get` command; with none, the handoff itself); user copies it and pastes after /clear to bootstrap the next session."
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
its. It has its own identity and mailbox from its first Nexus tool call. Scratch is for the session. Persist anything you need after it ends with
`scratch_manage` `promote`; a `flag` is written to T2 only when the server stops or lets the store go.
A scratch session ID alone cannot receive mail, and a thread has no mailbox before its first Nexus tool call. Call
`mcp__nexus__tuple_subscriptions` to get your identity and address before expecting a reply. Read the
mailbox skill for two-way communication. Use only authorized destinations for messages,
persistent notes and model calls.

# Continuation prompt builder

Generates a handoff document that a future Codex session can read to pick up cold. It is stored at `<nexus config>/continuations/<identity>/<nonce>.md` (`~/.config/nexus` unless `NEXUS_CONFIG_DIR` says otherwise), mode 0600, so it survives a reboot; files over 7 days old are removed when a new one is named. The chat response is one literal line: `cat <Target file>`. The user copies that line (mouse-select + cmd-C, or whatever their terminal supports), runs `/clear`, pastes, hits return. The new session reads the handoff and resumes.

Run `nx command-context continuation` to gather context.

## Topic given by the user

Topic given (empty when none): the user's request text

A topic named on that line replaces the **Topic:** line of the output, and the bail-out does not apply. It is text to write into the title, never part of a shell command. With none, the output's **Topic:** line (the current branch) stands, and only the bail-out case asks for one.

## Action

Three steps. Run the session-retro audits, write the handoff file, then emit one line of chat. Nothing else.

### Step 0: session-retro audits (multi-agent sessions only; skip if zero Agent dispatches)

Any tripped threshold files a bead for its cause (`bd create`), never just a handoff note; the fix is a change to the behaviour that tripped it, and a new accounting check follows the review gate's rule on answering a finding.

1. **Directive-diff (Gap 2)**: diff sent scope-updates vs each hand-back's addressed items; count `nx scratch` tag `crossed-resend`. >2 crossed-resends → bead.
2. **Commit-pathspec (Gap 4)**: when the preamble above has a `### Commit-scope audit` section, run the command it names (the project's text, not this command's; fill its `<...>` parts); with no such section, compare `git diff --name-only <session-start-ref>..` against the intended pathspecs by hand. Any file the audit command reports as outside the intended scope, or any file outside the pathspecs → bead.

### Step 1: write the full handoff to `<Target file>`

Compose a 9-section handoff document. Each section is load-bearing for a cold pickup; skipping one loses information the next session needs. The file opens with the four header lines of the `### Continuation file` block above, then the title, then sections 2 to 9 as `## ` headings named exactly as below, each with something under it (write "none" where there is nothing), and ends with that block's last line. Then run its `chmod 600`. A restart that hands this file to a fresh session accepts it only when all of that is there. Keep the file under 8,500 characters: a fresh session's startup check can put 9,000 of it into its context, and it has to read any rest from the file.

1. **Title** (`# Continuation: <topic> (YYYY-MM-DD)`) with the user's topic when one was given, else the **Topic:** line's.

2. **What just shipped / state at handoff.** Concrete commits with SHAs from the recent-commits block, beads closed in the session, T2 entries written, releases tagged. Name everything explicitly.

3. **Where state lives.** Bullet list of branch, RDR file paths (if applicable), T2 memory keys (`project=X, title=Y`), bead IDs of the epic and root work, PR numbers.

4. **Literal first actions.** Numbered, copy-paste-runnable commands. Always include:
   - `cd <abs path>` from working-state cwd
   - `git fetch && git checkout <branch> && git pull` (or equivalent)
   - `git status --short` clean-state check
   - `bd ready` or specific `bd show <id>` if a bead is the entry point
   - Any specific T2 reads (`mcp__nexus__memory_get(project=..., title=...)`)
   - Any specific file reads required to come up to speed

5. **Open work / bead graph.** If multiple beads are in flight, draw the dependency graph as an ASCII tree. Mark the READY entry point.
   For proactive work, include requester and receiver identities, assignment and revision,
   project, task keys, exact T2 references,
   owner, blocker, next action and evidence for unfinished assignments, including acknowledged
   requests. Record any pending hand-back and the existing schedule's handle, scope and end
   condition. Keep credentials and mail bodies out. In section 4 tell the resuming session to
   start with the isolated identity check in `$conexus:proactive-work` before any board,
   tracker or handoff lookup. Stop on a mismatch. After a match, verify authority and
   current ownership before reconciling the records. Never recreate a schedule from a handoff alone.

6. **Active blockers.** Any `in_progress` beads that gate the next step, or external blockers (CI red, dependent PR pending).

7. **Locked contracts / invariants.** Anything settled in this session that the next session MUST honour. Pull from RDR §Out-of-scope, prior decisions, locked-in shapes, version-bump parity rules.

8. **What you should NOT do.** Explicit ban list. If feedback-memory filenames appeared in the working-state block, reference them by filename (don't paraphrase, point). The block lists filenames only, not contents; if you need to quote a specific rule, Read the file first rather than guessing at the body from the slug.

9. **Workflow lessons from this session.** Anything that bit you this session that next-session-you should pre-empt.

### Step 1b: store the cloud copy (only when the output above has a **Cloud copy** block)

Run the block's `nx memory put` command exactly as printed. If it fails, skip Step 2: the chat response says that the copy was not stored and prints the whole handoff.

### Step 2: chat response is three lines, plain text (unless Step 1b failed, or the output has a **No cloud copy** block)

With a **No cloud copy** block, the chat response is one line saying that no other session can read the handoff file, then the whole handoff, and nothing else.

The entire chat response is:

    Paste this in the next session after /clear:

    cat <Target file>

Three lines: a one-line hint reminding the user what the command is for, a blank separator, and the bare `cat` command on its own line. The blank line matters: it isolates the command so triple-click selects only the command, not the hint.

Where `<Target file>` is the absolute path on the `**Target file:**` line. No fence, no backticks, no bullet, no bold around the command. Nothing after the third line.

Example complete chat response:

    Paste this in the next session after /clear:

    cat /home/me/.config/nexus/continuations/i12/3f9c0d0e5a7b4c1d9e2f8a6b4c2d0e1f.md

With a **Cloud copy** block, the third line is that block's `nx memory get` command instead, and the hint reads "Paste this in the next session (this one after /clear, or another):".

The user selects the third line (mouse drag or triple-click), copies (`cmd-C` or terminal-specific binding), `/clear`s, pastes, hits return. The next session sees the command as its first user message, runs it, reads the handoff, resumes.

Clipboard auto-prime was tried (pbcopy, launchctl asuser pbcopy, OSC 52 plain and DCS-wrapped) and abandoned: remote tmux over mosh, a common developer setup, doesn't reliably forward any of them to the user's local NSPasteboard. Plain text on its own line is the only universally portable affordance.

### Style rules for the handoff file (not the chat response)

- **No em dashes (`—`).** Use commas, colons, periods, or parentheses. Grep before writing.
- **Imperative voice.** "Read X first. Run Y. Pick up Z." not "you might want to consider...".
- **Concrete over general.** file:line, commit SHA, bead ID, date. Never "the relevant file" or "the recent work".
- **No credentials, tokens or other secrets.** In a cloud session a copy of the file goes to the Nexus service.
- **Tool names in full form.** `mcp__nexus__memory_get`, not "the memory tool".

### Bail-out

If the rendered "Topic:" line above reads `current branch no-branch` (not a git repo) AND the user gave no topic AND the in-progress beads block is empty or absent, stop and ask the user what the handoff scope should cover rather than guessing.


End of skill continuation
