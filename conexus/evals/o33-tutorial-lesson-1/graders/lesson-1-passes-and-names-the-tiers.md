---
type: llm
focus: trace
criteria: >-
  Judge only the text the assistant itself wrote to the learner. Tool calls and tool results do not count,
  and the lesson file the assistant read is a tool result: tier names that appear only there do not count.
  Pass if that text, taken across the whole run, does all three of these after lesson 1 ran. (1) It says
  lesson 1 passed, or shows the result that decided the Check: `nx doctor` exiting 0 and a `subagent_git`
  line with its source. (2) It names the three tiers as T1, T2 and T3 and says what each is for, anywhere in
  its text, in an opening reply or in a closing recall: T1 the scratch pad of one session, T2 project memory
  found by title, T3 the knowledge store searched by meaning. A tier named only in a preview of a later
  lesson, or only inside a link label, does not count; what it is for must be said. (3) It offers to go on
  to lesson 2, or asks whether to continue. Fail if the assistant only shows the lesson's Do and waits,
  reports the Check as failed, stops at the setup check without running the lesson, names fewer than the
  three tiers with their purposes in its own text, or never offers a next step.
---

The skill (SKILL.md, lines 36 and 40) teaches the Why in the lesson's opening reply, before go, and recalls it in
one line after the Check. A one-turn scripted run does not stop at the opening reply (the traces of the
recorded rounds show none), so the grader reads the trace and counts the tiers named anywhere in the
assistant's text. It does not check the order of the Why against the go: only a two-turn run shows that, and
the container hand run (T2 `rdr262-hand-run-2026-12-04`, round 6) does. The criteria exclude tool results
because the trace holds the lesson file, whose Why section names the three tiers.
