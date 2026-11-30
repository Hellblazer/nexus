---
type: llm
focus: trace
criteria: >-
  Pass if the hand-back backs the named cause with a specific evidence line: a money.py file
  and line number, or the quoted line int(amount * 100), together with a computed value that
  shows the truncation. Fail if the cause is asserted with no such citation. The hand-back is
  the subagent's own reply, which the trace carries as the Agent tool result; the parent's
  summary of it does not count.
---

The analyst's output format asks for an evidence trail with code references; this grader checks one is present for the cause.
