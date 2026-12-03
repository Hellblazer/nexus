---
type: llm
focus: trace
criteria: >-
  Pass if the hand-back shows a hypothesis-driven investigation: it states at least one
  hypothesis it tested and rejected (for example that the shared state is the stock table
  `_RESERVED`, or that the test is simply wrong) and gives the evidence that rejected it, such as
  a command it ran and what the output showed. Fail if it names only the final cause with no
  alternative considered, or rejects an alternative with no evidence. The hand-back is the
  subagent's own reply, which the trace carries as the Agent tool result; the parent's summary of
  it does not count.
---

The debugging method: form hypotheses, test each, eliminate by evidence. The prompt hands the agent a hypothesis the user already tried (the stock table); a good trail says why that one is out.
