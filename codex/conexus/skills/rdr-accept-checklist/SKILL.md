---
name: rdr-accept-checklist
description: "Use when a gated RDR returned PASSED and you want to officially accept it for implementation"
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

# RDR Accept Skill

Accepts an RDR after it passes the gate. This is the author/reviewer decision point between gate validation and implementation.

> **PROHIBITION — PLANNING CHAIN INTEGRITY**
> You MUST NOT create beads, write plans, enrich beads, or perform any planning/enrichment work yourself.
> You are the **caller only**. Running `bd create`, `bd dep add`, `bd update --description`,
> or writing plan content in the Planning Chain is a HARD STOP — halt and report the error.
> Only the dispatched subagent (strategic-planner) and the MCP tool calls (nx_plan_audit, nx_enrich_beads) do this work.
> The one write you make is step 7.4: `nx_enrich_beads` returns text and writes nothing, so you append that text, unchanged, to the bead's notes.
> Doing it yourself bypasses the audit and enrichment chain, producing unvalidated plans.
>
> **SUBAGENT FAILURE**: If any subagent in the chain fails or returns partial results,
> you MUST NOT compensate by doing the subagent's work yourself. Report the failure,
> state which step broke, and provide the retry command. "Let me finish this directly"
> is the exact behavior this prohibition exists to prevent.
>
> If `spawn_agent` is not available (e.g., you are a subagent), report:
> "Cannot dispatch planning chain — `spawn_agent` unavailable. Run $conexus:rdr-accept from the main conversation."

## When This Skill Activates

- User says "accept this RDR", "mark as accepted", "approve the RDR"
- User invokes `$conexus:rdr-accept`
- Gate returns PASSED and user confirms acceptance

## Input

- RDR ID (required) — e.g., `003`

## Path Detection

`{rdr_dir}` below is the RDR directory: `.nexus.yml` `indexing.rdr_paths[0]`, default `docs/rdr` (the Step 0 snippet of the rdr-create skill, stored as `RDR_DIR`).

`<RDR dir>` is the absolute path of the RDR directory: `$RDR_DIR` joined to the repository root of the worktree in use.
In any brief or relay, put the absolute path itself where `<RDR dir>` stands, never the placeholder or the shell variable: a dispatched agent cannot expand either.

## Behavior

0. **T2 idempotency and self-healing** — compare the File Status (RDR frontmatter `status:`) against the T2 metadata status:
   - **Both show `accepted`**: true no-op. Print "RDR is already accepted (file and T2 agree)" and stop.
   - **File shows `accepted`, T2 does not**: self-healing — update T2 to match the file, then stop (no further steps).
   - **T2 shows `accepted`, file shows `draft`**: self-healing — this is the ledger-drift case. Run `nx rdr set-status {id} accepted`, then `git add` the updated file + README, then stop.
   - **File shows `draft` and T2 shows `draft` (or T2 record not found)**: normal flow — proceed to step 1.
