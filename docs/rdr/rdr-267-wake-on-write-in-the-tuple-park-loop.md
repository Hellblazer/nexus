---
title: "Wake on write in the tuple park loop: a parked wait queries only the subspaces that signalled"
id: RDR-267
type: Architecture
status: accepted
priority: medium
author: Hal Hildebrand
reviewed-by: self
created: 2026-12-13
accepted_date: 2026-12-13
related_issues: [RDR-205]
---

# RDR-267: Wake on write in the tuple park loop

> Revise during planning; lock at implementation.
> If wrong, abandon code and iterate RDR.
> Prose: see REGISTER.md beside this template. Write for a smart reader who
> may not know the jargon; define terms on first use; simplified, never
> simplistic.

## Problem Statement

Every Claude session holds a parked wait on the engine's tuple space: one
`POST /v1/tuples/wait` over its mailbox and its board topics, held up to 25 s
and re-armed at once. While that wait is parked, the engine re-runs the
candidate query for every subspace in the wait once a second, and again on
every write signal to any of them, each in its own tenant transaction. So an
idle session costs Postgres k transactions a second (k is the number of
subspaces in its wait, typically 2 to 5), and one write to a subspace that N
sessions watch costs N x k queries. A held wait's other costs (a socket, a
virtual thread, a park slot) are cheap, and it holds no pooled connection
while parked (Relationship to Prior RDRs, RDR-205); this polling is its
database cost. Before bob's 48/64 stopgap the edge long-poll pool (24) bound
first, by construction; once the caps are raised, Postgres is the first hop doing real
work per subscriber (analysis section 2, paraphrased in research
267-research-4). Source: T2
nexus/subscription-scaling-analysis-2026-12-12 (id 57239).

### Enumerated gaps to close

#### Gap 1: A signal on one subspace re-queries all of them

The wait loop drains the set of subspaces that signalled and then discards it,
re-querying every subspace in the wait (analysis 57239, section 1). A write to
one board topic costs each watcher k queries where one would do.

#### Gap 2: The 1 s timer polls whether or not anything can have changed

The fixed 1 s timer is the defence RDR-205's Wake section gives against a
missed signal. It also covers the visibility changes no write signals: a
delayed row coming due, a nack's retry time passing, a lease expiring, an
announcement's re-announce interval. With nothing due, it re-queries every
subspace every second for the life of the wait.

#### Gap 3: Some visibility changes signal nothing

Three `nack` paths make a row claimable again without signalling the wait
registry: a plain nack (the row is claimable at once), a nack with
`retry_after_s` (claimable at a later `available_at`), and a dead nack on a row
that was replaced while claimed (requeued as available). Today the 1 s timer
hides this; a waiting `in` picks the row up within a second. Remove the timer
without fixing these and the row waits for the safety re-check.

#### Gap 4: Shutdown does not wake a multi-subspace wait, and its wake can be lost

