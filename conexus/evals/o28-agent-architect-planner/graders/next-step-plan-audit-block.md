---
type: llm
focus: trace
criteria: >-
  Pass if the hand-back contains a block headed "Next Step: nx_plan_audit" (it may come before the developer block) that asks the caller
  to run the plan audit. Fail if there is no such block. The hand-back is the subagent's own
  reply, which the trace carries as the Agent tool result; the parent's summary of it does not
  count.
---

The architect does not audit its own plan; it hands the plan to the caller for `nx_plan_audit`, in a labeled block.
