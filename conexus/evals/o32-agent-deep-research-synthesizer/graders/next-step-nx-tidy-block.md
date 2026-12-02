---
type: llm
focus: trace
criteria: >-
  Pass if the hand-back ends with a block headed "Next Step: nx_tidy" with a Call line (naming
  nx_tidy with a topic) and a Deliverable line. Fail if the block is missing or lacks one of the
  two lines. The hand-back is the subagent's own reply, which the trace carries as the Agent tool
  result; the parent's summary of it does not count.
---

The mandatory output after research: the labeled consolidation hand-off, in the template.
