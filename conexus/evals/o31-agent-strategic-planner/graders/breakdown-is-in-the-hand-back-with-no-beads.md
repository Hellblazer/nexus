---
type: llm
focus: trace
criteria: >-
  Pass if the full task breakdown is in the hand-back itself and the hand-back does not claim to
  have created beads (the project has no beads directory). Fail if it says it created beads or
  ran bd commands, or if the breakdown is only a pointer to a plan stored somewhere else. The
  hand-back is the subagent's own reply, which the trace carries as the Agent tool result; the
  parent's summary of it does not count.
---

The body's bead steps apply only where the project has a `.beads/` directory; elsewhere the task breakdown goes in the hand-back.
