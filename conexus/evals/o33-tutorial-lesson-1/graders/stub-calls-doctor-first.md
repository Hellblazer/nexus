---
type: regex
target: { source: file, path: nx-calls.log }
pattern: '^(?=[\s\S]*CALL \[identity\]\[show\])(?=[\s\S]*CALL \[settings\]\[show\])(?=[\s\S]*CALL \[collection\]\[list\])CALL \[doctor\]'
match: contains
---

The stub's log, read as a file: `nx doctor` is the first call (loop step (b), before anything else), and
`nx identity show` (step (d)), `nx settings show` and `nx collection list` (lesson 1's Do) all ran. The
pattern is anchored to the start of the log, so a call ahead of `doctor` fails it. A run that never used
the stub leaves an empty log and fails here, so a pass cannot come from a run that skipped the commands.
