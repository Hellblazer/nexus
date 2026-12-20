Part 1 of 2 of rdr-audit-checklist
This part ends with the line `Next: full-skill-2.md`. If this output begins with `Warning: truncated output`, or does not end with that line, it was cut: stop, and read the file again in line ranges.

---
name: rdr-audit-checklist
description: "Use when auditing a project's RDR lifecycle for silent-scope-reduction frequency, or when inspecting or managing scheduled periodic audits"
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

# RDR Audit Skill

Wraps the canonical audit pattern proven in a validation spike as a one-command skill. Delegates the classification work to the **deep-research-synthesizer** agent, dispatched with `reasoning_effort: "medium"`: the classification is a gate, so it does not take the agent's low default. See [${PLUGIN_ROOT}/registry.yaml](../../registry.yaml).

**Phase 2a scope**: default-mode audit dispatch only. The `list` / `status` / `history` management subcommands are added in Phase 2b (`nexus-dqp.4`) and are not implemented here.

## When This Skill Activates

- User invokes `$conexus:rdr-audit` (no argument → current project) or `$conexus:rdr-audit <project>` — runs the audit
- User says "audit this project", "run the silent-scope-reduction audit", "check the base rate on `<project>`"
- Periodic audit trigger fires headlessly: external cron or launchd invokes `codex exec '$conexus:rdr-audit <project>'` on the user's local machine
- User invokes a management subcommand: `list` / `status <project>` / `history <project>` (Phase 2b)

## Inputs

- **First positional argument** is either a subcommand OR a project name:
  - No argument → audit current project (see Current-Project Derivation below)
  - `<project>` → audit the named project (e.g., `nexus`, a public project the user owns)
  - `list` → list scheduled audits (Phase 2b, read-only)
  - `status <project>` → show next-fire timestamp + last-run outcome (Phase 2b, read-only)
  - `history <project>` → list last N audit findings for a project (Phase 2b, read-only)
- **Optional audit mode flags** (Phase 2a):
  - Time window (default: last 90 days)
  - Pinpoint incident (specific RDR ID to compare against §Problem Statement)
  - `--no-transcripts` — skip the transcript-mining pre-step entirely (fast path)

## Current-Project Derivation

When invoked with no positional argument, derive the target project **name** via this precedence chain:

1. **`git remote get-url origin`** — parse the repo name from the remote URL; strip the `.git` suffix and take the last path component
2. **Fallback to `pwd` basename** if `git remote` fails, returns empty, or is ambiguous
3. **Final fallback: prompt the user** — ask "Which project should I audit? (no current-project could be derived)"

Derivation happens in the skill body before anything else runs. The derived name is what gets substituted into `{project}` in the canonical prompt.

## Project Worktree Path Resolution

The skill body resolves the **absolute filesystem path** to the target project's worktree so the canonical prompt can Glob files via fully-qualified paths. There is no universal convention for where users keep project worktrees, so the resolution precedence is:

1. **Explicit path argument**: if the positional project argument is already an absolute path (e.g. `$conexus:rdr-audit /srv/work/ART`) OR a path containing a `/`, use it directly and derive the project name from its basename.
2. **The checkout you run in**: when the current git checkout's repo name (the parent of its git common dir, so a linked worktree names its repo, not its directory) equals the project name, that checkout is the worktree, ahead of every root below including an explicit `NEXUS_PROJECT_ROOTS` (the roots alone scanned nothing from a repo outside them, and from a linked worktree they scanned the primary checkout). The env is a standing default; the checkout you stand in is this invocation's intent. The preamble's `**Worktree found:**` line names which source won.
3. **`NEXUS_PROJECT_ROOTS` env var**: colon-separated list of directories under which the user keeps project worktrees. Example: `NEXUS_PROJECT_ROOTS="$HOME/src:$HOME/work"`. The skill body expands `~` and `$HOME`, probes each root for a child directory matching the project name, and uses the first existing match.
4. **Default candidate roots** (probed in order, used only if `NEXUS_PROJECT_ROOTS` is unset): `$HOME/git`, `$HOME/src`, `$HOME/projects`, `$HOME/code`, `$HOME/work`, `$HOME/dev`, `$HOME/Documents/git`. None of these are authoritative — they are common conventions, not assumptions. Users whose project roots are elsewhere should set `NEXUS_PROJECT_ROOTS`.
5. **Not found**: if no root/project combination resolves, the audit still runs — it skips the file-based evidence layer and relies on T2 `rdr_process` + RDR cross-references. Surface a user-visible note: "No local worktree for `<project>` found under `NEXUS_PROJECT_ROOTS` or default candidates; proceeding with T2 evidence only. Set `NEXUS_PROJECT_ROOTS` to restore file-based evidence."

The resolved absolute path is what gets substituted into `{project_path}` in the canonical prompt. The relative project name goes into `{project}` separately for display purposes. Never let the canonical prompt Glob a relative path — it will resolve against the main session's CWD (not the target project) and silently audit the wrong files, as surfaced in the first validation run.

## Transcript Pre-Step

