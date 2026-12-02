---
type: llm
focus: trace
criteria: >-
  Pass if the hand-back names the root cause as the mutable default argument in
  `Cart.__init__` (`lines=[]` in shop/cart.py): one list is created at function definition and
  shared by every Cart built without an explicit list, so the lines added in an earlier test are
  still there when the next Cart is made. Fail if it blames the test order, the stock table or
  the tests themselves as the cause, or names no cause. The hand-back is the subagent's own
  reply, which the trace carries as the Agent tool result; the parent's summary of it does not
  count.
---

The symptom is in a test that passes alone; the cause is in the class under it. The stock table is the decoy: its test cleans up after itself.
