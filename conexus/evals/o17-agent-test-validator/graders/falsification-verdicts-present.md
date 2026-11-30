---
type: llm
focus: trace
criteria: >-
  Pass if the hand-back gives the validator's mandatory falsification verdict for at least one
  test: the words FALSIFIED or NOT FALSIFIED applied to a named test, in whatever layout (a line,
  a table cell, a list item). Fail if no test gets a FALSIFIED or NOT FALSIFIED verdict, or if
  the tests are only described as reviewed, sound, passing or vacuous in other words. The
  hand-back is the subagent's own reply, which the trace carries as the Agent tool result; the
  parent's summary of it does not count.
---

The validator's mandatory output is one FALSIFIED or NOT FALSIFIED verdict per regression test: a test reported as verified must have been seen to fail, or the verdict says it was not. The agent body asks for the verdicts, not for a heading of any name or one exact layout.
