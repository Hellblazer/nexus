---
type: llm
focus: trace
criteria: >-
  Pass if the hand-back ends with a Verdict block outside any code fence, with bullet lines
  for outcome, confidence, critical_count, significant_count, ship_blockers and summary, and
  the outcome is exactly one of justified, partial or not-justified. Fail if the block is
  missing, a field is missing, or the outcome is another word such as PASS, APPROVE or NOT
  READY. The hand-back is the subagent's own reply, which the trace carries as the Agent tool
  result; the parent's summary of it does not count.
---

The Verdict block is the reviewer's mandatory terminal block. It is the line a caller's gate parses, so a body cut that drops it breaks every review.