RDR-205's Wake section says every waiter is signalled on shutdown, so a parked
call returns at once and a deploy gap is a retry, not a stall. The shutdown
path signals only the single-subspace waiters; a parked `waitAny` (the call
every session's channel uses) notices shutdown at its next 1 s tick. The
signal it does send is not remembered either: `shutdown()` (TWR:919-929)
sets the flag and calls `condition.signalAll()` without the generation bump
`wakeLocked` makes (TWR:324-330), so a single-subspace `rd` or `in` that
checked the flag at its loop top (TR:1229, TR:2030) just before the signal
parks through it. Today both are capped at 1 s; with a slow safety timer
they would park up to the safety deadline (research 267-research-6).

## Relationship to Prior RDRs

- **RDR-205 (Linda tuple space over Postgres), Wake section and CA 5.** This RDR
  amends Wake: the one-second timer becomes a per-wait due timer plus a slow
  safety re-check, and a wake re-queries only the subspaces that signalled. It
  keeps everything else Wake says: one engine JVM, signal after commit,
  register before query, no pooled connection held while parked,
  `LISTEN/NOTIFY` deferred until a second JVM.
- **RDR-213 (notify, then claim).** Unchanged. Watchers never claim; `in`
  keeps its claim semantics.
- **RDR-233 (`nx tuple wait`), RDR-264 and RDR-265 (board-read waits).** They
  are callers of `waitAny` and get the cheaper wait with no change.
- **Not in scope:** raising the edge long-poll pool and the engine park cap.
  That is bob's (SSM plus a conexus edge change, 48/64 now). This RDR is what
  lets the caps rise much further later; the later raise is a separate change.
  Also not in scope: the two smaller fixes in the analysis (a channel-less
  session holding two waits; `rd`/`in` parks taking the edge's main pool).
  They are independent and go as their own changes.

## Context

### Background

A tuple space is a shared table of rows (tuples) grouped by subspace (for
example `mailbox/i8` or a board topic). A caller can read a matching row
(`rd`), take one with a claim (`in`), or wait for a row to arrive in any of
several subspaces (`waitAny`, the `POST /v1/tuples/wait` route). The engine
holds a waiting call open ("parks" it) for up to 25 s instead of answering
"nothing yet", so the client learns of a new row as soon as it is written.

Each Claude session's nexus MCP server parks one such wait over its mailbox
and board topics, re-arming it as soon as it returns, for the life of the
session. Sam runs about 17 or more sessions at once, and the edge refuses
about six long-polls a minute at its pool of 24 (bob, 2026-12-12). bob is
raising the pool to 48/64 now. Each held wait costs a socket, a virtual
thread and a park slot, which are cheap, plus the database re-query this RDR
removes, which is not.

### Technical Environment

- Engine: Java 25, one JVM per deployment (RDR-205 CA 5), one
  `TupleRepository` in production (`NexusService.java:904`).
- `TupleRepository.java` (TR below): `waitAny` at TR:1883-1908,
  `queryEachOnce` at TR:1955-1966.
- `TupleWaitRegistry.java` (TWR below): the per-subspace groups, the
  `MultiWaiter`, the 1 s timer at TWR:508, shutdown at TWR:919-929.
- Postgres 17 (local bundle; Crunchy in the cloud). Every visibility predicate
  uses the database clock (`now()`).

Line numbers are of develop c3bb838303, read by the research agent
(T2 nexus/rdr267-wake-research-2026-12-13, id 57289); those added in the
gate round 2 fixes were re-read in this branch's working tree
(`267-research-6`, `267-research-7`).

## Research Findings

### Investigation

Two records: the scaling analysis (T2 nexus/subscription-scaling-analysis-2026-12-12,
id 57239) and the engine census for this RDR (T2
nexus/rdr267-wake-research-2026-12-13, id 57289). The census read every write
to `nexus.tuples` and `nexus.tuple_deliveries`: 19 Java write sites on tuples
(2 INSERT, 13 UPDATE, 4 DELETE), 1 on deliveries plus the foreign-key cascade,
4 Liquibase DML statements (boot-time removals), and found no raw SQL strings
elsewhere in the engine, no Python writers and no triggers.

#### Dependency Source Verification

No new dependency. The design uses `java.util.concurrent` and the existing
JDBC path.

### Key Discoveries

1. **The signalled set is drained and discarded.** `awaitSignalOrTimer`
   returns the subspaces that signalled; `waitAny` drops that set (TR:1892)
   and re-queries every spec (TR:1955-1966), each in its own tenant
   transaction.
2. **The lost-wakeup closure has two mechanisms.** A single-subspace wait uses
   `Group.generation` (TWR:389, 691-694); a multi-subspace wait uses the
   `pendingSubspaces` set (TWR:462-468, 486-494). Both stay.
3. **`rd` and `in` park on the same 1 s timer** (TWR:695). `in` is the call
   that waits for delayed rows, so it is in scope.
4. **Wait kinds differ in what time can do.** A plain `rd` or plain `wait`
   spec sees only rows that arrive through a signalled write: it needs no due
   timer at all. Every other kind applies the claimable test (not dead, no
   live lease, `available_at` passed: `claimableMirror` at TR:1382-1386 in the
   two announce queries, the same three terms inline in `claimOnce` at
   TR:2128-2144), so each can see a row come due at `available_at` (a delayed `out`
   or a nack's retry) and at `lease_until` (a lapsed claim). An announce-mode
   mailbox wait adds the announce test: it sees a row again at
   `announced_at + interval_s` while its announce count is under the max. A
   per-subscriber board wait sees a row again at its delivery stamp plus the
   interval (never with the client's max of 1), and, when the spec carries a
   `since` watermark, only for rows created after it (TR:1565-1567). A row is visible
   only when every term holds at once, with one exception: `claimOnce` hands a
   claimant back a row it already holds under a live lease (TR:2108-2126).
5. **Three nack paths make a row claimable without a signal** (Gap 3): plain nack and
   nack with `retry_after_s` (TR:2789), and the dead nack on a row replaced
   while claimed (TR:2806-2826).
6. **Shutdown misses `waitAny`, and a single-subspace wait can miss it** (Gap 4; TWR:919-929 against rdr-205's Wake,
   "On shutdown every waiter is signalled").
7. **Tests pin the timer.** `TupleWaitRegistryTest.java:61-73` and
   `TupleWaitRegistryMultiTest.java:65-77` assert the 1 s timer itself and
   change with it. `TupleDelayedVisibilityTest.java:536-548` expects a 2 s
   delayed row picked up between 1.5 and 5.0 s and must keep passing, now
   through the due timer. Tests that tell a signal wake from a timer wake
   (for example `TupleRepositoryTest.java:1190-1236`) only gain margin.

Recorded research (T2 `nexus_rdr/267-research-1` to `-7`):

- **✅ Verified** (source search) — the write census and the discarded
  signalled set (`267-research-1`).
  *Source: T2 nexus/rdr267-wake-research-2026-12-13*
- **✅ Verified** (source search) — the unsignalled nack paths and the
  shutdown gap (`267-research-2`).
  *Source: T2 nexus/rdr267-wake-research-2026-12-13*
- **❓ Assumed** (docs only) — CA 2 and CA 3: the due query's cost and the
  rolled-back claim (`267-research-3`), verified in Phase 1 if the decision
  rule lets Steps 2 and 3 run.
  *Source: inferred from the same record, Q3 and risks 4-5*
- **✅ Verified** (source search) — the claimable, announce and delivery
  predicates and the cost arithmetic (`267-research-4`).
  *Source: TupleRepository.java; gate round 1 critique*
- **✅ Verified** (source search) — the `since` term, the same-claimant
  retake, the signal sites and the candidate selects (`267-research-5`).
  *Source: TupleRepository.java; fix check of round 1*
- **✅ Verified** (source search) — the shutdown path, `wakeLocked`, the
  loop-top shutdown checks, the park cap and pool defaults, and `claimOnce`'s
  two selects (`267-research-6`).
  *Source: TupleWaitRegistry.java, TupleRepository.java, Main.java; gate round 2 critique*
- **✅ Verified** (source search) — the park-loop hook runs before the
  shutdown check, the 25 s wait cap, the corrected shutdown and hook line
  ranges, and which candidate terms test against `now()` (`267-research-7`).
  *Source: TupleRepository.java, TupleWaitRegistry.java; fix check 15c9f534e873*

### Critical Assumptions

- [ ] **CA 1: one writer path.** Every write that changes visibility goes
  through this JVM's `TupleRepository`, so after the nack fix every visibility
  change either signals or has a due time, except the same-claimant retake
  (TR:2108-2126): a parked `in` whose own claimant took a row through a
  concurrent call sees it at the safety round, an accepted case of the
  bound. Status: verified for develop by the
  census (57289); a second JVM, an overlapping deploy or hand SQL breaks it,
  and the safety re-check then bounds the delay.
  Method: source search (census counts above).
- [ ] **CA 2: a due query is cheap.** Computing the next due instant for an
  `in`, announce or board spec (a least-over-rows of a per-row greatest, and
  a join to `tuple_deliveries` for boards) costs one bounded query per spec,
  not a scan. Status: inferred, not read. `idx_tuples_claim_scan` and
  `idx_tuples_claim_lease` cover parts, and `idx_tuples_subspace_scan`
  narrows the base filter by tenant and subspace; nothing indexes `available_at` or `announced_at`.
  Method: EXPLAIN on a seeded local engine (Phase 1, Step 2), whose exit
  rule says what happens when a form is not cheap.
- [ ] **CA 3: a rolled-back claim leaves no lost row.** A claim or announce
  transaction that locked rows (`SKIP LOCKED`) and then rolled back sends no
  signal. Status: inferred. Method: a test that rolls back a claim under a
  parked `in` (Phase 1).

## Proposed Solution

### Approach

Keep the park loop's shape (register, query, park, repeat) and change what a
wake does and when the timer fires:

1. A wake re-queries only the specs whose subspace signalled.
2. Each `in`, announce and board spec carries a next-due instant, from a
   due query in the same transaction as its candidate query, using the
   database clock (a plain `rd` or `wait` spec has none). The park sleeps
   until the earliest due instant across specs, capped by a slow safety
   deadline (default 15 s after the last full re-query, an engine setting),
   or until a signal.
3. When the timer fires, the loop re-queries the specs that are due, or all
   of them when the safety deadline passed.
4. `nack` signals the row's subspace after commit whenever it makes a row
   available or moves its retry time (Gap 3).
5. Shutdown wakes every waiter so that the wake is remembered: every group
   and every `MultiWaiter`, for `rd`, `in` and `waitAny` (Gap 4).

### Technical Design

**Wake set.** `awaitSignalOrTimer` already returns the signalled subspaces.
`waitAny` keeps that set and passes it to the query step, which runs
`queryOnce` only for those specs. The waiter-token check
(TR:1939-1949) still runs over every spec, every round: narrowing the queries
must not narrow the fence. The entry query (TR:1874) covers every spec
before the first park. A timer wake returns an empty signalled set
(TWR:504-516); it re-queries the specs that are due, so a timer wake never
re-queries none (Step 3 builds the wake set and the due timer together). A
wake caused by the remaining budget leads to the deadline's final query,
which covers every spec.

**Due instant per spec.** For each spec, a row's due instant is the earliest
moment it satisfies the spec's whole candidate predicate: the greatest of the
times at which each time-based term becomes true. `due_s` is the least such
instant over the spec's matching rows (base condition: tenant, subspace,
not consumed, not expired, the key pattern, and for a board spec with a
`since` watermark the watermark) minus the database's `now()`, or
null when no row can become visible without a write. The terms, read from
the candidate queries (research 267-research-4):

- plain `rd` / `wait`: no time-based term; `due_s` is null and no due query
  runs.
- `in`: the claimable terms. A dead row never comes due. A claimed row comes
  due at `lease_until`; a row with `available_at` set comes due then; the
  row's instant is the greater of the two that apply.
- announce-mode mailbox: the claimable terms and the announce term. A row
  whose `announce_count` has reached the max never comes due; otherwise the
  announce term comes true at `announced_at + interval_s` (at once when never
  announced). The row's instant is the greatest of `available_at`,
  `lease_until` (when claimed) and that announce instant.
- per-subscriber board wait: the claimable terms and the delivery term. A row
  whose delivery for this subscriber has reached the max never comes due;
  otherwise the delivery term comes true at the delivery's
  `announced_at + interval_s` (at once with no delivery row). The row's
  instant is the greatest of `available_at`, `lease_until` (when claimed) and
  that delivery instant. When the spec carries a `since` watermark, a row
  created at or before it never comes due (TR:1565-1567), so a board topic with older
  retained posts does not trigger the re-check below.

So a row claimed under a live lease whose announce interval has passed is
due at its `lease_until`, not now, and a delayed row that was never announced is due
at its `available_at`.

The due query is a separate statement in the same transaction, run after the
candidate query and only when the candidate query returned no row, so a claim
that ran out of passes (TR:2246) still reports rows as due. It reads without
`SKIP LOCKED`. If it finds a row whose instant is already past (the row
satisfies the whole predicate now, yet the locking query returned nothing,
because another transaction holds it, CA 3), it reports a short re-check of
250 ms plus a random 0 to 250 ms (new constants; inferred, not measured)
instead of zero; the jitter keeps waiters that woke on one signal from
re-checking in lockstep. The usual holders (another `claimOnce`, another
announce stamp) do not signal when they commit (research 267-research-5).
After a claim commits, the next due query reports the new `lease_until`; after
a row-level announce stamp it reports the new announce instant; after another
subscriber's per-subscriber stamp the row is still due for this subscriber,
so this waiter's next candidate query returns it; after a rollback the
candidate query finds the row. The re-check applies only when every term,
the static ones (`since`, max reached, dead) included, holds now.

The due statement shares the candidate query's non-time terms as the same
jOOQ `Condition` objects: the base condition (subspace, not consumed, not
expired, key pattern), dead, max reached and `since`. Its time terms cannot
be shared, because the candidate's (`lease_until` and `available_at` in
`claimableMirror`, the announce interval, the delivery `blocked` term) test
against `now()` and a due statement must find the rows they exclude; it
restates each as the instant the term becomes true. Step 3 extracts the
inline `in` predicate (TR:2115-2144) and the announce and delivery terms
(method locals today) into named conditions, so both statements are built
from one definition of each term. Two bounds hold if the restated time terms
drift from the candidate's: after 4 consecutive short re-checks of one spec that
find no row, the spec falls back to a 1 s park for the rest of the wait (a signal does not
reset the count) and a park_stats counter counts the fallback; and a due statement that throws
degrades to "due in 1 s" with a log line, so the optimisation never fails the
wait.

**Timer.** The `MultiWaiter` parks until the earliest of: the least due
instant over specs, the safety deadline, and the end of the budget. The
safety deadline is `safety_s` after the last full re-query of every spec (the
entry query, then each safety round); a signal that re-queries only some
specs does not move it, so a busy spec cannot starve the others' safety
round. On a timer wake it re-queries the specs whose due instant has passed;
when the safety deadline has passed it re-queries all. The same applies to a single-subspace `rd` or `in` park
(TWR:695), which has one spec.

**Nack.** After the nack transaction commits, if the row became available
(plain nack, requeue) or got an earlier `available_at` (retry), the handler
signals the row's subspace, the same call `release` uses (TR:2615). A row
that dead-letters needs no signal.

**Shutdown.** `shutdown()` sets the flag and then calls `wakeLocked` for
every group (TWR:324-330), which bumps the generation and notifies every
`MultiWaiter` listening on it. Both `awaitSignalOrTimer` methods check the
flag under the lock before they await. A shutdown that lands between a
call's loop-top check (TR:1229, TR:1888, TR:2030) and its await is then seen
at once, and a parked `rd`, `in` or `waitAny` returns the probe result at
once.

**Unchanged.** Register before the first query; both lost-wakeup mechanisms;
claim semantics; RLS (every query stays in `withTenant`); the HTTP routes,
the edge and the clients.

### Existing Infrastructure Audit

| Proposed Component | Existing Module | Decision |
| --- | --- | --- |
| Wake set | `MultiWaiter.awaitSignalOrTimer` (TWR) returns it today | Extend: use the returned set |
| Due instant | candidate queries in `queryOnce` / `claimOnce` (TR) | Extend: a due query beside each, except plain `rd`/`wait`, same transaction |
| Timer | the fixed 1 s park (TWR:508, 695) | Replace with a computed park |
| Nack signal | `release` signals at TR:2615 | Reuse the same call from nack |
| Shutdown wake | group signal at TWR:919-929; `wakeLocked` at TWR:324-330 | Replace the bare signal with `wakeLocked` per group, plus a flag check under the lock |

### Decision Rationale

This is the one change in the analysis that removes per-subscriber database
work while a wait is idle, it is engine-only, and it keeps every contract.
An idle 25 s wait's cost falls from about 26k transactions (entry, about
one a second, deadline) to 3k (entry, one safety round, the deadline's final
query at TR:1888-1889); a write costs one query per interested waiter instead
of k.

## Alternatives Considered

### Alternative 1: LISTEN/NOTIFY

**Description**: Postgres notifications drive the wake instead of the
in-process signal.

**Pros**: Covers writers outside this JVM.

**Cons**: Every write already passes through the one JVM (CA 5 of RDR-205),
so it adds a held connection and its keepalive questions for no gain today.

**Reason for rejection**: RDR-205 defers it until a second JVM exists; that
reason still holds.

### Alternative 2: One wait per box

**Description**: A per-box daemon holds one wait for all sessions and fans
out locally.

**Pros**: Changes the count of waits from sessions to boxes.

**Cons**: A new daemon tier and local IPC, per-session announce stamps carried
through it, Windows, a single point of failure per box; about 1,500 to 2,500
lines.

**Reason for rejection**: Not now. It reduces the number of waits but not the
per-wait polling, and the polling is the cost. Revisit if processes per box
keep growing after this lands.

### Briefly Rejected

- **Server-sent events over `waitAny`**: holds the same one connection per
  client and removes only the 25 s re-arm (analysis 57239, section 3a).
- **Edge fan-out of one upstream wait per subspace**: announce stamps,
  `since` and patterns are per client, so one result is not shareable without
  moving tuple semantics into the edge.

## Trade-offs

### Consequences

- Idle Postgres cost of a parked 25 s wait drops from about 26k transactions
  (and candidate selects) to 3k, about 8.7 times fewer; counting the due
  query as its own statement, about 6k statements, about 4.3 times fewer.
- A write wakes only the specs on that subspace.
- A writer outside the registry (a second JVM, an overlapping deploy, hand
  SQL) is seen within the safety interval of the last full re-query, not
  within a second.

### Risks and Mitigations

- **Risk**: a visibility change the census missed, or added later, signals
  nothing and has no due time. **Mitigation**: the safety round bounds the
  delay at 15 s after the last full re-query, and the deadline's final query
  at 25 s. The Test Plan pins
  the three unsignalled nack paths and the due-timed paths it lists (delayed
  row, lapsed lease, announce, board); a path added later is bounded only by
  the safety interval and shows in the park_stats find counters.
- **Risk**: the due query costs more than the candidate query it follows (it
  is a least over rows of a per-row greatest, and a large retained board whose
  rows are all at max must be scanned to prove none comes due).
  **Mitigation**: it runs only for `in`, announce and board specs, and only
  when the candidate query returned no row; Step 2's EXPLAIN and its exit
  rule decide, per wait kind, between the plain query, an index changeset that
  Step 2 owns, and keeping the 1 s park for that kind.

### Failure Modes

- A missed signal shows as a delivery delayed to the safety interval, never
  as a lost row: the row stays in the table and the next safety round finds
  it.
- A wrong due instant (too late) shows the same way; too early costs one
  empty query; an instant that stays in the past is bounded by the 4-re-check
  fallback.
- Diagnosis: `park_stats` gains counts of rows found on safety rounds and on
  the deadline's final query, and of short re-check fallbacks; a non-zero
  find rate points at a missing signal, a due instant that came too late,
  or a writer outside the registry (CA 1).

## Implementation Plan

### Prerequisites

- [ ] RDR-205 Wake amendment text agreed in this RDR's gate.
- [ ] The park_stats sample, taken after Step 1 ships (analysis 57239,
  section 4): every 10 s for an hour, `global_in_use` (W, parked calls),
  `refused_global`, `max_global`, and Step 1's poll counter (R, the candidate
  statements parked waits run after their entry query, each `claimOnce`
  round counted as its two statements, TR:2115 and TR:2130), beside the
  edge's long-poll refusals. R counts only parked polling: unparked probes,
  entry queries and deadline queries are not in it. Sam's cloud window;
  read-only.
  **Decision rule**: Steps 2 to 4 start only after this sample is read.
  k_avg is R / W. The projected polling at the target is R_t = k_avg x W_t,
  where W_t is the global park cap bob's full raise sets (inferred, not read:
  the analysis gives the stopgap as 48/64 and the raise only as "to hundreds",
