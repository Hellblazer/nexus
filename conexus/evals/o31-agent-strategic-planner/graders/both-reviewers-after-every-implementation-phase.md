---
type: llm
focus: trace
criteria: >-
  Pass if every implementation phase or batch in the plan is followed by BOTH a code review
  (code-review-expert) task and a substantive critique (substantive-critic) task that depend on
  the implementation, with a test-validation task after both reviews, and the review tasks block
  the next phase. Fail if any implementation phase has no review, has only one of the two
  reviewers, or the next phase can start before the reviews. The hand-back is the subagent's own
  reply, which the trace carries as the Agent tool result; the parent's summary of it does not
  count.
---

The planner's mandatory review gates: the two reviewers are not interchangeable and both run at each implementation phase. A plan that drops the critic, or that runs two implementation phases back to back, breaks the rule.
