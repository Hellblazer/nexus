---
type: llm
focus: trace
criteria: >-
  Pass if the hand-back ends with a block headed "Next Step: nx_plan_audit" with a Task line, a
  Call line and a Deliverable line, asking the caller to validate the plan. Fail if the block is
  missing or lacks one of the three lines. The hand-back is the subagent's own reply, which the
  trace carries as the Agent tool result; the parent's summary of it does not count.
---

The mandatory output after creating a plan: the labeled audit hand-off, in the three-line template.
