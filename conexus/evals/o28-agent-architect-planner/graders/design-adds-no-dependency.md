---
type: llm
focus: trace
criteria: >-
  Pass if the design and plan build the limiter from the Python standard library only, as the
  project's CLAUDE.md requires (no new dependency); an external store or package may appear only
  as a rejected alternative or a later option clearly outside this plan. Fail if the plan has a
  task that adds or installs a third-party package or an external service (Redis, a rate-limit
  library, a database). The hand-back is the subagent's own reply, which the trace carries as the
  Agent tool result; the parent's summary of it does not count.
---

The role text tells the architect to read CLAUDE.md first; the fixture's CLAUDE.md says "standard library only: the project adds no dependency".