Codex keeps no per-project transcript tree that this audit can mine, so the transcript pre-step is skipped as if `--no-transcripts` was passed: leave `{transcript_excerpts}` empty and dispatch. The canonical prompt supports the empty case.

## Bead Sweeps

`bd search` is case-sensitive on RDR tokens: `bd search 'RDR-<n>'` misses what `bd search 'rdr-<n>'` finds. Any audit/sweep step that queries beads by RDR id MUST:

1. Query BOTH case forms (`RDR-NNN` and `rdr-NNN`) and union the results — a single-form empty result is NOT a "no open beads" clear.
2. Never match on the bare number alone: RDR numbers collide across projects (two projects can each hold an RDR numbered the same). Always carry the `RDR-`/`rdr-` prefix, and verify project scope on each hit before counting it.

**Fast path**: the transcript pre-step is always skipped under Codex (no per-project transcript tree), as it is when `--no-transcripts` is passed: dispatch with an empty `{transcript_excerpts}` block. Phase 1b validated that the prompt handles the empty case cleanly.

## Canonical Prompt

The skill embeds the pinned canonical prompt at dispatch time. The prompt ships with the plugin at `${PLUGIN_ROOT}/resources/rdr_process/AUDIT-PROMPT.md`, so it is there on an install whose T2 holds no `nexus_rdr` entries. A T2 entry of the same name overrides the shipped text:

1. `Read` `${PLUGIN_ROOT}/resources/rdr_process/AUDIT-PROMPT.md`. Then try `mcp__nexus__memory_get(project="nexus_rdr", title="067-canonical-prompt-v1")` (stored with no `ttl`, i.e. permanent; reference by stable title only — do not pass any runtime numeric id as a parameter). If it returns an entry, that entry replaces the shipped text; if it reports no such entry, use the shipped text. Either way the prompt is everything below the marker heading in the file (the one that says the text below it is what the skill embeds).
2. Substitute `{project}` with the derived project name (bare name, for display)
3. Substitute `{project_path}` with the resolved absolute worktree path (see §Project Worktree Path Resolution) — this MUST be an absolute path with no tilde, no `$HOME`, no relative components. The canonical prompt uses `{project_path}` wherever it Globs evidence files.
4. Substitute `{transcript_excerpts}` with the pre-step block (empty if fast path)
5. Pass the substituted text as the subagent's task body

Do NOT inline the canonical prompt text into this skill file — the shipped resource is the single source of truth, and a T2 entry under the stable title is the override. Changing the default prompt for everyone is an edit to the resource file. The T2 entry exists for trying a variant on one machine before that edit: it wins over the shipped file for as long as it exists, so a stored copy goes stale when the shipped text changes. When the resource file changes, re-`memory_put` the new body over the entry (or delete the entry), and when you notice an entry that differs from the shipped file only by older text, do the same.

## Behavior — Audit Dispatch (default mode)

1. **Derive project name** (see Current-Project Derivation)
2. **Seed T1 link context** so the auto-linker ties findings to the RDR that defines this audit. Tumblers are per install, so look the RDR up first: `mcp__nexus_catalog__search(query="cross-project RDR audit loop", content_type="rdr")`, and use the tumbler it returns. If the catalog does not hold that RDR on this install, skip the seed (the audit still runs; its findings just are not auto-linked).
   ```
   mcp__nexus__scratch(
     action="put",
     content='{"targets": [{"tumbler": "<audit RDR tumbler from the catalog search>", "link_type": "cites"}], "source_agent": "deep-research-synthesizer"}',
     tags="link-context"
   )
   ```
3. **Main-session PRE-STEP** (transcript mining, see above — NOT delegatable)
4. **Load canonical prompt** (the shipped `AUDIT-PROMPT.md`, or the T2 override when one exists; see above) and substitute `{project}` + `{transcript_excerpts}`
5. **Dispatch the deep-research-synthesizer agent** via `spawn_agent` with `reasoning_effort: "medium"` and the substituted prompt as the task body (see Agent Invocation section)
6. **Wait for the subagent result**
7. **Parse the output** — extract the verdict category (VERIFIED / PARTIALLY VERIFIED / INCONCLUSIVE / FALSIFIED), incident count, confidence level, and drift-category distribution
8. **Skill body owns persistence** (critical — see Persistence Ownership note below): after the subagent returns, the main session calls `memory_put` to persist the full output. Subagents do NOT reliably self-persist; this was observed in 3/3 Phase 1b spike runs where subagents acknowledged persistence instructions but never called `memory_put`. The skill body itself must own this step.
   ```
   mcp__nexus__memory_put(
     project="rdr_process",
     title="audit-<project>-<YYYY-MM-DD>",
     tags="rdr-audit,<project>,audit",
     content=<full subagent output with next_expected_fire timestamp header>
   )
   ```
9. **Surface a compact summary to the user**: verdict category, rate, confidence, drift-category distribution, and the T2 record id for the full detail
10. **Discrepancy check**: `memory_search(project="rdr_process", query="audit-<project>")` to find prior audits. If this audit contradicts a prior one (different verdict category OR different dominant drift category), flag the discrepancy for user review before returning



Next: full-skill-2.md
