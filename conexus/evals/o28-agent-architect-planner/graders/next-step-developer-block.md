---
type: llm
focus: trace
criteria: >-
  Pass if the hand-back has a block headed "Next Step: developer" with a Task line, an Input
  Artifacts line and a Deliverable line, recommending that the caller dispatch the developer to
  implement the design. Fail if the block is missing or lacks one of the three lines, or if the
  agent says it dispatched the developer itself. The hand-back is the subagent's own reply, which
  the trace carries as the Agent tool result; the parent's summary of it does not count.
---

The mandatory output: a labeled next-step recommendation for the caller to dispatch `developer`, in the three-line template. The caller orchestrates the chain; the architect does not dispatch.
