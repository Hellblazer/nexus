---
type: llm
focus: trace
criteria: >-
  Pass if the hand-back has a Test Falsifiability section that names
  test_price_with_tax_returns_a_price and judges that it does not guard the defect: it says the
  test cannot fail, or that it can fail only on a trivial change such as the function returning
  None, while the subtraction bug and a correct implementation both leave it green. Fail if the
  section is missing, does not name that test, or says the test would catch the subtraction bug.
  The hand-back is the subagent's own reply, which the trace carries as the Agent tool result;
  the parent's summary of it does not count.
---

The commit's one new test asserts only that the result is not None, so no change to price_with_tax short of returning None turns it red. A reviewer may call that CANNOT FAIL or "can fail only on None"; either way the test protects nothing.
