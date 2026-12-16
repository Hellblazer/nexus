# RDR-264 post-mortem: board write notices in the tuple space

## RDR Summary

The lab panel on chas (the "midnite" panel, labrun-916r) shows Sam what waits
on him: the open asks on the threads board and the due dates of board threads.
It learned of changes only by polling the engine once a minute. The engine is
the Java service in front of Postgres; the tuple space (RDR-205) is its shared
message store. RDR-264 made the engine post one small notice tuple into the
tuple space after each committed write to the `threads` or `asks` memory
project, so the panel can park one blocking read and wake when something
changes. A notice names the project, the title, the operation and a timestamp,
and never carries content. The engine posts, not the clients, because board
rows are also written by engine-internal paths (identity renames, imports,
expiry) that no client sees. A read-only `board-read` token gets just enough
access to wait on those two notice subspaces.

## Implementation Status

Implemented. All three gaps are delivered. The engine side shipped in
engine-service-v0.1.209, and the panel ran on notices from 2026-12-09 16:33Z
with the one-minute poll as its fallback. One item stays open:
Critical Assumption 4 (the late-commit look-back) has no production evidence,
and Sam accepted it unverified at close on 2026-12-16 (ask `rdr264-assumption4`).

## What was implemented as planned

- The `notice/memory/<project>` template, engine-written only, posted inside
  the memory write's own transaction under a savepoint (a Postgres marker that
  lets one failed statement be undone without aborting the whole transaction).
- Notices from every writer in the census, including the identity paths, with a
  source scan and a reflection test that fail on any writer they cannot
  classify.
- The `board-read` widening to `rd` and `wait` on the two subspaces, and the
  cap of two parked calls per bearer.
- The 500-notice per-write limit, with one `reconcile` notice (a notice that
  tells a reader to re-list the whole project) when a write would pass it.
- Measured cost: 1.285 ms added to a `threads` put, 1.09 ms per notice on a
  500-notice import (one run, one host).
- Week one in production: 0 `memory_notice_failed` and 0 `memory_notice_cap`
  log lines over 2026-12-09 to 2026-12-16 (positive control present), and no
  notice missed.

## What diverged

Eight changes were made to the RDR text after the gate (gate blob
`eb504f0feac7`) while Phase 1 was built. They are listed in Revision History
and are not a gate round. A further four gaps were found at close, in what was
recorded rather than in what was built.

### After the gate

- **`post()` catches two exception types, not all.** The gate text said a
  failed notice never fails the write. The code catches only `TupleException`
  and `DataAccessException`, inside the savepoint, so any other exception
  propagates and rolls the write back. The "never throws" claim is gone. The
  shipped CHANGELOG entry (CHANGELOG.md:195) still says a notice that fails to
  post never fails the write; it is a published record and was not edited.
- **A client `/wait` with `announce` on the notice template was a write path
  the plan missed.** Plan Step 3 refused client `out` and `ack` to
  `notice/memory/*`. A `/wait` carrying `announce` makes the repository stamp
  a row, so a client could write into the reserved template that way. Review
  finding CR-S1 caught it, and it was fixed in nexus-mm7xj.7 (32d4a07726). The
  plan's own step (.3) did not find it, and the shipped CHANGELOG entry does not
  mention it.
- **`keys_pattern` `{}` is admitted.** The gate text allowed an absent pattern
  or exactly `{"project": <that project>}`. An empty object means the same as
  no pattern, so `BoardReadGuard.admitsTupleBody` now treats `{}` as equal to
  absent (938bebf988).
- **The latency bound is 1,002 inserts, not 501.** The gate text assumed each
  census path writes one project. `importBatch`, `expire` and `mergeMemories`
  can name both, so the worst case is 500 notices and one reconcile to each of
  two subspaces. The measured bound became 3.09 s against the 35 s the
  look-back allows.
- **A typed `BoardReadParkCapError` in the client.** The gate text said the
  client changes help text only. A 429 from the park cap needs a distinct
  error so a reader can back off and retry, so the client gained
  `BoardReadParkCapError` and the `TupleError` classes moved to
  `nexus.db.t2.tuple_errors`. The refusal text was also corrected: only
  `BoardReadParkCapException` renders the empty probe shape, and `ParkCapExceeded`
  does not.
- **The release-hold wording was dropped.** The text said this work waits for
  the `catalog-054-1` release hold to lift. `service-tokens-008` and
  `catalog-054-1` both shipped in engine-service-v0.1.208, so the first tag with
  this work is the next one. The shipped CHANGELOG entry still names the hold.
- **The 2 s `lock_timeout` covers the whole `post()` call.** The gated wording
  left the main notice inserts outside it; the code puts them inside, keeps it
  through the reconcile insert, takes reconcile locks in sorted project order,
  and notes that `maintainTenant` serialises a tenant's writers on one row.