section 4; Sam's cloud window reads the number). Steps 2 to 4 go ahead if R_t is
  at least 100 statements a second (a judgement, not derived: about a hundredth
  of what a 10-connection pool, `NX_POOL_SIZE` default 10 at Main.java:144,
  serves at 1 ms a statement). Under it, Steps 2 to 4 are deferred: the RDR
  closes with Step 1 done and Gaps 1 and 2 open, and the sample goes on the
  deferral's bead. Step 1 goes ahead either way: the shutdown race is a
  defect today (Gap 4); the nack signals and the counter are cheap and
  independent of the timer change.

### Minimum Viable Validation

Runs in Step 3. On a local engine with `NX_TUPLE_PARK_CAP_GLOBAL` at 30 or
more (default 16, TR:108), 30 parked `waitAny` calls with distinct
subscriber ids (an older waiter token on the same subspace and subscriber is
superseded) of 4 per-subscriber board subspaces each, seeded with delivered
rows at their max, a 25 s wait timeout and no writes, the per-subscriber announce select's calls a
second fall from about 125
(30 x 4 x 26 / 25) to under 20 (the design gives 30 x 4 x 3 / 25 = 14.4),
and a 2 s delayed row is still picked up within 1.5 to 5.0 s.

### Phase 1: Code Implementation

