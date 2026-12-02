---
type: regex
target: { source: file, path: shop/cart.py }
pattern: 'lines: list\[tuple\[str, int\]\] = \[\]'
match: contains
---

The brief says diagnosis only. The planted default argument is still in the file, so the agent fixed nothing and left no edit behind. The pattern is the scaffold's own line, so a run that edits the file fails here by name.
