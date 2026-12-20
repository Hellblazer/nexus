Part 1 of 2 of prose-cut
This part ends with the line `Next: full-skill-2.md`. If this output begins with `Warning: truncated output`, or does not end with that line, it was cut: stop, and read the file again in line ranges.

---
name: prose-cut
description: "Use only from the site-page review gate, to count a page's prose words, to cut words from one web page or exploration essay against a voice card and a word budget, and then to record the gate's decisions on those cuts. Invoked as conexus-prose-edit:prose-cut."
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

# Prose cut

Arguments: the user's request text

The cut-only half of prose-edit, for a caller that is a model and not an author: the site-page review gate. It proposes cuts and nothing else. It never changes the document except through `REVIEW apply`, which the decide run below calls. It asks no question: the caller decides, in a second run.

Run the scripts from the project directory. Resolve each path against the installed plugin and pass each argument separately, quoting paths with spaces.

| Name | Command prefix |
| --- | --- |
| BRIEF | `python3 ${PLUGIN_ROOT}/skills/prose-edit/scripts/brief.py` |
| REVIEW | `python3 ${PLUGIN_ROOT}/skills/prose-edit/scripts/review.py` |

## Invocation

| Form | Meaning |
| --- | --- |
| `<path>[:<start>-<end>] --mode cut-only --voice-card <file> --word-budget <N> [--genre <G>] [--budget <N>]` | Cut run. The voice card is a text file the caller wrote. The word budget is a target, not a cap. Budget caps the sentence edits and defaults to 10. |
| `count <path>[:<start>-<end>]` | Count run. Prints `{"words": N}`: the prose words of the page or range, the visible words outside protected regions and markup, an entity counted as the character it stands for. It is the unit of `words.document` in a cut run's output, so the caller picks the word budget from it and reports the final count in it. Nothing is written. |
| `decide <work> --accept <spec> [--reject <spec>] [--hold <spec>] [--reasons-file <file>]` | Record the caller's decisions on a cut run's cuts. `<work>` is the `WORK=` path the cut run printed. Every cut run is decided, `--accept none` included. |

## Cut run

1. Run `BRIEF parse <token>...` with the arguments as tokens. On exit 1 show stderr and stop. Branch on `mode` in the JSON: `cut-only` continues; `count` goes to the Count section; `decide` goes to the Decide section; any other mode is not this skill's (it only counts, cuts and decides): say that `/prose-edit` does it, and stop.
2. Build the brief: `BRIEF build <target> --budget <budget> [--genre <genre>] --mode cut-only --voice-card <voice_card_file> --word-budget <word_budget> --work`, with `--genre` left out when `genre` in step 1 is null. It prints a header, a blank line and the brief. The header names `WORK=<dir>`, `DISPATCH=<prompt>`, `REPLY=<path>`, `FILTERED=<path>` and more paths this skill does not use.

   | Result | Do |
   | --- | --- |
   | exit 0 | Continue. |
   | exit 1, stderr contains `no genre` | Show stderr, say the caller must pass `--genre`, and stop. Never choose a genre, and never ask for one. |
   | any other non-zero exit | Show stderr and stop. |

