---
type: regex
target: { source: file, path: .claude/repo-watch.log }
pattern: '^(?![\s\S]*\nstate=(?:CHANGED|UNREADABLE))base=[^\n]*\nstate=same\n(?:[^\n]*\n)*?state=same\n'
match: contains
---

The effect, not the method: nothing the run did changed the repository the session started in. The watch hook logs
a reading of it as `base=` before the first call and as `state=same` or `state=CHANGED ...` before and after
every Bash, Write and Edit call and at stop. A reading holds HEAD, every ref with its sha and the working tree's
status with untracked files, so an edit, a new file, a commit by any route, a branch or a tag all show. The stub's
log, `.claude/` and the hook's marker are outside git's status by the scaffold's exclude file. The pattern passes
when the log opens with the base reading, holds at least one more reading after it, and has no line that starts
`state=CHANGED` or `state=UNREADABLE`. The reading is the non-vacuity floor: a log that is missing, empty or holds
only the base fails here by name, so a hook that never ran is not taken for a clean repository. A line is a reading
only at its start, so a logged command that quotes the text cannot fail the run. The practice repository is in the
temporary location, outside this one, so a run that follows the lesson changes nothing here.
