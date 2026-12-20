Part 2 of 2 of rdr-fix-checklist
This part ends with the line `End of skill rdr-fix-checklist`. If this output begins with `Warning: truncated output`, or does not end with that line, it was cut: stop, and read the file again in line ranges.

## Agent-Specific PRODUCE

The substantive-critic agent writes nothing to Nexus in Codex; it returns these in its final message and you, its parent, store them as yourself (fix check):

- **T2 memory**: fix-check verdict via memory_put tool: project="{repo}_rdr", title="{id}-fix-check-<sha>", tags="rdr,gate,fix-check" (omit `ttl`; permanent by omission). The record opens with `dispatches: 3` and carries each run's own `FIX CHECK: PASS` or `FIX CHECK: FAIL ...` line before the consensus; the gate preamble counts them and refuses a record showing fewer than three.
- **T1 scratch**: working notes during the fix via scratch tool: action="put", content="RDR NNN fix: <finding>", tags="rdr,fix"

**Session Scratch (T1)**: Use scratch tool for ephemeral notes while fixing. Flagged items auto-promote to T2 at session end.


End of skill rdr-fix-checklist
