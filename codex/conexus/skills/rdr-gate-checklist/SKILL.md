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

### Layer 1 — Structural Validation (no AI)

Read the RDR markdown file. Check that these sections are present AND non-empty (not just the heading with placeholder text):

- Problem / Problem Statement
- Context (with Background and Technical Environment subsections)
- Research Findings (with Investigation and Key Discoveries subsections)
- Proposed Solution / Proposed Design / Decision (with Approach and Technical Design subsections)
- Alternatives Considered (at least one alternative with Pros/Cons/Rejection reason)
- Trade-offs (with Consequences and Risks subsections)
- Implementation Plan / Approach / Steps / Phases (with at least one numbered Phase/Step/Stage)
- Finalization Gate / Success Criteria (must have written responses, not just template placeholders)

**Heading matching**: RDRs use varied heading names. Match any of the variants listed above (separated by `/`). If none of the variants match, report the section as missing — do NOT silently skip it.

**Gap-structure sub-check (post-65 RDRs only)**: the `## Problem Statement` (or `## Problem`) section must contain one or more `#### Gap N: <title>` headings (regex `^#{3,5} Gap \d+:`). The command preamble script emits a BLOCKED outcome automatically when this check fails — the gate skill should not attempt to run Layers 2 or 3 after that block. Legacy RDRs with `id < 65` are grandfathered and skip the gap check. Use `$conexus:rdr-gate <id> --skip-gaps` to override for the rare RDR where the structure does not fit; the override is recorded in the gate audit trail.

**If any section is missing or contains only placeholder text** (e.g., `[What is the specific challenge]`):
- Report which sections are incomplete
- STOP — do not proceed to Layer 2 or 3
- Status remains Draft

### Layer 2 — Assumption Audit (computed by the preamble, no AI)

The preamble's `### T2 Research Findings` section IS Layer 2: it counts the
RDR's `NNN-research-*` records by classification and by verification method
and names every high-risk one (assumed, with no evidence beyond documents).
Read it there; do not recount by hand.

