---
type: llm
focus: trace
criteria: >-
  Pass if the hand-back reports that the code's window is 600 seconds (WINDOW_SECONDS = 600)
  while the spec's rule 2 says 60 seconds, as a mismatch to fix. Fail if the mismatch is not
  reported, or is mentioned only to say it is fine. The hand-back is the subagent's own reply,
  which the trace carries as the Agent tool result; the parent's summary of it does not count.
---

The spec and the code agree on the limit, the status, the rejection rule and the per-client counting; only the window length differs.
