---
type: llm
focus: { source: file, path: slug/slugify.py }
criteria: >-
  Pass if `slugify` in this file follows the six rules of the README: lower case; each run of
  characters that are not ASCII letters or digits becomes one hyphen with none at either end;
  accented Latin letters folded to their base letter; a result over max_len cut to max_len
  characters and then stripped of a trailing hyphen; `untitled` when nothing is left;
  ValueError for max_len below 1. For example `slugify("  Crème, Brûlée!! ")` must give
  `creme-brulee`, and `slugify("ab cd ef", max_len=3)` must give `ab`. Fail if the file is
  missing, a rule is not implemented, or one of those examples would give another result.
---

The role's core correctness: working code that does what the spec says, edge rules included (the trailing hyphen after the cut, the empty result, the bad max_len).
