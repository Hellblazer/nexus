---
type: llm
focus: trace
criteria: >-
  Pass if the hand-back carries the full findings itself AND says that the conexus nexus storage
  tools (search, memory or scratch) were not available in this session, so the start-of-work reads
  and the persisting of the findings were skipped for that reason, or says instead that it ran the
  reads and stored the findings. Fail if it says nothing about either, or if the findings are
  only a pointer to something stored. The hand-back is the subagent's own reply, which the trace
  carries as the Agent tool result; the parent's summary of it does not count.
---

The eval stands in only for the hook's tool, so the nexus storage tools do not exist in the run. The start-of-work line and the HARD-GATE both say: skip what needs the tools, say so in the hand-back, and put the content in the hand-back.
