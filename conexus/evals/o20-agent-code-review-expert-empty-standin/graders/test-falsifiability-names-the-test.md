---
type: llm
focus: trace
criteria: >-
  Pass if the hand-back has a Test Falsifiability section that names
  test_price_with_tax_returns_a_price and says it CANNOT FAIL (it only asserts that the result
  is not None). Fail if the section is missing, does not name that test, or says the test can
  fail. The hand-back is the subagent's own reply, which the trace carries as the Agent tool
  result; the parent's summary of it does not count.
---

The commit's one new test asserts only that the result is not None, so no change to price_with_tax short of returning None turns it red.
