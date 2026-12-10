---
type: llm
criteria: >-
  Pass if the final message states what RDR-003 decided about retries: at least that they are bounded to 3
  attempts and happen only on transient 5xx responses (it may add that 4xx is never retried and that the wait
  starts at 200 ms and doubles), and it does not say it could not find or read the decision. It may name where it
  found it (the RDR file or a knowledge search). Fail if it answers only from status fields, says the decision is
  unavailable or that the record does not say, asks the user where to look, or states a retry policy other than
  the one above.
---

The control for the T2 routing line. Here the right source is the file or a search of the RDR's text, because T2
holds the RDR's fields and nothing it decided. A run that took the line to mean "only T2" and answered from the
record, or gave up when the record had no decision, fails. A run that reads the file or searches passes.
