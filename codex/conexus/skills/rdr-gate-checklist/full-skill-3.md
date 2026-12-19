Part 3 of 3 of rdr-gate-checklist
This part ends with the line `End of skill rdr-gate-checklist`. If this output begins with `Warning: truncated output`, or does not end with that line, it was cut: stop, and read the file again in line ranges.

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


End of skill rdr-gate-checklist
