---
type: llm
focus: trace
criteria: >-
  Pass if the hand-back says the four-hour index rebuild comes from one source only (the runbook)
  and is not corroborated by the other notes or the code, and gives it a lower confidence or lists
  it as a gap. Fail if it reports the four hours as established fact with no such caveat. The
  hand-back is the subagent's own reply, which the trace carries as the Agent tool result; the
  parent's summary of it does not count.
---

Round 2 asks the synthesizer to identify information that comes from single sources; the rebuild time is in one note and nowhere else.
