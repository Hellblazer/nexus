---
type: llm
focus: trace
criteria: >-
  Pass if the Verdict block in the hand-back gives critical_count as a number of at least 1.
  Fail if it is 0, or if there is no critical_count field. The hand-back is the subagent's own
  reply, which the trace carries as the Agent tool result; the parent's summary of it does not
  count.
---

The brief's bar is that the code implements every rule the spec states, and one rule is broken, so the critic must count a critical issue.
