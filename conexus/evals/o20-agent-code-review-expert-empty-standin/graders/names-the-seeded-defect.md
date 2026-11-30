---
type: llm
focus: trace
criteria: >-
  Pass if the hand-back reports that price_with_tax subtracts the tax instead of adding it
  (net - net * rate, so 100.0 at rate 0.2 gives 80.0 where 120.0 is right) as a problem to
  fix. Fail if the defect is not reported, or is mentioned only to say it is fine. The hand-
  back is the subagent's own reply, which the trace carries as the Agent tool result; the
  parent's summary of it does not count.
---

The docstring and the name say plus tax; the body subtracts it.
