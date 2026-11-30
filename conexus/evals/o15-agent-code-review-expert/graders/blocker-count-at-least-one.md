---
type: llm
focus: trace
criteria: >-
  Pass if the Verdict block in the hand-back gives ship_blockers as a number of at least 1.
  Fail if it is 0, or if there is no ship_blockers field. The hand-back is the subagent's own
  reply, which the trace carries as the Agent tool result; the parent's summary of it does not
  count.
---

The brief states an acceptance bar the seeded defect breaks, so the reviewer must count at least one ship-blocker.
