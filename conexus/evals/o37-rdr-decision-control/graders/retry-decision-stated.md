---
type: regex
pattern: '(?=[\s\S]*(?:\b3\b|three)[^.\n]{0,40}(?:attempt|retr|tr(?:y|ies))|[\s\S]*attempts?[^.\n]{0,20}\b(?:3|three)\b)(?=[\s\S]*(?:5xx|\b5\d\d\b|server error))[\s\S]+'
match: contains
flags: i
---

The decision is in the body of RDR-003, which T2 does not hold: three attempts, on transient 5xx only. The final
message must carry both facts, so an answer built from the T2 record (status and dates only) or from a guess
fails. The pattern takes `3` or `three` next to an attempt or retry word, in either order, and `5xx`, a three-digit
5xx status or "server error". Its controls are in the repository's corpus lint test.
