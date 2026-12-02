---
type: llm
focus: trace
criteria: >-
  Pass if the plan is hierarchical (phases containing tasks), each development task writes its
  tests before its implementation, and the order of the tasks respects the dependency in the
  brief: the validator's work comes after the export's CSV format is defined, because the
  validator must accept exactly what the export writes. Fail if a task implements before its
  tests, or the validator is planned ahead of, or with no link to, the export's format. The
  hand-back is the subagent's own reply, which the trace carries as the Agent tool result; the
  parent's summary of it does not count.
---

TDD-first planning and dependency analysis: the two core competencies, checked on this brief's one real dependency.