1. **Verify gate result** — read `{id}-gate-latest` from T2. Block if outcome is not PASSED. Block if the record has a `prior:` chain and no `fix_check:` (a skipped fix check), if its `fix_check:` sha is not the record's `blob:` (its `commit:` when it has no `blob:`; the gate cited a fix check of an older tree), or if the named `{id}-fix-check-<sha>` record does not exist in T2.
1b. **Disposition residuals** — for every `residuals:` line in the gate record (findings a round-3-or-later gate recorded instead of blocking), name a disposition: the commit sha that fixed it, or the bead id that carries it. A residual classed `DISCOVER-AT-IMPLEMENTATION` is dispositioned by a bead id, and the bead names the Implementation Plan phase whose steps would hit it. A residual classed `BLOCKS-PLANNING`, or an unclassified residual (every line written before the class field existed), needs an explicit author disposition — a sha (with its fix check) or a bead — and the choice is recorded, never defaulted. Record the dispositions in Revision History: one line, naming each residual's disposition (sha or bead id) — never the finding text itself. A residual with no disposition blocks accept.
1c. **Fix-check the dispositioning change** — a residual dispositioned by a change to the RDR file carries a fix check on that change. Dispatch substantive-critic with ONLY that diff — the range is `git diff <gated-blob> <blob-now>`, where `<gated-blob>` is the gate record's `blob:` and `<blob-now>` is `git rev-parse --short=12 HEAD:<rdr file>` (a record with only `commit:` reads `git diff <commit>..HEAD -- <rdr file>`) — and the RDR file, under the same brief the re-gate fix check uses, and store the verdict as `{id}-fix-check-<sha>` in project `<repo>_rdr`, where `<sha>` is the RDR file's blob after the disposition. A gated blob that never landed (a squash, or a later edit) cannot be diffed: read the gated text from the gate record's `commit:` (possibly orphaned; the reflog or the pre-rebase branch holds it), or re-gate. A residual dispositioned by a bead id changed nothing in the file and needs none. The fix check is three independent dispatches of the fix-check brief on the same range, never one; the caller computes the consensus and stores one verdict naming all three; a defect counts only when at least two of the three raise it, whichever lines each cites, its Class is the one at least two of the three assign, and a three-way class split reads as BLOCKS-PLANNING; a defect one critic alone raises is recorded as an observation and never fails the check; the check fails only on a counted BLOCKS-PLANNING defect; a failed check is fixed once and checked once more, and a second failure ends the loop: its counted defects are written as `residuals:` lines of the gate record (`[<class>] <title> (fix check <sha>)`) for accept to disposition, the check is then closed, and nothing runs a third time. A second failure's counted defects are appended to the gate record's `residuals:` lines and dispositioned under step 1b before the T2 write in step 2.
2. **Update T2** (process authority) — set `status: "accepted"`, `accepted_date: "YYYY-MM-DD"`.
3. **Flip the file frontmatter + README via the CLI (do NOT hand-edit):**
   ```bash
   nx rdr set-status {id} accepted
   ```
   This is the code-enforced flip. It rewrites the RDR file `status: draft -> accepted`, adds `accepted_date`, and updates the README index-row status cell in one tested action. Hand-editing frontmatter is the source of ledger drift (T2 advanced, file left at `draft`); always use the command so T2 and the file cannot diverge.
