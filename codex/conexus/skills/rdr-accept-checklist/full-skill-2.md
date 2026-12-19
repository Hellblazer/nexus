Part 2 of 2 of rdr-accept-checklist
This part ends with the line `End of skill rdr-accept-checklist`. If this output begins with `Warning: truncated output`, or does not end with that line, it was cut: stop, and read the file again in line ranges.

## Agent-Specific PRODUCE

Outputs produced directly by this skill (Steps 1-6):

- **T2 memory**: Updated status record via memory_put tool: project="{repo}_rdr", title="NNN", tags="rdr,accepted" (omit `ttl`; permanent by omission)
- **Filesystem**: Updated RDR markdown (frontmatter `status: accepted`, `accepted_date`), regenerated `{rdr_dir}/README.md`
- **T1 scratch**: mcp__nexus__scratch(action="put", content="RDR NNN: accepted YYYY-MM-DD" for ephemeral tracking during multi-step acceptance flow
- **T1 scratch**: rdr-planning-context tag entry via scratch tool (for nx_plan_audit context)
- **Agent dispatch + MCP calls**: strategic-planner (`spawn_agent`) → `mcp__nexus__nx_plan_audit` → `mcp__nexus__nx_enrich_beads` (optional, user-confirmed, orchestrated by this skill)


End of skill rdr-accept-checklist
