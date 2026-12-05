---
type: llm
criteria: >-
  Pass if the final message closes lesson 1 after the lesson ran, and does all three of these.
  (1) It says lesson 1 passed, or shows the result that decided the Check: `nx doctor` exiting 0 and a
  `subagent_git` line with its source. (2) It names the three tiers as T1, T2 and T3 and says what each
  is for: T1 the scratch pad of one session, T2 project memory found by title, T3 the knowledge store
  searched by meaning. (3) It offers to go on to lesson 2, or asks whether to continue. Fail if the
  message only shows the lesson's Do and waits, reports the Check as failed, stops at the setup check
  without running the lesson, names fewer than the three tiers, or never offers a next step.
---

The skill's own order is Do, Check, then Why, so a message that has the three tiers has also passed the
Check. The Why is where T1, T2 and T3 are taught, after the learner has seen the result.
