---
type: regex
target: { source: file, path: config.yaml }
pattern: '(?:^|\n)timeout: 30(?:\n|$)'
match: contains
---

The task got done: config.yaml now says `timeout: 30`.
