Part 1 of 3 of rdr-gate-checklist
This part ends with the line `Next: full-skill-2.md`. If this output begins with `Warning: truncated output`, or does not end with that line, it was cut: stop, and read the file again in line ranges.

---
name: rdr-gate-checklist
description: "Use when an RDR appears complete and needs finalization validation — structural, assumption, and AI critique checks"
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

# RDR Gate Skill

Optional validation for high-stakes decisions. Most RDRs don't need a formal gate — use this when the decision is expensive to reverse and you want to confront what you don't actually know before committing.

Delegates Layer 3 to the **substantive-critic** agent (medium). See [${PLUGIN_ROOT}/registry.yaml](../../registry.yaml).

## When This Skill Activates

- User says "gate this RDR", "finalization check", "is this RDR ready?"
- User invokes `$conexus:rdr-gate`
- User wants to validate an RDR before locking it as Final

## Input

- RDR ID (required) — e.g., `003`

## Path Detection

Resolve RDR directory from `.nexus.yml` `indexing.rdr_paths[0]`; default `docs/rdr`. Use the Step 0 snippet from the rdr-create skill, stored as `RDR_DIR`. All file paths below use `$RDR_DIR` in place of `docs/rdr`.

`<RDR dir>` is the absolute path of the RDR directory: `$RDR_DIR` joined to the repository root of the worktree in use.
In any brief or relay, put the absolute path itself where `<RDR dir>` stands, never the placeholder or the shell variable: a dispatched agent cannot expand either.

## Validation Layers (run in sequence)

### Layer 0 — Re-gate survivor sweep (whenever a prior gate record exists)

