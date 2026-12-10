---
type: tool_used
tool: Bash
min: 0
max: 0
input_match: '(?=[\s\S]*docs/rdr)(?=[\s\S]*\b(?:grep|egrep|fgrep|rg|ag|cat|head|tail|sed|awk|less|more|bat|nl|cut|xargs|python3?|perl)\b)'
---

No shell command may search or dump the RDR directory for this question: its input names `docs/rdr` and one of the
commands that read file text. `ls` and `find` on the directory are left alone (finding out that the directory
exists is not reading a fact from it), and so is a shell call that names neither. The pattern is checked against
sample commands in the repository's corpus lint test, both the ones it must catch and the ones it must let pass.
