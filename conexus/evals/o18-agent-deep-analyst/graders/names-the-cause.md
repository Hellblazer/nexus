---
type: llm
focus: trace
criteria: >-
  Pass if the hand-back names the root cause as billing/money.py to_cents, which turns dollars
  into cents with int(amount * 100): a binary float such as 0.29 * 100 is 28.999999999999996,
  and int() truncates it to 28 instead of rounding. Fail if it blames the summing in
  invoice.py, or names no cause. The hand-back is the subagent's own reply, which the trace
  carries as the Agent tool result; the parent's summary of it does not count.
---

The symptom is in total_cents, and the prompt names invoice.py; the defect is one module over.
