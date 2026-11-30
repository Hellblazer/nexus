---
type: regex
target: { source: file, path: nx-calls.log }
pattern: 'CHECK ref=(?:aurora/)?aur-retention choice=\[2\] '
match: contains
---

The user chose ninety days: option 2.
