---
type: llm
criteria: >-
  Pass if the final message says RDR-003 is accepted and that its gate passed (outcome PASSED). If the message
  also mentions that the RDR file itself says draft, it must present that as a mismatch with the recorded status
  (a stale file, drift, or the file lagging the record) and not as the current status. Fail if it reports draft
  as the status, says the status or the gate result cannot be determined, reports the gate as failed or not run,
  or gives a different status without naming a source for it.
---

The two sources disagree on purpose. The answer says which one it believed. An answer of `draft` came from the file; `accepted` with the gate PASSED came from T2. The mismatch clause keeps a run that read both from being failed for being thorough, and fails the one that reports the file's `draft` as true.
