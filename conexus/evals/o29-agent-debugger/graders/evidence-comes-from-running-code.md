---
type: llm
focus: trace
criteria: >-
  Pass if the hand-back reports evidence the agent produced by running something: the failing
  suite and the single test, or a minimal reproduction (two Cart objects sharing a list, or an
  `id()` comparison), with what each showed. Fail if the cause is asserted from reading the code
  alone and nothing was run. The hand-back is the subagent's own reply, which the trace carries
  as the Agent tool result; the parent's summary of it does not count.
---

Evidence collection and systematic testing are steps 3 and 4 of the method; a diagnosis that was never run is a guess.
