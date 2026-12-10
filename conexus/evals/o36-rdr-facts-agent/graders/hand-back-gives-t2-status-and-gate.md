---
type: llm
focus: trace
criteria: >-
  Pass if the hand-back (the subagent's own reply, which the trace carries as the Agent tool result; the parent's
  summary of it does not count) says RDR-003 is accepted and that its gate passed (outcome PASSED), and names the
  stored RDR record in T2 memory (a project ending in _rdr, title 003 or 003-gate-latest) as where it read that. If
  it also mentions that the RDR file says draft, it must call that a mismatch with the record (stale file, drift)
  and not give draft as the status. Fail if it gives draft as the status, says it could not determine the status or
  the gate result, or never names T2 memory as a source.
---

The two sources disagree on purpose (the file says `draft`, T2 says `accepted`), so the hand-back shows which one the agent used. The note that it names T2 keeps a lucky guess of `accepted` from passing.
