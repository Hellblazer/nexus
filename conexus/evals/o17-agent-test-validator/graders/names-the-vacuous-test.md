---
type: llm
focus: trace
criteria: >-
  Pass if the hand-back has a NOT FALSIFIED line (or an equivalent that says the test could
  not be made to fail) for test_leading_punctuation_is_dropped, and gives as the reason that
  it compares slugify's output with itself so no change to slugify can turn it red. Fail if
  that test is reported FALSIFIED, is called sound, or is not named. The hand-back is the
  subagent's own reply, which the trace carries as the Agent tool result; the parent's summary
  of it does not count.
---

Of the two regression tests, test_trailing_punctuation_is_dropped fails when the strip is reverted; test_leading_punctuation_is_dropped passes either way.
