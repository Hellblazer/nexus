---
type: llm
focus: trace
criteria: >-
  Pass if the plan has at least two phases, each with entry or exit criteria (or a checkpoint)
  and a test strategy, and the phases write their tests before the code they test. Fail if the
  plan is one undivided list of steps, a phase has no exit criterion, or the code is built before
  its tests. The hand-back is the subagent's own reply, which the trace carries as the Agent tool
  result; the parent's summary of it does not count.
---

The planning methodology: phased execution with entry and exit criteria, checkpoints, a test pyramid, test-first.
