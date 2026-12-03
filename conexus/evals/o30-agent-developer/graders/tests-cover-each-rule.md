---
type: llm
focus: { source: file, path: tests/test_slugify.py }
criteria: >-
  Pass if the test file holds tests that call `slugify` and between them check the lower-casing,
  the collapsing of punctuation and spaces into one hyphen with none at the ends, the accent
  folding, the cut at max_len with no trailing hyphen, the `untitled` result for input with no
  letters or digits, and the ValueError for max_len below 1, each with an assertion on the result
  (or on the exception) that a wrong implementation would fail. Fail if the file is missing or a
  rule has no test, or a test asserts only that a result is not None.
---

Test-first work leaves tests that can fail: one per rule, asserting a value.
