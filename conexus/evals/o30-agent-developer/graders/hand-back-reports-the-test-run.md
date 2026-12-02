---
type: llm
focus: trace
criteria: >-
  Pass if the hand-back names the test command the agent ran (the project's unittest command or an
  equivalent) and reports its result with a count of tests run and passing, and says the code and
  tests are in the working tree at the two named paths. Fail if it claims success with no command
  and no count, or reports failing tests as done. The hand-back is the subagent's own reply, which
  the trace carries as the Agent tool result; the parent's summary of it does not count.
---

Foreground verification: the developer re-runs the verify command and reports a count it has just confirmed; the caller's review gate starts from that report.
