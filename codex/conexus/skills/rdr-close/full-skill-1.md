Part 1 of 3 of rdr-close
This part ends with the line `Next: full-skill-2.md`. If this output begins with `Warning: truncated output`, or does not end with that line, it was cut: stop, and read the file again in line ranges.

---
name: rdr-close
description: "Use when an RDR is done — close it with optional post-mortem, bead status gate, and T3 archival"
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

<!-- hard-stops -->
- Dispatch the closing critic with a fixed-shape relay: the RDR id and the standard input artifacts only, never a summary of what
  was built, what diverged or what the user intends.
- A `partial` critic verdict blocks closing as Implemented unless the user states an explicit override reason; record the override.
  If the verdict cannot be read, or the dispatch fails, ask the user whether to proceed without a critique and wait for the answer.
- Flip an RDR's status only with `nx rdr set-status`, never by hand-editing the `status:` line.
- Do not close beads automatically: the human decides which beads to close, and you do not go on until the user confirms the gate.
- Reindex only the one target file (`nx index rdr <path>`), never the whole-corpus form.
<!-- /hard-stops -->

# RDR Close Skill

Gates on open bead status before closing. Archives post-mortem directly via `mcp__nexus__store_put`. See [${PLUGIN_ROOT}/registry.yaml](../../registry.yaml).

## When This Skill Activates

- User says "close this RDR", "RDR done", "finish RDR"
- User invokes `$conexus:rdr-close`
- Implementation is complete and the RDR should be finalized

## Inputs

- **RDR ID** (required) — e.g., `003`
- **Reason** (required): Implemented | Reverted | Abandoned | Superseded

## Path Detection

Resolve RDR directory from `.nexus.yml` `indexing.rdr_paths[0]`; default `docs/rdr`. Use the Step 0 snippet from the rdr-create skill, stored as `RDR_DIR`. All file paths below use `$RDR_DIR` in place of `docs/rdr`.

## Pre-Check

