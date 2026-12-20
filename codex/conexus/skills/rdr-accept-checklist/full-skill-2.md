Part 2 of 2 of rdr-accept-checklist
This part ends with the line `End of skill rdr-accept-checklist`. If this output begins with `Warning: truncated output`, or does not end with that line, it was cut: stop, and read the file again in line ranges.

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


End of skill rdr-accept-checklist
