## Success Criteria

- [ ] RDR directory resolved from `.nexus.yml` `indexing.rdr_paths[0]` (default `docs/rdr`)
- [ ] Pre-check completed (status verified, warnings issued for non-Final RDRs)
- [ ] Divergence notes captured from user (if implementation diverged)
- [ ] Post-mortem created with drift classification (if diverged or reverted/abandoned)
- [ ] Open beads displayed and user asked for explicit confirmation before proceeding
- [ ] Beads NOT auto-closed — human decides
- [ ] T2 record updated with close reason, date, epic bead ID, and archived flag
- [ ] T3 semantic index refreshed via `nx index rdr` **only if the RDR body changed during close** (divergence notes added, cross-link notes inserted, etc.) — skipped for frontmatter-only closes
- [ ] Post-mortem archived to the conformant knowledge collection (the `{repo}-rdr-research` subject) with `category="rdr_postmortem"` (if exists)
- [ ] README index regenerated
- [ ] Idempotent: re-running skips completed steps

## Agent-Specific PRODUCE

Outputs produced by this skill directly:

- **Console output**: Bead status gate table (if epic_bead in T2)
- **T2 memory**: Close metadata via memory_put tool: project="{repo}_rdr", title="NNN", tags="rdr,{type},closed" (omit `ttl`; permanent by omission)
- **T3 semantic index**: Conditionally refreshed via `nx index rdr` (CCE embeddings, section-level chunks) — only when the RDR body changed during close; frontmatter-only edits are skipped
- **Filesystem**: Post-mortem at `$RDR_DIR/post-mortem/NNN-kebab-title.md`, updated README

- **T3 knowledge**: Post-mortem archive via `mcp__nexus__store_put`: content=(post-mortem contents), collection="{repo}-rdr-research" (the subject collection, never the owner-id-shaped `nx catalog collection-name --content-type knowledge` resolution), title="RDR-NNN: {title} (post-mortem)", category="rdr_postmortem" (called directly, no agent spawn)

## Does NOT

- Force close if gate hasn't passed (warns, allows override)
- Delete the markdown file (it stays in the repo permanently)
- Auto-commit (user decides when to commit)