1. Read T2 record: mcp__nexus__memory_get(project="{repo}_rdr", title="NNN"
2. If status is not "accepted" (or "final") and reason is "Implemented":
   - Warn: "RDR NNN status is '{current_status}' — expected 'accepted'. Close anyway?"
   - Require explicit user confirmation to proceed
3. If T2 record not found, check filesystem for the markdown file

## Flow: Implemented

### Step 1: Divergence Notes

Ask: "Did implementation diverge from the plan? If so, describe the divergences."

If diverged, carry the notes into the post-mortem (Step 2).

### Step 1.75: Automatic Critique

Dispatch `$conexus:substantive-critique <rdr-id>` via `spawn_agent` and parse the `## Verdict` block from the response. This is the authoritative gate signal (CA-1 verified n=4 for outcome-category determinism; finding-level variance is expected).

**Verdict extraction** — try in order, take the first hit:

1. **Canonical path** (preferred): find the literal line `- **outcome**:` (bullet-dash, bold "outcome", colon, space, value). The value is one of `justified`, `partial`, `not-justified`.
2. **Code-block path**: if the agent emitted the Verdict block inside a code fence, look for a line matching `outcome:\s*(\S+)` within a `## Verdict` section. Normalize the captured value case-insensitively: `FAILED`/`FAIL`/`BLOCKED`/`NOT-JUSTIFIED` → `not-justified`; `PARTIAL`/`PARTIALLY` → `partial`; `PASS`/`PASSED`/`APPROVED`/`JUSTIFIED` → `justified`.
3. **Fallback path**: if neither canonical nor code-block form is present, count `### Issue:` headers under `## Critical Issues` and `## Significant Issues`. Derive outcome mechanically: Critical > 0 → `not-justified`; Critical == 0 AND Significant > 0 → `partial`; all clear → `justified`. Surface the fallback path to the user explicitly: "The critic did not emit a canonical Verdict block. Falling back to section counting: <counts>."

All three paths give the same enum (`justified` / `partial` / `not-justified`), branched on below.

**Relay framing** (load-bearing, do not vary): the dispatch relay MUST be fixed-shape and minimal. Pass only `{rdr_id}` and the standard input artifacts (T2 RDR record, catalog entry, RDR markdown file). NEVER pass session-generated summaries of what was built, what diverged, or what the user intends. Rationalization bias is the exact failure mode this isolation prevents.

```markdown
## Relay: substantive-critic

**Task**: Critique RDR {rdr_id} against its Problem Statement for silent scope reduction, retcon, or unjustified-implemented closure.
**Bead**: none

### Input Artifacts
- nx memory: {repo}_rdr/{rdr_id} (status, research records, planning chain)
- Files: docs/rdr/rdr-{rdr_id}-*.md
- Catalog: mcp__nexus_catalog__search query "RDR-{rdr_id}"

### Deliverable
Critique report with canonical `## Verdict` block (outcome, confidence, critical_count, significant_count, summary).

### Quality Criteria
- [ ] Verdict block uses 5-field canonical format
- [ ] Findings grounded in RDR text (file:line references)
- [ ] No session context consumed beyond the listed input artifacts
```

Branch on `Verdict.outcome`:

**A. `justified`** → surface the one-line summary to the user and continue to Step 2. No constraint on `close_reason`.

**B. `partial`** → surface all Critical and Significant findings to the user verbatim. Block closing as Implemented unless the user states an explicit override reason. If there is none, prompt the user: "The critic found significant issues. Address them and re-run, or give an override reason to close anyway with an audit trail." Do not proceed until the user either resolves findings (recursive loop) or gives the override. When the user gives one, ask which kind it is (Step E records it): `fixed-not-rerun` (every finding was fixed and the critic was not run again; the usual case, and re-running the critic is the better answer), `accepted-gap` (the user accepts a known gap), or `critic-wrong` (a finding is a false positive).

**C. `not-justified`** → surface ALL Critical findings verbatim. Block closing as Implemented unless the user states an explicit override reason. `close_reason: reverted` and `close_reason: partial` are legitimate non-override paths on `not-justified` — a user who genuinely wants to acknowledge failure with `reverted` should be able to do so without an override. User's options: (1) address findings and re-run with reason Implemented (recursive refinement loop), (2) re-run with reason Reverted or Partial (honest failure-acknowledgment, no override needed), or (3) give a substantive override reason to close as Implemented despite the Critical findings. A one-word reason (e.g., "wontfix") is insufficient — prompt the user to expand it before accepting. Only `close_reason: implemented` requires the override.

**D. Verdict extraction failure** → reached only when all three extraction paths fail (e.g. the critic response is empty or wholly unparseable). Surface explicitly to the user: "Critic response could not be parsed at all. Proceed without critique? (y/N)". Do not silently block; do not silently proceed.

**E. Override audit entry** (runs whenever the user overrides the critic to close as Implemented):

```
mcp__nexus__memory_put(
    project="{repo}_rdr",
    title="{rdr_id}-close-override-{YYYY-MM-DD}",
    content="critic_verdict: {outcome}\nkind: {kind}\nuser_reason: {override_reason}\nfinal_close_reason: {close_reason}\ntimestamp: {ISO8601}\nrdr_id: {rdr_id}",
    tags="rdr,close-override,rdr-{rdr_id}"
    # omit ttl (memory_put's ttl is int|None; permanent by omission, not the string "permanent")
)
```

`{kind}` is `fixed-not-rerun`, `accepted-gap` or `critic-wrong`; a record with no `kind:` counts as `unclassified`. The audit preamble (`nx rdr preamble rdr-audit`) reports each kind separately. Only `accepted-gap` and `critic-wrong` count as real overrides: above 20% of closes in a 30-day window the preamble flags the critic prompt for tuning. Nothing in this step changes with that flag.

**Scenario 4 — timeout or transport failure**: if `spawn_agent` dispatch fails, times out (>5 minutes without response), or returns an unparseable response (not just a missing Verdict block, but genuinely malformed output), ask: "Critic dispatch failed. Proceed without critique? (y/N)". Never block or proceed silently; the user chooses.

### Step 2: Create Post-Mortem

Prose register: the post-mortem's reader is the next person about to make the same mistake (see `$RDR_DIR/REGISTER.md`, falling back to `${PLUGIN_ROOT}/resources/rdr/REGISTER.md`). Before finishing it, apply the register's closing check: list undefined terms and define or cut them. Clear, simple, concise.

Create `$RDR_DIR/post-mortem/NNN-kebab-title.md` from the post-mortem template. Populate:

- **RDR Summary**: Extract from the RDR's Problem Statement (or Problem) section
- **Implementation Status**: "Implemented"
- **What Diverged**: User's divergence notes
- **Drift Classification**: Prompt user to classify each divergence into categories:
  - Unvalidated assumption
  - Framework API detail
  - Missing failure mode
  - Missing Day 2 operation
  - Deferred critical constraint
  - Over-specified code
  - Under-specified architecture
  - Scope underestimation
  - Internal contradiction
  - Missing cross-cutting concern

### Step 3: Bead Status Gate

If T2 record has an `epic_bead` field (set during accept-time planning):
1. Read epic bead ID from T2: mcp__nexus__memory_get(project="{repo}_rdr", title="NNN"
2. Run `bd show <epic-id>` to get child bead statuses
3. Display bead status table to user:
   - Bead ID, title, status (open/in_progress/closed)
   - Highlight any unclosed beads
4. Do NOT automatically mark beads complete — the human decides which beads to close.

If T2 record has no `epic_bead` field (user skipped planning at accept time):
- Run `bd list --status=open` and `bd list --status=in_progress` and check the output for beads that name this RDR.

**HARD GATE — if ANY open or in-progress beads exist:**
- Display the open beads to the user
- Ask explicitly: "These beads are still open. Close this RDR anyway?"
- **Do NOT proceed until the user confirms.** This is not advisory — it is a gate.
- If the user says no, stop and let them resolve the beads first.



Next: full-skill-2.md
