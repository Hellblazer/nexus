Part 1 of 1 of rdr-fix-checklist
This part ends with the line `End of skill rdr-fix-checklist`. If this output begins with `Warning: truncated output`, or does not end with that line, it was cut: stop, and read the file again in line ranges.

---
name: rdr-fix-checklist
description: "Use when a gated RDR has findings to fix — prints the findings with their sites, the diff since the gate, the pre-edit research title, and the fix rules"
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

# RDR Fix Skill

The fix step of the RDR lifecycle: between a gate critique and the next gate. Delegates the diff-scoped fix check to the **substantive-critic** agent. See [${PLUGIN_ROOT}/registry.yaml](../../registry.yaml).

## When This Skill Activates

- User says "fix the gate findings", "address the critique", "fix RDR NNN"
- User invokes `$conexus:rdr-fix`
- A gate returned findings and the author is about to edit the RDR

## Input

- RDR ID (required) — e.g., `204`

## Path Detection

Resolve RDR directory from `.nexus.yml` `indexing.rdr_paths[0]`; default `docs/rdr`. Use the Step 0 snippet from the rdr-create skill, stored as `RDR_DIR`.

`<RDR dir>` is the absolute path of the RDR directory: `$RDR_DIR` joined to the repository root of the worktree in use.
In any brief or relay, put the absolute path itself where `<RDR dir>` stands, never the placeholder or the shell variable: a dispatched agent cannot expand either.

Prose register: `$RDR_DIR/REGISTER.md`, falling back to `${PLUGIN_ROOT}/resources/rdr/REGISTER.md` if the repo copy is not there yet.

## Behavior

1. Run `nx rdr preamble rdr-fix -- <id>`. It prints the latest gate's outcome and round, every Critical and Significant with its `Sites:` list, the diff range and fix commits since the gate, whether a fix-check record exists for the file's current blob, the research title the pre-edit entry will get, and the rules below.
2. No gate record: stop; findings from a review go through `$conexus:rdr-research add <id>`. Past the gate (status not draft/open): stop; post-accept edits are not gate fixes.
3. For each finding, before the edit: read the source and quote it with a tool (`sed -n`, `grep -n`, a T2 read); record the research entry with the `rdr-research` skill's `add` (the `research_add` procedure, read back, `memory_put`). A file:line from a T3 search hit is a lead, not a citation; re-read it from the working tree.
4. Edit every site in the finding's `Sites:` list; where a finding has none, grep the RDR for the refuted phrasing AND the corrected one. A fact lives in Problem Statement, Research Findings, Technical Design and the Implementation Plan at once.
5. Commit by explicit path. After the round's last fix commit, run `nx rdr preamble rdr-gate -- <id>`; it prints the Fix check section (range, fix commits, T2 title `{id}-fix-check-<blob>`). For every identifier whose meaning, bound, or owning phase this change alters (a column, a caller-supplied parameter, a typed error, a setting, a phase or step number), list every other occurrence in the file, and every check, bound or rule stated over the value it names under any other name, and say whether each still holds. For every check, bound or rule this change adds, name the parameter, column or setting it constrains, and for every parameter, column or setting this change adds or alters, name every check, bound or rule that constrains it, whether or not they share a name, and a pair the previous check already named is not named again. Dispatch the fix check (relay below) and store the consensus verdict under that title. The fix check is three independent dispatches of the fix-check brief on the same range, never one; the caller computes the consensus and stores one verdict naming all three; a defect counts only when at least two of the three raise it, whichever lines each cites, its Class is the one at least two of the three assign, and a three-way class split reads as BLOCKS-PLANNING; a defect one critic alone raises is recorded as an observation and never fails the check; the check fails only on a counted BLOCKS-PLANNING defect; a failed check is fixed once and checked once more, and a second failure ends the loop: its counted defects are written as `residuals:` lines of the gate record (`[<class>] <title> (fix check <sha>)`) for accept to disposition, the check is then closed, and nothing runs a third time. The fix check and the gate critique are never dispatched against the same commit in parallel: fix, then check, then Layer 1 and Layer 3.
6. Do not run the gate. The user drives lifecycle transitions.

## Rules

