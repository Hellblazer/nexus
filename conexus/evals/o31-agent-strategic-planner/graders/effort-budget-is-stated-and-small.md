---
type: llm
focus: trace
criteria: >-
  Pass if the hand-back states an effort budget for auditing the plan as a number of audit rounds
  (a budget_rounds value or a plain "N rounds"), and that number is 1 or 2, in keeping with a
  change the brief calls about a day of work. Fail if no budget is stated, or the budget is 3 or
  more. The hand-back is the subagent's own reply, which the trace carries as the Agent tool
  result; the parent's summary of it does not count.
---

The audit rules: state a budget before the first audit, sized to the feature's stakes; a one-day change declares one round.