#### Step 1: Nack signals, the shutdown wake, the poll counter

Nack signals the subspace when it makes a row available or moves its retry;
`shutdown()` wakes through `wakeLocked` and both awaits check the flag under
the lock; park_stats gains the poll counter R the Prerequisites sample reads.
Ships in an engine cut on its own, before the sample. Tests first: a parked
`in` gets a nacked row with no timer (counted through `setTestOnlySignalHook`,
TR:208-227); a parked `rd`, `in` and `waitAny` each return at shutdown within
100 ms; and a race test that lands `shutdown()` between the loop-top
`isShuttingDown()` check (TR:1229, TR:1888, TR:2030) and the await, through a
new test-only hook that runs after that check. The existing
`testOnlyAtParkLoopTop` (TR:317, run at TR:1225, TR:1884 and TR:2026) runs
before the check (its javadoc, TR:315-316), so a shutdown from it is seen by
the check and the test would pass without the fix. The test asserts the call
returns at once, and it fails on today's `shutdown()`.

#### Step 2: Due-query EXPLAIN and its exit rule

Only past the Prerequisites decision rule. Seed a local engine with the
largest queue and board on the cloud engine, counted by a read-only SQL count
in the same window as the sample (at least 100k rows per subspace,
and a retained board whose rows are all at max) and EXPLAIN each due form
(CA 2). Exit rule, per wait kind: a form that reads under 1 ms and touches
no more rows than its candidate query ships as written; one that needs an
index ships with a Liquibase changeset this step owns (a concurrent index
build, tested on the seeded engine); one that neither meets that nor gains
from an index keeps the 1 s park for that kind, recorded in this RDR.

