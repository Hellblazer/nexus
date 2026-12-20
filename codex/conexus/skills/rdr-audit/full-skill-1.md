Part 1 of 1 of rdr-audit
This part ends with the line `End of skill rdr-audit`. If this output begins with `Warning: truncated output`, or does not end with that line, it was cut: stop, and read the file again in line ranges.

---
name: rdr-audit
description: "Audit a project's RDR lifecycle for silent-scope-reduction base rate, or inspect/manage scheduled periodic audits"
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

# RDR Audit

Run `nx rdr preamble rdr-audit` to gather context.

## Arguments

The user's request text: the words that follow the skill name in the user's message (ask for them when there are none).

**Targeted dispatch**: if `the user's request text` carries flags/targets, re-run, via the
Bash tool, `nx rdr preamble rdr-audit -- <parsed args>` passing each parsed
token as a real argv token. Never splice raw `the user's request text` into a shell-quoted
line — free text with apostrophes/quotes breaks the quoting.

## Action

Follow the `rdr-audit-checklist` skill body.

The preamble above has already derived the target project and pre-scoped the evidence layer, AND run a closed-vocabulary scan of the target's `docs/rdr/*.md` frontmatter against the packaged `rdr-lifecycle` table: any on-disk `status:` value outside the table's domain is printed as a `FINDING:` line naming the file and the value; a file carrying `kind: companion` is skipped and counted separately (companions carry no lifecycle status at all). A separate `T2 <repo>_rdr status census:` line reports the same repo's T2-side status counts — this is informational only, never merged into the file findings. Directly under it, one `DRIFT:` line per RDR whose file frontmatter status and T2 status disagree, plus a count: nothing reconciles the two surfaces automatically (the session start reconcile that claimed to had never run and was deleted; `set-status` writes the file, the lifecycle skills write T2), so a disagreement is a finding for a human to settle by hand. If those `FINDING:` lines are non-empty, surface them to the user alongside the skill body's own drift-audit summary below; they are a distinct, mechanically-checked signal from the LLM-judged silent-scope-reduction audit the rest of this command runs.

A `Needs re-examination (T2 <repo>_rdr markers):` section follows the census: every `needs-reexamination: RDR-<from> <old>-><new>` line that `nx rdr set-status` appended to a dependent's T2 entry when a record joined to it by a `supersedes` edge changed status. Each marker names the flipped record, its transition, and the edge (`RDR-a supersedes RDR-b`) so the direction is on the line; a repeated flip does not stack a duplicate. Report-only: surface the list verbatim, never treat a marker as blocking. A marker is CLEARED by hand, by deleting its line from the dependent's T2 entry once that record has actually been re-examined (and its own status flipped if the re-examination changes it) -- the audit listing is what is left to do, and an entry that keeps accumulating lines is one nobody re-examined.

The skill body should:

1. **Seed T1 link context** to the audit prompt record's tumbler so audit findings auto-link (look it up with a catalog search: tumblers are per install; skip the seed when the catalog has none)
2. **Run the main-session transcript pre-step** — NOT delegatable (see skill body §Main-Session PRE-STEP). Honor the `--no-transcripts` flag if passed.
3. **Load the canonical prompt** from the shipped `${PLUGIN_ROOT}/resources/rdr_process/AUDIT-PROMPT.md` (T2 `nexus_rdr/067-canonical-prompt-v1` overrides it when present) and substitute `{project}` + `{transcript_excerpts}`
4. **Dispatch `deep-research-synthesizer`** via `spawn_agent` with `reasoning_effort: "medium"` and the substituted prompt as the task body
5. **Parse the subagent output** for verdict, incident count, confidence, drift distribution
6. **The skill body owns `memory_put`** — persist the full output to T2 `rdr_process/audit-<project>-<YYYY-MM-DD>` permanently (omit `ttl`). Do NOT rely on the subagent to self-persist (Phase 1b finding: 0/3 runs self-persisted).
7. **Surface a compact summary** to the user: verdict, rate, confidence, drift distribution, T2 record id for the full record
8. **Discrepancy check**: `memory_search(project="rdr_process", query="audit-<project>")` — if this audit contradicts a prior one (different verdict category or dominant drift category), flag it for user review before returning

For management subcommands (`list` / `status` / `history`), follow the `## Management Subcommands` section in the skill body. They are read-only and must not mutate OS or T2 state.


End of skill rdr-audit
