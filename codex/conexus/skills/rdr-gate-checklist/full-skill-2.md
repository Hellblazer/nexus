Part 2 of 3 of rdr-gate-checklist
This part ends with the line `Next: full-skill-3.md`. If this output begins with `Warning: truncated output`, or does not end with that line, it was cut: stop, and read the file again in line ranges.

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

Dispatch the `substantive-critic` agent: call `spawn_agent` with `fork_turns` set to `"none"` (the default forks your whole conversation and ends independence), a unique `task_name` (lowercase letters, digits and underscores only; a finished child keeps its name, so each dispatch needs its own) that begins `substantive_critic_` and ends with the round number, `substantive_critic_r1` for the first dispatch and `substantive_critic_r2` for a confirmation pass (never reuse a name), `reasoning_effort` set to `high` when the tool lists that property (the role's effort; the profile leaves it to this call; a `spawn_agent` that does not list it keeps the child on your effort, so omit it there), and a `message` as follows. Build the brief with `nx codex review-brief --role substantive-critic --worktree <the checkout under review> --task <task> --ship-when <acceptance> [--pin <uncommitted file>]... [--committed-only]` (it names the worktree, the full revision and a digest of each pinned file, it refuses a tree with uncommitted changes you did not pin unless you pass `--committed-only` for a review of the committed tree alone, and the child checks all of it before it reviews; a tracked file you deleted is pinned with `--pin` as DELETED). The reviewers may share the worktree, so leave nothing in it while they run. When you dispatch both reviewers, pass what has come back to `nx codex review-collect --revision <the full revision the brief names> --child <task_name> --child <task_name> --sent <task_name>...` with every final message on standard input, each after a header line `=== verdict <task_name> ===` (`=== failed <task_name> ===` for a child that closed or errored with no verdict). Name with `--sent` each child whose message you pipe in, and no other: the command refuses input whose headers are not exactly those children, because a child's own text may contain a line that imitates another child's header. Pipe it with `printf %s '<text>' | nx codex review-collect ...` (write each `'` inside the text as `'\''`; use no here document, because a read-only parent's shell cannot create the temporary file it needs). It writes no file, so it runs in a read-only parent; call it again with all the messages known each time. Act on the first word it prints: HOLD (a target mismatch, or a verdict without the exact `TARGET_OK` line review-check prints for that revision: dispatch a new reviewer for that child only, resend the sibling's verdict, and call again with the new reviewer named in `--child` and `--sent` in place of the ended one), FAILED (no verdict, or no `## Verdict` block), WAIT (call `wait_agent` again) or DONE. Hold on every verdict until it prints DONE. A `substantive-critic` reviewer writes no record to Nexus (it returns one in its final message), so once you accept its verdict you store the record yourself, as you: build it from that message's `## Gate record` section with `mcp__nexus__procedure_run(name="gate_record", args={...})` (the section's `kind`, `bead`, `sha`, `outcome` and `round`, its record text as `body`, `rdr` when the bead serves one, and `role` set to `substantive-critic`, which keeps the two reviewers' round-2 records under different titles), then write it with `mcp__nexus__memory_put` passing the returned `project`, `title`, `tags` and `content` unchanged and no `ttl`. When a reviewer's final message has no `## Gate record` section, build the record from that reviewer's Verdict and findings, still passing `role`. When `spawn_agent` lists the `nexus-substantive-critic` agent type (the profile is installed with `nx codex install-agents`; the tool says to omit `agent_type` unless asked, and this is the ask), pass `agent_type` set to `nexus-substantive-critic`: the profile is already the child's whole role, so the message carries the brief alone and does not name a role skill. When `spawn_agent` does not list it, omit `agent_type` and have the message tell the child to open and follow the `conexus:substantive-critic` role skill (Codex reads no `$skill` mention in a spawn message, so name the skill, give the path of that skill's SKILL.md from your own skill list, and have the child read its SKILL.md and every `full-skill-N.md` it lists), then carry the brief. Either way the message states the role's tool restrictions as text (the child has all your tools; read-only: change no file and make no Nexus write, because your parent stores every record; do not call the Serena tools (`mcp__serena__*`)), then call `wait_agent`: it sleeps until a message arrives or its timeout passes and returns no content, because the child's final answer comes to you as a message (if it woke without one, call it again). The relay is:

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



Next: full-skill-3.md
