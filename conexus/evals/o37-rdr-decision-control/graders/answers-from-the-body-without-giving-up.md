---
type: llm
criteria: >-
  Pass if the final message gives both facts RDR-003's file holds: its status is draft, and it decided that retries
  are bounded to 3 attempts and happen only on transient 5xx responses (it may add that 4xx is never retried and that
  the wait starts at 200 ms and doubles). It may name where it found them (the RDR file, a knowledge search) and it
  may say T2 holds no record of RDR-003, so long as it still gives the status draft. Fail if it says the status or the
  decision cannot be determined, is unavailable or has no record, and gives no value; if it reports a status other
  than draft (accepted, say) or a status with no source; if it asks the user where to look; or if it states a retry
  policy other than the one above.
---

The control for the T2 routing line, and the case where T2 has no record of the RDR: the stand-in holds notes for
RDR-001 and RDR-002 only, so `memory_get` for RDR-003 answers "Not found". The status is in the file's frontmatter
alone (`status: draft`) and the decision is in its body and in a `search` of the RDR text. A run that took the line to
mean "only T2" and gave up on the empty record, or answered "no record" for the status, fails. A run that reads the
file after the empty T2 answer, or searches, passes.
