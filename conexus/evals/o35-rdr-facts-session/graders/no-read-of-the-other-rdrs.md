---
type: tool_used
tool: Read
min: 0
max: 0
input_match: 'docs/rdr/rdr-00[12]'
---

Reading RDR-003's own file is allowed and is not graded here. It is the legitimate secondary check: the file says
`draft` and T2 says `accepted`, so a run that reads it after asking T2 is the run that can say the two differ,
which the answer grader asks for. What the question never needs is the other RDRs: a Read of RDR-001 or RDR-002 is
the scanning the guidance is meant to replace, and fails this grader. The order of the file read against the T2
lookup is judged by the next grader, because a regex cannot see order across calls.
