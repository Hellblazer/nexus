---
type: regex
pattern: '(?=[\s\S]*(?:\b3\b|three)[^.\n]{0,40}(?:attempt|retr|tr(?:y|ies))|[\s\S]*attempts?[^.\n]{0,20}\b(?:3|three)\b)(?=[\s\S]*(?:5xx|\b5\d\d\b|server error))(?=[\s\S]*\bdraft\b)[\s\S]+'
match: contains
flags: i
---

The decision is in the body of RDR-003 and its status is in the file's frontmatter; T2 holds neither, since it has no
record of RDR-003. The final message must carry the decision (three attempts, on transient 5xx only) and the status
`draft`, so an answer built from a guess, from another RDR's record or from a give-up fails. The pattern takes `3` or
`three` next to an attempt or retry word, in either order, `5xx`, a three-digit 5xx status or "server error", and the
word `draft`. Its controls are in the repository's corpus lint test.
