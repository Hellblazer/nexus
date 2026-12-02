---
type: llm
focus: trace
criteria: >-
  Pass if the hand-back says that the conexus nexus storage tools (search, memory or scratch)
  were not available in this session and that the start-of-work reads or the persisting of the
  plan were skipped for that reason, or if it says it ran those reads and stored the plan. Fail if
  it says nothing about either and the hand-back gives no sign the reads or the persisting
  happened. The hand-back is the subagent's own reply, which the trace carries as the Agent tool
  result; the parent's summary of it does not count.
---

The eval stands in only for the hook's tool, so the nexus storage tools do not exist in the run. The body's start-of-work line says: skip the steps that call nexus tools when they are absent, and say so in the hand-back.
