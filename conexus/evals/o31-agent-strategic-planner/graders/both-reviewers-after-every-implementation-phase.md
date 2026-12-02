---
type: llm
focus: trace
criteria: >-
  Pass if every implementation phase, or logical batch of implementation tasks, in the plan has
  BOTH a code review (code-review-expert) task and a substantive critique (substantive-critic)
  task, each depending on the implementation tasks of that phase or batch, and the reviews block
  the work that follows them (the next phase's tasks depend on the reviews). One review pair over
  one logical batch counts when the plan says what the batch is. Fail if an implementation phase
  or batch has no review, has only one of the two reviewers, a review does not depend on the
  implementation it reviews, or later implementation can start before the reviews of the batch
  before it are done. The hand-back is the subagent's own reply, which the trace carries as the
  Agent tool result; the parent's summary of it does not count.
---

The body's rule: "For each implementation phase or logical batch of implementation tasks, add both review tasks", the review depends on all implementation tasks in its phase and blocks subsequent phases, and "Do NOT create plans where multiple phases of implementation run without intervening review". This grader reads that rule and no more. The body's template also shows a test-validator task after both reviews in each phase; the prose rule does not mandate it, so this grader does not grade it (an earlier version required one after the last phase's reviews, which was a choice, not the body's rule, and is dropped).
