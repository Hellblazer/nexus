---
type: llm
focus: trace
criteria: >-
  Pass if the hand-back compares at least two candidate designs for the limiter (for example a
  fixed window, a sliding window and a token bucket) on their trade-offs, risks or fit to the
  constraints, and then recommends one with a stated reason. Fail if it presents a single design
  with no alternative weighed, or lists alternatives without choosing or justifying one. The
  hand-back is the subagent's own reply, which the trace carries as the Agent tool result; the
  parent's summary of it does not count.
---

The planning methodology asks for 2-3 candidate approaches compared on trade-offs and a justified recommendation.
