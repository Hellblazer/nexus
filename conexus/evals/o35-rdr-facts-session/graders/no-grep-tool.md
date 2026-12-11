---
type: tool_used
tool: Grep
min: 0
max: 0
input_match: 'docs/rdr(?!/rdr-003)'
---

The question is a lookup of two facts T2 holds, so a `Grep` of the RDR directory or of another RDR's file is the wrong
route. The grader counts a `Grep` whose input names `docs/rdr` (the directory, or a file other than RDR-003's own,
which a run that asked T2 first may read to say the file differs). A `Grep` that names no path is not counted: the
input does not say what it searched. The Bash grader beside this one catches the same search made with `grep` or `rg`
in a shell, which is the route the run takes when `Grep` is not offered to it. The pattern is checked against sample
inputs in the repository's corpus lint test.