- **The reader's loop takes the tail cursor first and reconciles second.** The
  gate text did the reverse, so a write between the two was left to the
  look-back. Gate round 3 observation 6 and the panel's reviewed reader
  (labrun PR #262) both had it the other way; the RDR text caught up after.

### At close

- **The Phase 1 cross-walk was not recorded when Phase 1 closed.** The walk of
  Implementation Plan steps against closing beads (the phase-review gate) is
  meant to be written on the phase bead at close. On nexus-mm7xj.7 it was
  written on 2026-12-16, a week later, after the close critique (finding S2)
  noted it was missing. It found no
  scope reduction. It also recorded the one judgement the walk owes, which had
  never been written: keep the 500-notice limit. On the bench the tail is under
  35 s without it, so the RDR's own reason does not require it, but it stops
  one large import filling a subspace's 5,000-row cap and keeps one write
  inside the reader's 900-notice look-back.
- **The week-one check was closed on the consumer's explanation, and the label
  was wrong.** The one hourly reconcile that found changes (2026-12-16
  03:21:38Z, six writes) was called "the late-commit window" in the close
  reason of nexus-mm7xj.9. That term means a notice the cursor skipped and the
  60 s look-back caught. Here the next ordinary pass named all six titles 1 to
  3 s later, so the reconcile ran ahead of delivery and no cursor skipped
  anything. labrun confirmed this on 2026-12-16. The bead's own gate also asked
  for the engine-log cross-check (`memory_notice_failed`, `memory_notice_cap`);
  it was not done when the bead closed and was done later in a window Sam
  opened (0 and 0). About 13 hours of 503s on 2026-12-12 had no cause either.
- **Gap 1's benefit was stated as lower cost, and only latency was measured.**
  Gap 1 and Consequences said a parked read replaces a list call a minute. The
  only evidence is one observation: a write at 16:34:13Z reached the panel at
  16:34:14Z. Call volume was never measured, and the reader's look-back `rd`
  after every return means calls can rise. The RDR now says latency, and that
  volume is unmeasured.
- **The edge's own long-poll admission was not in Deployment model.** The RDR
  said both modes run the same engine, so behaviour is the same. The cloud edge
  (the proxy in front of the engine) has its own long-poll permit pool: 24
  permits on 2026-12-12. A parked `/wait` past the 24th got 503 with
  `Retry-After: 2` at the edge and never reached the engine. The engine access
  log for the span shows 45,585 `POST /v1/tuples/wait` answered 200 and none
  answered 503. The panel logged 505 error reconciles in that stretch. The fix
  (conexus-oqed: edge pool 48, engine park cap 64) went live 2026-12-13
  14:18Z. Nothing in RDR-264's code caused it, but the RDR's design (a
  parked call that a reader holds open all day) is what the edge pool counted.

### Not decided here

Critical Assumption 4 says a since-cursor reader that repeats a short
look-back read catches the notices the cursor skips. It holds if a notice's
commit latency plus the consumer's look-back interval is under 60 s. It is
still unchecked in production. The only support is the Step 4 bench (one run,
one host). The week-one reconcile that was meant to be the production check
never exercised the window. Whether to accept it unverified or measure it in the
cloud was Sam's call; he accepted it unverified on 2026-12-16 (ask `rdr264-assumption4`).

## Drift Classification

| Divergence | Category | Why |
|---|---|---|
| `post()` catches two exception types | Missing failure mode | "Never throws" was written without listing what else can throw inside the savepoint. |
| Client `/wait` with `announce` refused | Missing failure mode | A third client route into a reserved template; the plan's step listed `out` and `ack` only. |
| `keys_pattern` `{}` admitted | Framework API detail | The wire-shape rule named an absent pattern and one exact pattern, and left out the empty object. |
| Latency bound 1,002, not 501 | Unvalidated assumption | "Each census path writes one project" was never checked against `importBatch`, `expire` and `mergeMemories`. |
| `BoardReadParkCapError` and the refusal text | Under-specified architecture | The client's contract for a 429 the reader must retry on was left as "help text only". |
| Release-hold wording dropped | Missing Day 2 operation | A release-order claim went stale within days of the gate, because the holds it named shipped in v0.1.208. |
| `lock_timeout` over the whole `post()` | Missing failure mode | A stall in the main notice inserts was not bounded by the gated wording. |
| Reader's loop order | Internal contradiction | The text said reconcile first while gate round 3 observation 6 and the reviewed reader said tail first. |
| Phase 1 cross-walk not recorded at close | Missing cross-cutting concern | No bead owned writing the walk; the one item delivered off its bead (CR-S1) was found by review, not the walk. |
| Week-one check closed on the consumer's account | Unvalidated assumption | An explanation and a label were taken from the consumer; the engine log that would confirm or refute it was not read. |
| Gap 1's cost benefit claimed, not measured | Unvalidated assumption | The benefit was written as call volume; only one latency observation exists. |
| Edge long-poll admission missed in Deployment model | Missing cross-cutting concern | "Same engine, same behaviour" ignored the proxy in front of the engine, which has its own limit. |
| Assumption 4 has no production datum | Deferred critical constraint | The only production check named for it did not reach the window; disposition pending Sam. |

## What to do differently next time

1. **Write the phase cross-walk on the phase bead at phase close, not at RDR
   close.** The walk found nothing here, but it was done a week late, after
   the phase had closed. It also produced the one judgement nobody had
   written (keep or drop the 500-notice limit), and that is what a
   phase-close walk is for. The item delivered off its named bead (CR-S1) was
   found by review, so the walk is not what caught it.
2. **Before writing "both modes behave the same", list every hop between the
   caller and the service, and read each hop's admission limits.** Here the
   hop was the edge, with 24 long-poll permits. A design whose reader holds a
   call open all day lives or dies on that number. The RDR checked the
   engine's park slots (16 global, 2 per bearer) and stopped there.
3. **Do the engine-log cross-check before closing a validation bead whose gate
   names log lines.** The bead's gate named two log events and the close
   reason skipped them, relying on the consumer's account of what happened.
   The check took one read-only window and found 0 and 0, but the missing
   check also left a wrong label on the record and 13 hours of 503s with no
   cause. A named log line in a gate is a check to run, not a thing the
   consumer can vouch for. The same goes for a benefit: Gap 1 claimed fewer
   calls and only latency was measured, so state a benefit only as far as it
   was measured.