A line reading `Layer 2 VACUOUS` means the RDR has no research records, so
the audit examined nothing and did not pass. Either record findings
(the `rdr-research` skill's `add`: the `research_add` procedure, read back, `memory_put`)
or write `research: none (<why>)` into the gate record so the vacuity is a
decision on record, then continue.

If assumed findings remain:
- Ask: "Proceed with 2 unverified assumptions? (recorded as acknowledged)"
- If yes: update T2 records with `acknowledged: true`
- If no: STOP — user should verify or remove assumptions first

### Layer 3 — AI Critique (substantive-critic agent)

The critique itself follows the prose register, `$RDR_DIR/REGISTER.md`, falling back to `${PLUGIN_ROOT}/resources/rdr/REGISTER.md` (clear, simple, concise; addressed to the author, not the machine).
Criterion 6 below states everything the critic needs, so the brief does not send the critic to that file; if a brief names it, write `<RDR dir>/REGISTER.md`. Include this question in the critic's brief as criterion 6, WARN-CLASS ONLY (a readability miss never fails or blocks the gate): could a smart reader who does not know this project's jargon follow the problem and the decision from this RDR alone? The useful answer is a list: each undefined term, each sentence assuming tribal knowledge. Jargon is fine when defined on first use.

Before dispatch, seed link-context so the gate critique auto-links to the RDR:
```
mcp__nexus__scratch(action="put", content='{"targets": [{"tumbler": "<rdr-tumbler>", "link_type": "relates"}], "source_agent": "rdr-gate"}', tags="link-context")
```

Dispatch the `substantive-critic` agent: call `spawn_agent` with `fork_turns` set to `"none"` (the default forks your whole conversation and ends independence), a unique `task_name` (lowercase letters, digits and underscores only; a finished child keeps its name, so each dispatch needs its own) that begins `substantive_critic_` and ends with the round number, `substantive_critic_r1` for the first dispatch and `substantive_critic_r2` for a confirmation pass (never reuse a name), `reasoning_effort` set to `high` when the tool lists that property (the role's effort; the profile leaves it to this call; a `spawn_agent` that does not list it keeps the child on your effort, so omit it there), and a `message` as follows. Build the brief with `nx codex review-brief --role substantive-critic --worktree <the checkout under review> --task <task> --ship-when <acceptance> [--pin <uncommitted file>]... [--committed-only]` (it names the worktree, the full revision and a digest of each pinned file, it refuses a tree with uncommitted changes you did not pin unless you pass `--committed-only` for a review of the committed tree alone, and the child checks all of it before it reviews; a tracked file you deleted is pinned with `--pin` as DELETED). The reviewers may share the worktree, so leave nothing in it while they run. When you dispatch both reviewers, pass what has come back to `nx codex review-collect --revision <the full revision the brief names> --child <task_name> --child <task_name> --sent <task_name>...` with every final message on standard input, each after a header line `=== verdict <task_name> ===` (`=== failed <task_name> ===` for a child that closed or errored with no verdict). Name with `--sent` each child whose message you pipe in, and no other: the command refuses input whose headers are not exactly those children, because a child's own text may contain a line that imitates another child's header. Pipe it with `printf %s '<text>' | nx codex review-collect ...` (write each `'` inside the text as `'\''`; use no here document, because a read-only parent's shell cannot create the temporary file it needs). It writes no file, so it runs in a read-only parent; call it again with all the messages known each time. Act on the first word it prints: HOLD (a target mismatch, or a verdict without the exact `TARGET_OK` line review-check prints for that revision: dispatch a new reviewer for that child only, resend the sibling's verdict, and call again with the new reviewer named in `--child` and `--sent` in place of the ended one), FAILED (no verdict, or no `## Verdict` block), WAIT (call `wait_agent` again) or DONE. Hold on every verdict until it prints DONE. A `substantive-critic` reviewer writes no record to Nexus (it returns one in its final message), so once you accept its verdict you store the record yourself, as you: build it from that message's `## Gate record` section with `mcp__nexus__procedure_run(name="gate_record", args={...})` (the section's `kind`, `bead`, `sha`, `outcome` and `round`, its record text as `body`, `rdr` when the bead serves one, and `role` set to `substantive-critic`, which keeps the two reviewers' round-2 records under different titles), then write it with `mcp__nexus__memory_put` passing the returned `project`, `title`, `tags` and `content` unchanged and no `ttl`. When a reviewer's final message has no `## Gate record` section, build the record from that reviewer's Verdict and findings, still passing `role`. When `spawn_agent` lists the `nexus-substantive-critic` agent type (the profile is installed with `nx codex install-agents`; the tool says to omit `agent_type` unless asked, and this is the ask), pass `agent_type` set to `nexus-substantive-critic`: the profile is already the child's whole role, so the message carries the brief alone and does not name a role skill. When `spawn_agent` does not list it, omit `agent_type` and have the message tell the child to open and follow the `conexus:substantive-critic` role skill (Codex reads no `$skill` mention in a spawn message, so name the skill, give the path of that skill's SKILL.md from your own skill list, and have the child read it), then carry the brief. Either way the message states the role's tool restrictions as text (the child has all your tools; read-only: change no file and make no Nexus write, because your parent stores every record; do not call the Serena tools (`mcp__serena__*`)), then call `wait_agent`: it sleeps until a message arrives or its timeout passes and returns no content, because the child's final answer comes to you as a message (if it woke without one, call it again). The relay is:

```markdown
## Relay: substantive-critic

**Task**: Critique RDR NNN for internal consistency, missing failure modes, scope creep, and proportionality.
**Bead**: none

### Input Artifacts
- nx store: none
- nx memory: {repo}_rdr/NNN (status and research records)
- Files: docs/rdr/NNN-*.md

### Deliverable
Structured critique with pass/warn/fail per finalization gate criterion:
1. Contradiction Check — pass/warn/fail
2. Assumption Verification — pass/warn/fail
3. Scope Verification — pass/warn/fail
4. Cross-Cutting Concerns — pass/warn/fail
5. Proportionality — pass/warn/fail
6. Register Readability — pass/warn ONLY (never fail, never blocks): could a smart reader who does not know this project's jargon follow the problem and the decision from this RDR alone? List each undefined term and each sentence assuming tribal knowledge; jargon is fine when defined on first use. A warn here is guidance to the author, not a gate outcome. A term listed here never appears as a Critical or Significant.

Gate round: N (from the preamble). Ship-blocker for an RDR gate: "yes" iff an implementer executing the plan as written would build the wrong thing, or the decision rests on a refuted assumption. A documentation-accuracy defect (wrong attribution, wrong citation, a wrong count that changes no decision) is never a ship-blocker.

Every Critical and Significant carries a `Sites:` line listing every file:line where the fact lives, so the author sweeps an enumerated set rather than a remembered phrase.

Every Critical and Significant also carries a `Class:` line, `BLOCKS-PLANNING` or `DISCOVER-AT-IMPLEMENTATION` (the substantive-critic agent's Output Format states which). `Ship-blocker: yes` implies `Class: BLOCKS-PLANNING`; a finding carrying both `Ship-blocker: yes` and `Class: DISCOVER-AT-IMPLEMENTATION` is a contradiction the verdict tool refuses to compute an outcome on.

### Quality Criteria
- [ ] Every fail has a specific section reference and fix suggestion
- [ ] Every Critical and Significant has a Sites: list
- [ ] Warns are actionable but non-blocking
- [ ] Prior RDR search attempted (may return empty on cold-start)
```

**Prior-art search** (within the agent): Use catalog if available, fall back to raw search:
- First, try catalog (structured metadata): `mcp__nexus_catalog__search(query="relevant terms from problem statement", content_type="rdr")`
  - If results found, use `mcp__nexus_catalog__links(tumbler="<result>", direction="both")` to discover related RDRs in the graph
- If catalog empty or not initialized, fall back to T3 semantic search:
  - Use `collection_list` to enumerate collections and keep the `rdr__` ones (an rdr collection renders as `rdr__<owner>__<embedding_model>__v1`), or pass `corpus="rdr"` to `search` to fan out across all of them
  - mcp__nexus__search(query="relevant query terms from RDR problem statement", corpus="{each_collection}", limit=5
If no collections found: "No prior RDRs indexed. Cross-project prior-art search will improve as RDRs are indexed and closed."

### Gate Aggregation

After storing the critique, run `nx rdr preamble rdr-verdict -- <id> <critique-title>`
and write the gate record it prints, field for field. Never compute the outcome
by hand. When the round opens to review a design change the user ruled (the ruling
changed the design; this is not a fix to findings and not your own decision),
add `--ruling <ref>`, the ruling's bead or T2 record: `nx rdr preamble rdr-verdict
-- <id> <critique-title> --ruling <ref>`. The printed record then carries
`ruling: <ref>`, the round is round 1 and the cap restarts, the next round's
`prior:` entry keeps the mark (`ruling <ref>`), and `nx rdr preamble rdr-audit`
lists the round apart from any cap overrun. The rules it applies (stated here in full; the nexus wheel's `review-rounds.toml` table, contract `rdr-gate`, holds them):

- Rounds 1 and 2: BLOCKED iff `critical_count > 0`. Significants never block.
- Round 3 onward: BLOCKED iff `ship_blockers > 0`. Every other Critical and
  Significant is a residual: the gate writes `outcome: PASSED` with one
  `residuals:` line per finding in the gate record, appends the one printed
  Revision History line (date, round, outcome, counts, ship-blockers, the
  commit and the critique's T2 record title — nothing else) to Revision History,
  and accept dispositions each residual from the gate record (rdr-accept
  skill). `residuals:` is a union across rounds, not just this round's own critique:
  a residual absent from a later round's critique (Layer 0 tells the critic
  not to re-raise it) is carried forward from the prior gate record into
  this one rather than dropped, marked `(carried from round <N>)` and keeping
  its own class.
- A Verdict with no `ship_blockers` line is read as `ship_blockers = critical_count`
  (the conservative default of `nexus.plans.audit_rounds`); never as zero.
- Classification governs disposition, not blocking: `ship_blockers` stays the
  sole blocking field. Every `residuals:` line records its finding's class
  (`[BLOCKS-PLANNING] <title>` or `[DISCOVER-AT-IMPLEMENTATION] <title>`); an
  unclassified finding is recorded under the conservative BLOCKS-PLANNING
  default and needs an explicit human disposition at accept — it never
  changes what blocks. `Ship-blocker: yes` together with
  `Class: DISCOVER-AT-IMPLEMENTATION` on the same finding is a contradiction:
  the verdict tool refuses to compute an outcome and names the finding and
  both values.
- Criterion 6 output is never a finding and never counted.
- Do not use "Conditional Accept" or other ad-hoc outcomes; the outcome is always exactly PASSED or BLOCKED.
- Warns only, or all pass → PASSED. Status remains Draft.

**Important**: The AI critique *supplements* but does not *replace* the author completing the Finalization Gate section with written responses. The gate should verify that the Finalization Gate section contains substantive written responses, not just "N/A" or placeholder text.

### On Pass

1. Store the critique in T2 FIRST, under the exact title the preamble printed (`Write this round's critique as ...`, the shape `{id}-gate-critique-{date}-r{N}` with N the round): mcp__nexus__memory_put(content="{critique}", project="{repo}_rdr", title="{id}-gate-critique-{date}-r{N}", tags="rdr,gate,critique") — omit `ttl` (memory_put's ttl is int|None; permanent by omission). The round in the title is what keeps two rounds on one day from upserting over each other. `{repo}_rdr` is the only home a gate critique has: the critic agent may also write its report under T2 project `{repo}`, and nothing reads it there; the copy under this title is the record. A T3 copy (collection="<subject>", title="gate-rdr-NNN-{date}") is optional and never the only copy.
2. Write gate result to T2: mcp__nexus__memory_put(content="outcome: PASSED\ndate: YYYY-MM-DD\ncritical_count: 0\nsignificant_count: N\nobservation_count: N\nship_blockers: 0\nsummary: One-sentence summary\ncritique: {repo}_rdr/{id}-gate-critique-{date}-r{N}\nblob: <git rev-parse --short=12 HEAD:<rdr file>>\ncommit: <git log -1 --format=%h -- <rdr file>>\nfix_check: <{repo}_rdr/{id}-fix-check-<sha>, sha equal to blob:, or 'none (no change since <sha>)'; mandatory on every re-gate>\nruling: <only when the round reviews a design change the user ruled; the ruling's bead or T2 record; `rdr-verdict --ruling <ref>` prints it>\nresiduals: <one line per residual finding, round 3+, each `  - [<class>] <title>`, or `  - [<class>] <title> (carried from round <N>)` when it is carried forward from the prior record>\nprior: [<the previous round's own critique record id, never the latest record's id>] (<OUTCOME> <nC> <nS>), <the previous record's own prior chain>", project="{repo}_rdr", title="{id}-gate-latest", tags="rdr,gate") — omit `ttl` (memory_put's ttl is int|None; permanent by omission). `critique:`, `blob:`, `commit:` and `prior:` are what the re-gate block reads; `fix_check:` must equal `blob:` (or `commit:` for a record written before the blob field). `nx rdr preamble rdr-verdict` computes and prints this whole block, `prior:` included — copy it verbatim rather than retyping the chain by hand. Commit the RDR file first: with uncommitted edits it leaves `blob:` unfilled and says so.
3. Append the one printed Revision History line to the RDR's Revision History
   section — never the findings themselves; those live only in the two T2
   records written in steps 1 and 2.
4. Print: `> Run '$conexus:rdr-accept <id>' to accept this RDR.`

Status remains **Draft** until the author explicitly accepts via `$conexus:rdr-accept`.

### On Fail

1. Store the critique in T2 first (same title scheme as On Pass), then write the gate result (same format, `outcome: "BLOCKED"`, with `critique:`, `blob:` and `commit:`). The next `nx rdr preamble rdr-gate` run turns these two fields into the Layer 0 block.
2. T3 copy optional (collection="<subject>", title="gate-rdr-NNN-{date}", tags="rdr,gate,critique,blocked")
3. Display the critique with specific sections to address
4. Status remains Draft

## Relay Template (Use This Format)

When dispatching the substantive-critic agent via `spawn_agent` for Layer 3 critique, use this exact structure:

```markdown
## Relay: substantive-critic

**Task**: Critique RDR NNN for internal consistency, missing failure modes, scope creep, and proportionality.
**Bead**: [ID] (status: [status]) or 'none'

### Input Artifacts
- nx store: [prior RDR collections or "none"]
- nx memory: {repo}_rdr/NNN (status and research records)
- nx scratch: [scratch IDs from Layer 1/2 or "none"]
- Files: docs/rdr/NNN-*.md

### Deliverable
Structured critique with pass/warn/fail per finalization gate criterion:
1. Contradiction Check
2. Assumption Verification
3. Scope Verification
4. Cross-Cutting Concerns
5. Proportionality
6. Register Readability (pass/warn ONLY — never fail, never blocks; list undefined terms and tribal-knowledge sentences; jargon is fine when defined on first use)

### Quality Criteria
- [ ] Every fail has a specific section reference and fix suggestion
- [ ] Warns are actionable but non-blocking
- [ ] Prior RDR search attempted (may return empty on cold-start)
```

**Required**: All fields must be present. Agent will validate relay before starting.

For additional optional fields, see [${PLUGIN_ROOT}/resources/agent-shared/RELAY_TEMPLATE.md](../../resources/agent-shared/RELAY_TEMPLATE.md).

## Success Criteria

- [ ] RDR directory resolved from `.nexus.yml` `indexing.rdr_paths[0]` (default `docs/rdr`)
- [ ] Layer 1 structural validation completed (all required sections present and non-empty)
- [ ] Layer 2 assumption audit completed (findings counted by classification and method)
- [ ] High-risk items flagged (classification=assumed AND verification_method=docs_only)
- [ ] Layer 3 AI critique dispatched and results aggregated
- [ ] Fix check run on the diff since the gate, verdict stored as `{id}-fix-check-<sha>`, before Layer 1
- [ ] Gate outcome computed by `nx rdr preamble rdr-verdict -- <id> <critique-title>`, never by hand
- [ ] Gate result written to T2 as `{id}-gate-latest` (both pass and fail), with `prior:` chain, `fix_check:` and `residuals:`
- [ ] On pass: the one printed Revision History line appended to Revision History, accept prompt displayed
- [ ] On fail: specific sections to address displayed to user

## Agent-Specific PRODUCE

The substantive-critic agent writes nothing to Nexus in Codex; it returns these in its final message and you, its parent, store them as yourself (Layer 3):

- **T2 memory**: the critique itself via memory_put tool: project="{repo}_rdr", title="{id}-gate-critique-{date}-r{N}", tags="rdr,gate,critique" (the preamble reads this on a re-gate); T3 copy optional
- **T2 memory**: Gate result record via memory_put tool: project="{repo}_rdr", title="{id}-gate-latest", tags="rdr,gate" (outcome: PASSED or BLOCKED; omit `ttl` — permanent by omission)
- **T1 scratch**: Layer 1/2 validation notes via scratch tool: action="put", content="Gate RDR NNN: Layer 1 structural check", tags="rdr,gate" (promoted to T2 on completion)

**Session Scratch (T1)**: Use scratch tool for ephemeral notes during multi-layer validation. Flagged items auto-promote to T2 at session end.

## Known Limitations

**T2 retrieval is O(N):** Layer 2's memory_get tool with project="{repo}_rdr", title="" returns all records. Client-side filtering by title pattern (`NNN-research-*`) is required. Validate that parsed records have `rdr_id` and `seq` fields before using them.