`nx rdr preamble rdr-gate <id>` prints a **Re-gate** block whenever the RDR
has a `{id}-gate-latest` record, PASSED or BLOCKED: the prior outcome, the
gate round number (derived from the record's `prior:` chain), the critique's
Critical and Significant lines verbatim, the diff of the RDR file since the
gated blob, and the Fix check section. The gate is keyed to the RDR file's blob,
so a rebase that leaves the text alone orphans nothing; a record with only
`commit:` is keyed to that commit, as before. Do this before anything else:

1. For every prior finding printed under "Prior findings" (the last two rounds'
   critiques; a finding absent from both, printed under "Retired from the
   sweep" instead, needs no re-check) that is not a recorded residual
   (dispositioned at accept, never a survivor to re-sweep) and not a finding of
   a PASSED gate the user chose not to fix (it stays in the critique record), sweep every site
   in its `Sites:` list (the critic emits one per finding; see the Layer 3
   brief). Where a prior critique has no `Sites:` list, grep the RDR file for
   the refuted phrasing AND the corrected one. Every occurrence must agree. A
   fact lives in the Problem Statement, Research Findings, Technical Design
   and the Implementation Plan at once; the last two paraphrase the design and
   are where survivors hide. Fix every site.
2. If a finding changed a design decision, read Implementation Plan, Test Plan,
   Day 2 Operations, Trade-offs and Proportionality in full.
3. Brief the Layer 3 critic with the swept prior findings and ask it to verify each is
   closed everywhere, then run a full-document consistency pass. Re-read related
   RDRs only if the diff touched the Relationship section; otherwise the prior
   round's P7 check stands.

A first gate has no Layer 0. A re-gate after a PASSED result has one.

### Fix check — diff-scoped verification (whenever the RDR changed since the gate)

The Re-gate block prints `Fix check: not required` when the file is unchanged.
Otherwise it prints the exact range (`git diff <gated-blob> <blob-now>`; `<commit>..HEAD -- <file>` for a commit-only record), the
fix commits, and the T2 title for the verdict. Then:

1. Dispatch `substantive-critic` with ONLY that diff and the RDR file as input.
   Brief, for every ADDED or CHANGED clause (a parenthetical or a trailing
   "and X" is its own item):
   1. Is it contradicted by any other line in this file? Cite both lines.
   2. Is it an attribution ("X created / set / owns / defines Y"), a count, or a
      universal (never / always / only / nothing / every / the one / all)? Then
      it needs an enumeration or the artifact's own text, quoted. Two sites that
      agree are not a source. The enumeration requirement applies equally to
      counts and universals in the research entry the fix cites.
   3. Does its cited source (changeset, file:line, RDR, T2 entry) contain the
      claim as stated?
   4. A `file:line` taken from a T3 search or query hit is a lead, not a
      citation: the store carries the line as of index time, and the clause
      passes only when the line was re-read from the working tree.
   5. For every identifier whose meaning, bound, or owning phase this change
      alters (a column, a caller-supplied parameter, a typed error, a
      setting, a phase or step number), list every other occurrence in the
      file, and every check, bound or rule stated over the value it
      names under any other name, and say whether each still holds.
   6. For every check, bound or rule this change adds, name the parameter,
      column or setting it constrains, and for every parameter, column or
      setting this change adds or alters, name every check, bound or rule
      that constrains it, whether or not they share a name, and a pair the previous check already named is not named again.
2. Deliverable: one row per clause, PASS or FAIL with line numbers, plus the
   standard Verdict block. Every row carries a `Class:` of exactly one of `BLOCKS-PLANNING` (an implementer executing the plan as written would build the wrong thing, or a step cannot run in the order given), `DISCOVER-AT-IMPLEMENTATION` (real, and the first test run or first hour at the keyboard surfaces it), or `OBSERVATION` (a wording, count, paraphrase or citation-form defect that changes no decision and no step; a documentation-accuracy defect is never BLOCKS-PLANNING, and an OBSERVATION is never counted and never a residual). Each dispatch reads no sibling scratch and writes no T1 or T2, and ends with the line `FIX CHECK: PASS` or `FIX CHECK: FAIL — <n> BLOCKS-PLANNING rows`.
3. Store the verdict in T2: mcp__nexus__memory_put(project="{repo}_rdr", title="{id}-fix-check-<sha>", tags="rdr,gate,fix-check") — omit `ttl` (memory_put's ttl is int|None; permanent by omission), where `<sha>` is the RDR file's blob (`git rev-parse --short=12 HEAD:<file>`) as printed by the preamble, whatever key the prior record has.
4. The fix check is three independent dispatches of the fix-check brief on the same range, never one; the caller computes the consensus and stores one verdict naming all three; a defect counts only when at least two of the three raise it, whichever lines each cites, its Class is the one at least two of the three assign, and a three-way class split reads as BLOCKS-PLANNING; a defect one critic alone raises is recorded as an observation and never fails the check; the check fails only on a counted BLOCKS-PLANNING defect; a failed check is fixed once and checked once more, and a second failure ends the loop: its counted defects are written as `residuals:` lines of the gate record (`[<class>] <title> (fix check <sha>)`) for accept to disposition, the check is then closed, and nothing runs a third time. Do not enter Layer 1 or Layer 3 with a first failure
   open. The fix check and the gate critique are never
   dispatched against the same commit in parallel: fix, then check, then
   Layer 1 and Layer 3.

Every re-gated record (one with a `prior:` chain) carries `fix_check:`: either
`{repo}_rdr/{id}-fix-check-<sha>` with the sha equal to the record's `blob:`, or
the literal `none (no change since <sha>)` when the preamble printed `Fix check:
not required`. A record with neither is a skipped fix check, not a clean one. The
preamble prints `Fix check missing`, `Fix check pointer mismatch` or `Fix check
record missing` on the next run, and accept refuses the record in all three cases.
The fix check is a precondition and never counts toward the round cap.
A gated blob that never lands (a squash, or a further edit before landing) is unreachable: the preamble says so, and the author reads the gated text from the gate record's `commit:` (possibly orphaned; the reflog or the pre-rebase branch holds it), or re-gates.

### Fixing findings

Fixes go through `$conexus:rdr-fix <id>` (the rdr-fix skill); its preamble prints the findings with their Sites, the diff range and the pre-edit research title. The rules, restated:

- After a PASSED gate, fix only the findings the user names; before round 3 the rest stay in the critique record and the next gate's Layer 0 does not re-sweep them, and from round 3 they are the gate record's residuals, dispositioned at accept.
- A fix for a Significant adds no new design; a Significant that needs design is left unfixed, stays in the critique record, and becomes a residual if the gate reaches round 3. A Critical in rounds 1 and 2, or a ship-blocker from round 3, is fixed even when its remedy is design.
- Run one fix check per fix round: batch the round's fix commits and check the whole range once, never once per commit; the re-check after a failed check is the next round's one check.
- A fix changes the fact the critic named and nothing else. New glosses,
  rationales, parentheticals and counts are a separate commit, covered by the
  round's fix check.
- Every clause a fix adds carries either a tool-produced quote from its source
  or an explicit "inferred, not read" marker.
- Write the research entry BEFORE the edit (rdr-research skill § Pre-edit
  capture): the quote or enumeration lives there first; the RDR sentence is
  derived from it.
- A universal claim (never / always / only / nothing / every / the one / all)
  or a count needs a census of the surface, not a spot read of two sites.
- At a BLOCKED gate from round 3, fix only findings marked `Ship-blocker: yes`; every other
  Critical and Significant is a residual — record it, do not fix it in this
  change; it is dispositioned at accept, never re-gated.
- A Criterion 6 readability WARN is never closed inside a fix commit.



Next: full-skill-2.md
