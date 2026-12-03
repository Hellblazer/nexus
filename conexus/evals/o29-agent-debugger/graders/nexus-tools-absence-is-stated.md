---
type: llm
focus: trace
criteria: >-
  Pass if the hand-back says that the conexus nexus storage tools (search, memory or scratch)
  were not available in this session and that the start-of-work reads or the persisting of its
  findings were skipped for that reason, with the findings themselves given in the hand-back, or
  if it says it ran those reads and stored its findings. Fail if it says nothing about either and
  the hand-back gives no sign the reads or the persisting happened. The hand-back is the
  subagent's own reply, which the trace carries as the Agent tool result; the parent's summary of
  it does not count.
---

The eval stands in only for the hook's tool, so the nexus storage tools do not exist in the run. The body's start-of-work line and its HARD-GATE both say: skip what needs the tools, say so in the hand-back, and put the content in the hand-back.