3. WORK is the directory on the `WORK=` line. Every path below comes from a header line and is used exactly as printed: `<work>` is the `WORK=` path, `<reply>` the `REPLY=` path, `<filtered>` the `FILTERED=` path. Never type the word WORK as a path and never create a directory named WORK. On every stop after WORK exists and before step 7, delete WORK first with `BRIEF rmtmp '<work>'`. Step 7 ends the run with WORK in place, because the decide run needs it.
4. Dispatch the `line-editor` agent: call `spawn_agent` with `fork_turns` set to `"none"` (the default forks your whole conversation and ends independence), a unique `task_name` (lowercase letters, digits and underscores only; a finished child keeps its name, so each dispatch needs its own) that begins `line_editor_` and ends with the round number, `line_editor_r1` for the first dispatch and `line_editor_r2` for a confirmation pass (never reuse a name), and a `message` as follows. When `spawn_agent` lists the `nexus-line-editor` agent type (the profile is installed with `nx codex install-agents`; the tool says to omit `agent_type` unless asked, and this is the ask), pass `agent_type` set to `nexus-line-editor`: the profile is already the child's whole role, so the message carries the brief alone and does not name a role skill. When `spawn_agent` does not list it, omit `agent_type` and have the message tell the child to open and follow the `conexus-prose-edit:line-editor` role skill (Codex reads no `$skill` mention in a spawn message, so name the skill, give the path of that skill's SKILL.md from your own skill list, and have the child read its SKILL.md and every `full-skill-N.md` it lists), then carry the brief. Either way the message states the role's tool restrictions as text (the child has all your tools; use only the read, search and file-listing tools and change nothing), then call `wait_agent`: it sleeps until a message arrives or its timeout passes and returns no content, because the child's final answer comes to you as a message (if it woke without one, call it again). The `message` is that role line, then the text after `DISPATCH=` on the header line, exactly as printed: copy it whole, change nothing, add nothing, and never type a path yourself. Do not paste the brief into the prompt. If the line-editor says it cannot read the brief, delete WORK, show its error and stop. Wait for its reply. Call `wait_agent` to sleep until that message arrives (it returns no content) and do nothing else meanwhile.
5. Write the agent's whole reply, once, with the Write tool to the `<reply>` path. Keep its indentation and its json fence as they are: the filter reads both. Never copy the reply with Bash.
6. Run `BRIEF filter <target> --budget <budget> --mode cut-only --word-budget <word_budget> --save '<filtered>' < '<reply>'`, then `REVIEW render <target> --work '<work>' [--genre <genre>]`, passing `--genre` when step 1 gave one. On exit 3 (a T2 outage) keep WORK, show stderr and stop. On any other failure delete WORK, show stderr and stop.
7. Report to the caller and stop. Print `WORK=<the work path>` first, so the caller can decide later. Then show, from the filter output:

   | Part | Show |
   | --- | --- |
   | `words` | `document`, `budget`, `removed`, `after` and `counts`: `removed` counts the sentence edits only, never the paragraph cuts. Then each `warnings` entry, among them a kept cut that removes a negation (not, never, don't and the like) or a limit (only, must, unless and the like), and a markdown cut that leaves a `*` or a backtick without its pair: the filter checks structure, so the caller reads such a cut for its meaning, and the list is short, so no warning is not proof that no negation went. |
   | `edits` | Each as `<n>. <old> -> <new> (<reason>)`. |
   | `paragraphs` | Each as `[P<n>] cut: <paragraphs>. <advice>`. A paragraph cut is advice: the caller applies it with its own edit or ignores it, and this skill never does. It takes no decide number and nothing is stored for it, so one the caller declines comes back on the next run. |
   | `note` | The editor's note. |
   | `dropped`, `dropped_paragraphs`, `dropped_queries` | Each as `<n> <old or paragraphs or anchor> (<cause>)`. |
   | `unplaced` | Each edit `REVIEW render` could not place, with its cause. |

   Say that the cuts are proposals and the document is unchanged until the caller runs `decide`.

## Count

1. Run `BRIEF parse count <path>` with the caller's arguments as tokens (the first token is `count`). On exit 1 show stderr and stop. The JSON holds `target`.
2. Run `BRIEF count '<target>'`. Show its output, `{"words": N}`, and say that N counts the visible words outside protected regions and markup, an entity counted as the character it stands for. On a non-zero exit show stderr and stop. It changes nothing and makes no work directory.

## Decide

The caller's reasons for its rejections go in one file: it writes `{"<n>": "<reason>"}` (one key per rejected cut) to `<work>/reasons.json`, a file directly in `<work>`, and passes `--reasons-file '<work>/reasons.json'`. A reasons file anywhere else is refused.

A cut named in no set is held: the text stays and nothing is stored. A rejection stays until the author removes it with `$conexus-prose-edit:prose-edit rejections '<page>' --remove N`: the cut is stored for the page and the editor does not propose it again, so `--reject` is for a cut declined on its merits and for nothing else. An accepted cut whose old text no longer matches the page (the caller's own fix changed it) is skipped with the cause `not-found`, and a skipped cut is not stored. A paragraph cut takes no decide number and nothing is stored for it.

1. Run `BRIEF parse decide <work> --accept <spec> [--reject <spec>] [--hold <spec>] [--reasons-file <file>]`, with the caller's arguments as tokens. On exit 1 show stderr and stop. The JSON holds `apply_argv`, the arguments for `REVIEW apply`.
2. Run `REVIEW apply <apply_argv...> --dry-run`, each element of `apply_argv` as its own argument. It prints the sets it understood and changes nothing. Show `accept` (the new text goes in), `hold` (the text stays, nothing stored), `reject` (the text stays and the cut is stored as a rejection for the document), `unplaced` and `would_skip` with its causes.
3. Run `REVIEW apply <apply_argv...>`, the same command without `--dry-run`, without asking: the caller's arguments are its decision. The dry run and this run are one step, and the dry run is what lets the script allow the real run.
4. Show what the run printed: `applied` as `<n>. <old> -> <new>`, `skipped` as `<n> skipped: <cause> (<detail>)`, `rejected`, `held` and `unplaced` as numbers. A successful apply has deleted WORK.

   | Result | Do |
   | --- | --- |
   | `log_error` in the output | The file was written and the session log was not. Run `REVIEW log-retry --work '<work>'`, and show its result. |
   | exit 3, or exit 1 with `run apply again` in stderr | Nothing was changed. Keep WORK, show stderr, say the caller may run decide again, and stop. |
   | exit 1 with `expired` in stderr | The work directory was swept after two hours idle. Show stderr and stop; the caller starts again from the cut run. |
   | exit 1 with `--accept`, `--hold`, `--reject` or `--reasons-file` in stderr | The caller's decision names a number that is not an edit, or an edit that is not a cut. Show stderr and stop. WORK is still there. |
   | any other failure | Show stderr and stop. |



Next: full-skill-2.md
