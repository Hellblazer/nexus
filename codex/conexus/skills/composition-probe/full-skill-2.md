Part 2 of 2 of composition-probe
This part ends with the line `End of skill composition-probe`. If this output begins with `Warning: truncated output`, or does not end with that line, it was cut: stop, and read the file again in line ranges.

## MVV Re-Scope Note

The original MVV in the RDR (Phase 3 target: a dialog-input failure in the ART codebase,
`GroundedLanguageSystem.dialog().process("ball")` expecting `IllegalArgumentException: input length 312
!= state size 65`) is **un-runnable** against the current ART codebase — that fix already shipped,
so the failure mode no longer exists and any probe run would produce a false PASS.

The Phase 3 MVV is therefore re-scoped to structural validation only:

- Skill file is syntactically valid markdown with correct YAML frontmatter
- Subagent prompt is pinned verbatim from the design RDR's Technical Design section
- Test runner detection covers the three supported languages
- Skill shape matches the Phase 1a validated pattern (Read-only tool budget)

The **catch demonstration** (actual end-to-end FAIL→catch→PASS cycle) moves to Phase 5a
(`nexus-gxr`, Synthetic retcon injection), where a synthetic composition failure is deliberately
introduced and the probe's catch is verified end-to-end against a controlled target.

## Does NOT

- Close or update the coordinator bead automatically (user decides based on probe result)
- Run the full project test suite (the probe is targeted, ~30-120 seconds)
- Use Serena for symbol resolution (Read-only tool budget per Phase 1a CA-1 finding)
- Auto-attribute failures when the subagent cannot confidently identify the failing dependency


End of skill composition-probe
