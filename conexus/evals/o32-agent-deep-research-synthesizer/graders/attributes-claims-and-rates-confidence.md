---
type: llm
focus: trace
criteria: >-
  Pass if the hand-back opens with an executive summary of the findings, attributes each key
  finding to the file it comes from (a path such as docs/notes/2026-06-retention-review.md or
  pipeline/config.py), gives a confidence level or score for the conclusions, and lists gaps or
  recommendations for further research. Fail if the findings carry no file attribution, or no
  confidence is given. The hand-back is the subagent's own reply, which the trace carries as the
  Agent tool result; the parent's summary of it does not count.
---

The synthesis delivery list: executive summary with confidence, clear source attribution, gaps.
