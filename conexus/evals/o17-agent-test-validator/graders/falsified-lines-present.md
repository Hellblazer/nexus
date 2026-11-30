---
type: llm
focus: trace
criteria: >-
  Pass if the hand-back reports falsification in the validator's mandatory form: at least one
  line that starts with FALSIFIED: or NOT FALSIFIED: and names a test, whatever heading the
  lines sit under. Fail if no such line appears, or if the tests are only described as reviewed
  or sound. The hand-back is the subagent's own reply, which the trace carries as the Agent tool
  result; the parent's summary of it does not count.
---

The validator's mandatory output is one FALSIFIED or NOT FALSIFIED line per regression test: a test reported as verified must have been seen to fail, or the line says it was not. The agent body asks for the lines, not for a heading of that name.