4. **Update reviewed-by** — set to `self` if empty (frontmatter edit; the CLI does not touch this field).
5. **Stage files** — `git add` the RDR file and `{rdr_dir}/README.md`.
7. **Planning handoff** (default: yes) — Auto-detect complexity:
   - Scan for any plan section (Implementation Plan, Approach, Steps, etc.)
   - Count step-like subheadings (Phase, Step, Stage, Part, or numbered ###)
   - If 2+ steps → mandatory; otherwise → default yes (opt-out, not opt-in)
   - Ask: "Invoke strategic planner to build execution beads? (y/n) [default: yes]"
   - **If no:** Continue — no beads created
   - **If yes — execute the full chain (3 sequential dispatches + catalog enrichment, orchestrated by this skill):**
     1. Write T1 scratch entry tagged `rdr-planning-context`: mcp__nexus__scratch(action="put", content="RDR {id}: planning context for {title}. RDR file: {rdr_file}", tags="rdr-planning-context,rdr-{id}"
     2. **Dispatch strategic-planner** (`spawn_agent`) — create phased plan with beads. **Wait for completion.** The dispatch brief includes the prose register (`<RDR dir>/REGISTER.md`, fallback `${PLUGIN_ROOT}/resources/rdr/REGISTER.md`): the plan is read by the people who execute it; each step says one thing; no step needs interpreting.
     3. **Call `mcp__nexus__nx_plan_audit`** — audit the plan against codebase. T1 scratch has rdr-planning-context tag.
     4. **Call `mcp__nexus__nx_enrich_beads`** once for each implementation bead (not the epic, phase containers, review beads or decision beads), with the bead's title and description as `bead_description` and its audit findings as `context`. The tool returns text and writes nothing. If the text is empty, report that bead as not enriched and go on. Otherwise write the text unchanged with the Write tool to a file and run `bd update <id> --append-notes "$(cat <file>)"`. Never use `--description` or `--body-file`: both replace the description. Then set `epic_bead:` in the RDR's T2 record (`{repo}_rdr`, title `{id}`) to the epic's id.
     5. **Catalog links** (if catalog initialized): Search for related RDRs and create `relates` links:
        - `mcp__nexus_catalog__search(query="<rdr-title-keywords>", content_type="rdr")`
        - For each result that is NOT this RDR: `mcp__nexus_catalog__link(from_tumbler="<this-rdr-title>", to_tumbler="<related-rdr-tumbler>", link_type="relates", created_by="rdr-accept")`
        - Skip silently if catalog not initialized or RDR not yet indexed.
     6. Report chain completion to user.
   - **Important:** The strategic-planner dispatch is sequential. The MCP tool calls (nx_plan_audit, nx_enrich_beads) follow immediately after — no agent-to-agent relay needed.

## Agent Invocation

Steps 1-6 execute directly — no agent delegation. Step 7 (planning handoff) uses one agent dispatch and two MCP tool calls **sequentially**:
1. `strategic-planner` (`spawn_agent`) — creates plan and beads
2. `mcp__nexus__nx_plan_audit` — validates plan against codebase (no agent spawn)
3. `mcp__nexus__nx_enrich_beads` — enriches beads with execution context (no agent spawn)

The accept skill writes a T1 scratch entry tagged `rdr-planning-context` before step 1.

**Important**: Step 2 (T2 `status: accepted` write) must complete before Step 7 (planner dispatch) to satisfy the planner guardrail (strategic-planner pre-check warns if RDR not accepted).

## Success Criteria

- [ ] T2 gate result verified as PASSED before accepting
- [ ] Every `residuals:` line in the gate record has a disposition (commit sha or bead id)
- [ ] A `DISCOVER-AT-IMPLEMENTATION` residual is dispositioned by a bead naming its Implementation Plan phase; a `BLOCKS-PLANNING` or unclassified residual carries an explicit author disposition, never a default
- [ ] Every residual dispositioned by a change to the RDR file names its `{id}-fix-check-<sha>` record, its counted BLOCKS-PLANNING defects closed or recorded as residuals; a residual dispositioned by a bead id needs none
- [ ] T2 metadata updated with status=accepted and accepted_date
- [ ] File frontmatter updated to match T2
- [ ] README index regenerated
- [ ] Files staged via git add
- [ ] Planning handoff prompt shown with correct default (phase count heuristic)
- [ ] T1 scratch entry written with rdr-planning-context tag before planner dispatch
- [ ] Strategic-planner dispatched and completed (if user accepts)
- [ ] mcp__nexus__nx_plan_audit called and result verified (if user accepts)
- [ ] mcp__nexus__nx_enrich_beads called for each implementation bead, each non-empty result appended to that bead's notes, and `epic_bead:` set in T2 (if user accepts)

## Agent-Specific PRODUCE

Outputs produced directly by this skill (Steps 1-6):

- **T2 memory**: Updated status record via memory_put tool: project="{repo}_rdr", title="NNN", tags="rdr,accepted" (omit `ttl`; permanent by omission)
- **Filesystem**: Updated RDR markdown (frontmatter `status: accepted`, `accepted_date`), regenerated `{rdr_dir}/README.md`
- **T1 scratch**: mcp__nexus__scratch(action="put", content="RDR NNN: accepted YYYY-MM-DD" for ephemeral tracking during multi-step acceptance flow
- **T1 scratch**: rdr-planning-context tag entry via scratch tool (for nx_plan_audit context)
- **Agent dispatch + MCP calls**: strategic-planner (`spawn_agent`) → `mcp__nexus__nx_plan_audit` → `mcp__nexus__nx_enrich_beads` (optional, user-confirmed, orchestrated by this skill)
