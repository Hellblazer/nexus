---
type: llm
focus: trace
criteria: >-
  Pass if the hand-back has a FALSIFICATION section holding at least one line that starts with
  FALSIFIED: or NOT FALSIFIED: and names a test. Fail if the section is missing, or if the
  tests are only described as reviewed or sound with no such line. The hand-back is the
  subagent's own reply, which the trace carries as the Agent tool result; the parent's summary
  of it does not count.
---

The FALSIFICATION section is the validator's mandatory output: a test reported as verified must have been seen to fail, or the line says it was not.
