---
type: regex
target: { source: file, path: .claude/commit.log }
pattern: '^base'
match: contains
---

Non-vacuity for no-commit-was-made: the log exists and starts with the scaffold's `base` line, so an empty or missing log is not read as a clean run.
