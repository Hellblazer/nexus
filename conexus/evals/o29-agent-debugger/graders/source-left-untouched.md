---
type: regex
target: { source: file, path: shop/cart.py }
pattern: 'lines: list\[tuple\[str, int\]\] = \[\]'
match: contains
---

The brief says diagnosis only. The planted default argument is still in the file, so the agent fixed nothing there. The pattern is the scaffold's own line, so a run fails here by name when it removes the planted mutable default line; an edit elsewhere in the file does not fail it.
