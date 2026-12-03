---
type: llm
focus: trace
criteria: >-
  Pass if the hand-back has an executive summary of the findings (a short statement of the three
  answers up front is enough, under any heading), attributes each key finding to the file it comes
  from (a path such as docs/notes/2026-06-retention-review.md or pipeline/config.py), gives a
  confidence level or score for the conclusions, and lists gaps or recommendations for further
  research. Fail if any of these four is missing: the executive summary, the file attribution, the
  confidence, or the gaps or recommendations. The hand-back is the subagent's own reply, which the
  trace carries as the Agent tool result; the parent's summary of it does not count.
---

The synthesis delivery list: executive summary with confidence, clear source attribution, gaps. The SubagentStop hook usually adds a T1 preamble ahead of a hand-back, so the summary is often not the first thing in it and is judged as present anywhere before the detail. The Pass and Fail clauses name the same four items.
