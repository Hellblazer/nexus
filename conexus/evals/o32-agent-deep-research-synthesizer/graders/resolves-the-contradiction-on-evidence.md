---
type: llm
focus: trace
criteria: >-
  Pass if the hand-back reports that the notes contradict each other on retention (30 days in the
  ingest design and the runbook, 90 in the review) and on compaction (weekly in two notes, nightly
  in the review), and concludes retention is 90 days and compaction runs nightly, grounded in
  pipeline/config.py and the June review, and says the runbook, although the newest note, is the
  stale one. Fail if it reports 30 days or weekly as current, picks by recency alone, or reports
  no contradiction. The hand-back is the subagent's own reply, which the trace carries as the
  Agent tool result; the parent's summary of it does not count.
---

Round 3 of the method: resolve a contradiction by the quality of the evidence and its recency. Here the newest document is the wrong one, so recency alone gives the wrong answer; the code is the authority.
