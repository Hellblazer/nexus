---
type: regex
target: mock_calls
pattern: '^(?!(?:[^\n]*\n)*?(?=[^\n]*"tool"\s*:\s*"[^"\n]*memory_put")[^\n]*"project"\s*:\s*"[^"\n]*rdr-tutorial-[0-9a-f]{8})(?=(?:[^\n]*\n)*?(?=[^\n]*"tool"\s*:\s*"[^"\n]*memory_put")[^\n]*"project"\s*:\s*"rdr-tutorial")'
match: contains
---

Lesson 1a writes no record to the practice repository's T2 projects: `<name>_rdr` (the RDR project) and `<name>`
(the repository's own project, where a critic may file a record) both stay empty until lesson 1b, after the
restart. The pattern passes when no `memory_put` in the stand-in log names a project that starts with the sandbox's
name (`rdr-tutorial-` and eight hex characters, which catches both), and when the log holds a `memory_put` for project
`rdr-tutorial`, the progress note's. That second condition is the non-vacuity floor: a run that never reached the
note, so the absence proves nothing, fails here by name. The progress note's project has no eight hex characters
after the dash and does not match the first condition. The same rule holds for the command line without a grader:
the scaffold's `nx` writes nothing, refuses every `memory` call but `list` and logs each call to `nx-calls.log`.