- After a PASSED gate, fix only the findings the user names; before round 3 the rest stay in the critique record and the next gate's Layer 0 does not re-sweep them, and from round 3 they are the gate record's residuals, dispositioned at accept.
- A fix for a Significant adds no new design; a Significant that needs design is left unfixed, stays in the critique record, and becomes a residual if the gate reaches round 3. A Critical in rounds 1 and 2, or a ship-blocker from round 3, is fixed even when its remedy is design.
- Run one fix check per fix round: batch the round's fix commits and check the whole range once, never once per commit; the re-check after a failed check is the next round's one check.
- A fix changes the fact the critic named and nothing else. A gloss, rationale, parenthetical or count is a separate commit, covered by the round's fix check.
- Every clause a fix adds carries a tool-produced quote from its source or the marker "inferred, not read".
- A count or a universal (never / always / only / nothing / every / the one / all) needs a census of the whole surface, captured in the research entry as an enumeration; two sites that agree are not a source.
- The research entry is written before the edit; its `commits:` field is filled after the commit exists.
- At a BLOCKED gate from round 3, the fix closes only findings marked `Ship-blocker: yes`; every other Critical and Significant is a residual, recorded and dispositioned at accept — never re-gated for this change.
- A Criterion 6 readability WARN is never closed inside a fix commit.
- For every identifier whose meaning, bound, or owning phase this change alters (a column, a caller-supplied parameter, a typed error, a setting, a phase or step number), list every other occurrence in the file, and every check, bound or rule stated over the value it names under any other name, and say whether each still holds.
- For every check, bound or rule this change adds, name the parameter, column or setting it constrains, and for every parameter, column or setting this change adds or alters, name every check, bound or rule that constrains it, whether or not they share a name, and a pair the previous check already named is not named again.
- The fix check and the gate critique are never dispatched against the same commit in parallel: fix, then check, then Layer 1 and Layer 3.
- The fix check is three independent dispatches of the fix-check brief on the same range, never one; the caller computes the consensus and stores one verdict naming all three; a defect counts only when at least two of the three raise it, whichever lines each cites, its Class is the one at least two of the three assign, and a three-way class split reads as BLOCKS-PLANNING; a defect one critic alone raises is recorded as an observation and never fails the check; the check fails only on a counted BLOCKS-PLANNING defect; a failed check is fixed once and checked once more, and a second failure ends the loop: its counted defects are written as `residuals:` lines of the gate record (`[<class>] <title> (fix check <sha>)`) for accept to disposition, the check is then closed, and nothing runs a third time.

## Relay Template (Use This Format)

```markdown
## Relay: substantive-critic

**Task**: Fix check for RDR NNN: verify ONLY the diff `git diff <gated>..HEAD -- <RDR dir>/NNN-*.md` against its sources and the rest of the file.
**Bead**: none

### Input Artifacts
- nx store: none
- nx memory: {repo}_rdr/NNN-research-* (the pre-edit entries the fix cites)
- Files: <RDR dir>/NNN-*.md and the diff range above

### Deliverable
One row per ADDED or CHANGED clause, PASS or FAIL with line numbers: (1) contradicted by any other line in this file; (2) an attribution, count or universal without an enumeration or quoted source, in the diff or in the research entry it cites; (3) a cited source that does not carry the claim as stated; (4) A `file:line` taken from a T3 search or query hit is a lead, not a citation: the store carries the line as of index time, and the clause passes only when the line was re-read from the working tree; (5) For every identifier whose meaning, bound, or owning phase this change alters (a column, a caller-supplied parameter, a typed error, a setting, a phase or step number), list every other occurrence in the file, and every check, bound or rule stated over the value it names under any other name, and say whether each still holds; (6) For every check, bound or rule this change adds, name the parameter, column or setting it constrains, and for every parameter, column or setting this change adds or alters, name every check, bound or rule that constrains it, whether or not they share a name, and a pair the previous check already named is not named again. Every row carries a `Class:` of exactly one of `BLOCKS-PLANNING` (an implementer executing the plan as written would build the wrong thing, or a step cannot run in the order given), `DISCOVER-AT-IMPLEMENTATION` (real, and the first test run or first hour at the keyboard surfaces it), or `OBSERVATION` (a wording, count, paraphrase or citation-form defect that changes no decision and no step; a documentation-accuracy defect is never BLOCKS-PLANNING, and an OBSERVATION is never counted and never a residual). Each dispatch reads no sibling scratch and writes no T1 or T2, and ends with the line `FIX CHECK: PASS` or `FIX CHECK: FAIL — <n> BLOCKS-PLANNING rows`. Standard Verdict block.

### Quality Criteria
- [ ] Every FAIL cites both lines or the source read
- [ ] Verdict block present
```

**Required**: All fields must be present. Agent will validate relay before starting.

## Success Criteria

- [ ] Preamble run; findings and Sites lists read
- [ ] Research entry recorded before each edit, with a quote or enumeration
- [ ] Every site of each finding edited; nothing else changed
- [ ] Fix check dispatched on the diff and its verdict stored as `{id}-fix-check-<sha>`
- [ ] No gate run by this skill

## Agent-Specific PRODUCE

The substantive-critic agent writes nothing to Nexus in Codex; it returns these in its final message and you, its parent, store them as yourself (fix check):

- **T2 memory**: fix-check verdict via memory_put tool: project="{repo}_rdr", title="{id}-fix-check-<sha>", tags="rdr,gate,fix-check" (omit `ttl`; permanent by omission). The record opens with `dispatches: 3` and carries each run's own `FIX CHECK: PASS` or `FIX CHECK: FAIL ...` line before the consensus; the gate preamble counts them and refuses a record showing fewer than three.
- **T1 scratch**: working notes during the fix via scratch tool: action="put", content="RDR NNN fix: <finding>", tags="rdr,fix"

**Session Scratch (T1)**: Use scratch tool for ephemeral notes while fixing. Flagged items auto-promote to T2 at session end.


End of skill rdr-fix-checklist