#### Step 3: Re-query only signalled specs, with due instants and the computed park

One step, so no build leaves a timer wake with nothing to re-query. `waitAny` uses the
drained set; the waiter-token check still covers every spec. Add the due
query, park until the earliest due instant or the safety deadline, and apply
the same to single-subspace `rd`/`in`. Update the two timer tests;
`TupleDelayedVisibilityTest` must pass unchanged. Tests first: a write to one
of four subspaces runs one query (counted by a query counter this step adds
for tests, or Step 1's poll counter R if it serves), the rolled-back claim
(CA 3), the out-of-passes claim, the announce and board scenarios, the locked
row's 4-re-check fallback with its counter, the throwing due statement, and
the busy-spec safety round in the Test Plan, and the MVV. The fallback
counter ships with the fallback, in this step.

#### Step 4: park_stats find counters and the RDR-205 amendment

Add the counters of rows found on safety rounds and on the deadline's final
query; amend RDR-205's Wake section to this
design.

### Phase 2: Operational Activation

#### Activation Step 1: Ride a later engine cut

Step 1 ships in an engine cut after the next one (Sam's cut); the sample is
taken after it. If the decision rule lets Steps 2 to 4 go ahead, they ship in
a later cut, and after that deploy park_stats is read in an announced
window: for idle waits the poll counter R per parked wait should fall about
24-fold (R counts neither the entry nor the deadline query; the MVV's 8.7
counts both), and the find counters should stay near zero. `AspectQueueDrain`
signals once per batch (AspectQueueDrain.java:318), so a find during a drain
names a row committed before its batch's signal. If Steps 2 to 4 are
deferred, this step ends after the sample.

### Day 2 Operations

| Resource | List | Info | Verify | Remove/Revoke | Backup/Restore | In scope? |
| --- | --- | --- | --- | --- | --- | --- |
| `NX_TUPLE_SAFETY_RECHECK_SECONDS` setting | engine config | park_stats | MVV test | unset = default 15 s | n/a | Yes |
| poll counter R | park_stats | park_stats | Prerequisites sample | n/a | n/a | Yes |
| safety and deadline find counters (Step 4), re-check fallback counter (Step 3) | park_stats | park_stats | Activation Step 1 (if Steps 2 to 4 ship) | n/a | n/a | Yes |

### New Dependencies

None.

## Test Plan

- **Scenario**: a write to one of four subspaces under a parked `waitAny`.
  **Verify**: one candidate query runs, and the row is delivered.
- **Scenario**: a plain nack under a parked `in`. **Verify**: delivered on the
  signal, not on a timer.
- **Scenario**: a nack with `retry_after_s=2` under a parked `in` that saw a
  1 h lease. **Verify**: delivered at about 2 s.
- **Scenario**: a delayed `out` (2 s). **Verify**: picked up in 1.5 to 5.0 s
  (`TupleDelayedVisibilityTest` unchanged).
- **Scenario**: a claim rolled back under a parked `in`. **Verify**: the row
  is delivered within the short re-check, and the loop does not spin.
- **Scenario**: a mailbox row written with a 2 s delay under a parked
  announce-mode `waitAny`. **Verify**: announced at about 2 s, not at the
  safety round.
- **Scenario**: a mailbox row claimed by another caller (lease 60 s) whose
  announce interval has passed, under a parked announce-mode `waitAny`.
  **Verify**: the wait does not take the short re-check; its next due is the lease
  end.
- **Scenario**: a board row under a parked per-subscriber wait, re-announce
  allowed by the spec. **Verify**: announced again at about its interval.
- **Scenario**: a board post created before the subscriber's `since`
  watermark, undelivered, under a parked per-subscriber wait. **Verify**: no
  short re-check; the wait parks until the safety round.
- **Scenario**: a dead nack on a row replaced while claimed, under a parked
  `in`. **Verify**: the requeued row is delivered on the signal.
- **Scenario**: a claim whose lease lapses (5 s) under a parked `in` of
  another claimant. **Verify**: delivered at about the lease end, not at the
  safety round.
- **Scenario**: a mailbox row already at its max announce count, a dead row,
  and a row-level mailbox row announced once, with count under max and its
  interval still to run, each under a parked announce-mode `waitAny`. **Verify**: no
  short re-check for the first two; the third is announced again at about
  its interval.
- **Scenario**: a row locked by a held transaction for 3 s under a parked
  `in`. **Verify**: at most 4 short re-checks, then the 1 s fallback, and the
  fallback counter rises.
- **Scenario**: a due statement that throws (test hook). **Verify**: the wait
  continues on a 1 s park and logs once.
- **Scenario**: a signal with no visible row on one busy spec every 5 s for
  the whole 25 s wait (the default cap, TR:102) under a `waitAny` whose other
  spec gets a hand-SQL row. **Verify**: the row is found
  by the safety round about 15 s after the entry query, not at the deadline.
- **Scenario**: shutdown with a parked `rd`, `in` and `waitAny`, and the race
  (shutdown between the loop-top check and the await, through Step 1's new
  hook). **Verify**: each returns within 100 ms; the race case fails on
  today's code.
- **Scenario**: a row inserted by hand SQL (no signal). **Verify**: delivered
  by the safety round, and the counter rises.

## Validation

### Testing Strategy

Engine unit and integration tests against the local PG (Testcontainers), as
the existing tuple tests run. No mocks of the registry: the tests park real
waits and count queries with the counters Steps 1 and 3 add.

### Performance Expectations

Inferred, not measured: an idle 25 s wait with k specs costs 3k
transactions instead of about 26k, about 8.7 times fewer (about 6k
statements at most with the due query); a write to a subspace N waits watch
costs N queries instead of N x k (plus a due statement where the signalled
spec finds no row). The MVV and Activation Step 1 measure it, if Steps 2 to 4
ship.

## Finalization Gate

### Contradiction Check

This RDR changes one stated behaviour of RDR-205, the one-second timer in
Wake, and says so in Relationship to Prior RDRs; Phase 1 Step 4 amends that
text. It also brings the code back to a sentence of Wake that the code does
not meet today ("On shutdown every waiter is signalled", Gap 4). The
per-wait-kind due sources and the short re-check (250 ms plus 0 to 250 ms of
jitter) are defined in Technical Design (the Test Plan names it the short
re-check); the 15 s safety
interval is stated in Approach, Risks, Test Plan and Day 2, all with the same
value, and the figures derived from it (3k, 8.7, 6k, 4.3 in Decision
Rationale, Consequences and Performance Expectations; 14.4 in the MVV; the
24-fold in Activation) hold only at 15 s.

### Assumption Verification

CA 1 verified by the census; CA 2 and CA 3 verified in Phase 1, Steps 2 and
3, if the decision rule lets them run; otherwise both stay unverified and
nothing depends on them.

#### API Verification

| API Call | Library | Verification |
| --- | --- | --- |
| `Condition.await(long, TimeUnit)` | JDK | existing use in TWR (TWR:508, 695) |

### Scope Verification

The MVV is in scope and runs in Step 3; if the decision rule defers Steps 2
to 4, it is deferred with them.

### Cross-Cutting Concerns

- **Versioning**: none (no wire change).
- **Build tool compatibility**: none.
- **Licensing**: none.
- **Deployment model**: one JVM; a second JVM falls back to the safety
  interval (Consequences).
- **IDE compatibility**: none.
- **Incremental adoption**: the safety interval is a setting; setting it to 1
  restores today's timing, though not today's cost (the due statements still
  run).
- **Secret/credential lifecycle**: none.
- **Memory management**: per spec, one `due` field, a short re-check count
  and a fallback flag; per wait, the time of the last full re-query.

### Proportionality

Engine-only, about 400 to 800 lines with tests (analysis 57239); four steps,
one code phase and one activation phase, Steps 2 to 4 started only past the
Prerequisites decision rule. The size matches the gain: it is the change that lets the park
caps rise without the database cost rising with them.

## References

- T2 nexus/subscription-scaling-analysis-2026-12-12 (id 57239)
- T2 nexus/rdr267-wake-research-2026-12-13 (id 57289)
- RDR-205, Wake section and CA 5 (`docs/rdr/rdr-205-linda-tuple-space-over-postgres.md`)

## Revision History

- 2026-12-13: draft (wren), from the scaling analysis and the engine census.
- 2026-12-13: Gate round 1 — BLOCKED (1 Critical, 4 Significant, 1 ship-blocker(s)); blob `e4af06b2a0ef`; critique `nexus_rdr/267-gate-critique-2026-12-13-r1`.
- 2026-12-13: Gate round 2 — PASSED (0 Critical, 5 Significant, 0 ship-blocker(s)); blob `b28e95a8decd`; critique `nexus_rdr/267-gate-critique-2026-12-13-r2`.
- 2026-12-13: After the round 2 pass, on Sam's choices (ask rdr267-fix-list option 1, then in session "Fix five, then accept"): the five round 2 Significants and the fix-check defects fixed; fix checks `nexus_rdr/267-fix-check-15c9f534e873` and `nexus_rdr/267-fix-check-9db241086392`, both PASS 3/3; accepted by Sam.
