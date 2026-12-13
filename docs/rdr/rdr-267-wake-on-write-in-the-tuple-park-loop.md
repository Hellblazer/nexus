---
title: "Wake on write in the tuple park loop: a parked wait queries only the subspaces that signalled"
id: RDR-267
type: Architecture
status: draft
priority: medium
author: Hal Hildebrand
reviewed-by: self
created: 2026-12-13
accepted_date:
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
virtual thread, a park slot) are cheap; this polling is the one that loads
the database. Today the edge long-poll pool (24) binds first, by
construction; once the caps are raised, Postgres is the first hop doing real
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

#### Gap 4: Shutdown does not wake a multi-subspace wait

RDR-205's Wake section says every waiter is signalled on shutdown, so a parked
call returns at once and a deploy gap is a retry, not a stall. The shutdown
path signals only the single-subspace waiters; a parked `waitAny` (the call
every session's channel uses) notices shutdown at its next 1 s tick. With a
slow safety timer it would ride out its whole budget.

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
(T2 nexus/rdr267-wake-research-2026-12-13, id 57289).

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
   interval (never with the client's max of 1), and only for rows created
   after the subscriber's `since` watermark (TR:1565-1567). A row is visible
   only when every term holds at once, with one exception: `claimOnce` hands a
   claimant back a row it already holds under a live lease (TR:2108-2126).
5. **Three nack paths make a row claimable without a signal** (Gap 3): plain nack and
   nack with `retry_after_s` (TR:2789), and the dead nack on a row replaced
   while claimed (TR:2806-2826).
6. **Shutdown misses `waitAny`** (Gap 4; TWR:919-929 against rdr-205's Wake,
   "On shutdown every waiter is signalled").
7. **Tests pin the timer.** `TupleWaitRegistryTest.java:61-73` and
   `TupleWaitRegistryMultiTest.java:65-77` assert the 1 s timer itself and
   change with it. `TupleDelayedVisibilityTest.java:536-548` expects a 2 s
   delayed row picked up between 1.5 and 5.0 s and must keep passing, now
   through the due timer. Tests that tell a signal wake from a timer wake
   (for example `TupleRepositoryTest.java:1190-1236`) only gain margin.

Recorded research (T2 `nexus_rdr/267-research-1` to `-5`):

- **✅ Verified** (source search) — the write census and the discarded
  signalled set (`267-research-1`).
  *Source: T2 nexus/rdr267-wake-research-2026-12-13*
- **✅ Verified** (source search) — the unsignalled nack paths and the
  shutdown gap (`267-research-2`).
  *Source: T2 nexus/rdr267-wake-research-2026-12-13*
- **❓ Assumed** (docs only) — CA 2 and CA 3: the due query's cost and the
  rolled-back claim (`267-research-3`), verified in Phase 1.
  *Source: inferred from the same record, Q3 and risks 4-5*
- **✅ Verified** (source search) — the claimable, announce and delivery
  predicates and the cost arithmetic (`267-research-4`).
  *Source: TupleRepository.java; gate round 1 critique*
- **✅ Verified** (source search) — the `since` term, the same-claimant
  retake, the signal sites and the candidate selects (`267-research-5`).
  *Source: TupleRepository.java; fix check of round 1*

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
  `idx_tuples_claim_lease` cover parts; nothing indexes `available_at` or
  `announced_at`; any index follows Step 1's EXPLAIN of these forms.
  Method: EXPLAIN on a seeded local engine (Phase 1, Step 1).
- [ ] **CA 3: a rolled-back claim leaves no lost row.** A claim or announce
  transaction that locked rows (`SKIP LOCKED`) and then rolled back sends no
  signal. Status: inferred. Method: a test that rolls back a claim under a
  parked `in` (Phase 1).

## Proposed Solution

### Approach

Keep the park loop's shape (register, query, park, repeat) and change what a
wake does and when the timer fires:

1. A wake re-queries only the specs whose subspace signalled.
2. Each spec carries a next-due instant, from a due query in the same
   transaction as its candidate query, using the database clock. The park
   sleeps until the earliest due instant across specs, capped by a slow
   safety interval (default 15 s, an engine setting), or until a signal.
3. When the timer fires, the loop re-queries the specs that are due, or all
   of them when the safety interval fired.
4. `nack` signals the row's subspace after commit whenever it makes a row
   available or moves its retry time (Gap 3).
5. Shutdown wakes every `MultiWaiter` as well as every group (Gap 4).

### Technical Design

**Wake set.** `awaitSignalOrTimer` already returns the signalled subspaces.
`waitAny` keeps that set and passes it to the query step, which runs
`queryOnce` only for those specs. The waiter-token check
(TR:1939-1949) still runs over every spec, every round: narrowing the queries
must not narrow the fence. A spec that was never queried in this wait (the
first round) is always queried. A timer wake returns an empty signalled set
(TWR:504-516); it re-queries the specs that are due, never none (Step 3 builds
the wake set and the due timer together).

**Due instant per spec.** For each spec, a row's due instant is the earliest
moment it satisfies the spec's whole candidate predicate: the greatest of the
times at which each time-based term becomes true. `due_s` is the least such
instant over the spec's matching rows (base condition: tenant, subspace,
not consumed, not expired, the key pattern, and for a board spec the `since`
watermark) minus the database's `now()`, or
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
  that delivery instant. A row created at or before the spec's `since`
  watermark never comes due (TR:1565-1567), so a board topic with older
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
250 ms (a new constant; inferred, not measured) instead of zero. The usual
holders (another `claimOnce`, another announce stamp) do not signal when they
commit (research 267-research-5): after a commit the next due query reports
the new `lease_until` or announce instant, and after a rollback the row is
found at once, so the loop neither spins nor loses the row. The re-check
applies only when every term, the static ones (`since`, max reached, dead)
included, holds now.

**Timer.** The `MultiWaiter` parks for
`min(min over specs of due_s, safety_s, remaining budget)`. On a timer wake
it re-queries the specs whose due instant has passed; on the safety wake it
re-queries all. The same applies to a single-subspace `rd` or `in` park
(TWR:695), which has one spec.

**Nack.** After the nack transaction commits, if the row became available
(plain nack, requeue) or got an earlier `available_at` (retry), the handler
signals the row's subspace, the same call `release` uses (TR:2615). A row
that dead-letters needs no signal.

**Shutdown.** The shutdown path signals every registered `MultiWaiter` as
well as every group, so a parked `waitAny` returns the probe result at once.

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
| Shutdown wake | group signal at TWR:919-929 | Extend to `MultiWaiter`s |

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
  SQL) is seen within the safety interval, not within a second.

### Risks and Mitigations

- **Risk**: a visibility change the census missed, or added later, signals
  nothing and has no due time. **Mitigation**: the safety re-check bounds the
  delay at 15 s, and the deadline's final query at 25 s. The Test Plan pins
  the three unsignalled nack paths and the due-timed paths it lists (delayed
  row, lapsed lease, announce, board); a path added later is bounded only by
  the safety interval and shows in the park_stats counter.
- **Risk**: the due query adds cost to every round. **Mitigation**: it runs
  only for `in`, announce and board specs, and only when the candidate query
  returned no row; CA 2's
  EXPLAIN decides whether a partial index on `(tenant_id, subspace,
  available_at)` ships with it.

### Failure Modes

- A missed signal shows as a delivery delayed to the safety interval, never
  as a lost row: the row stays in the table and the next safety round finds
  it.
- A wrong due instant (too late) shows the same way; too early costs one
  empty query.
- Diagnosis: `park_stats` gains a count of rows found on safety rounds; a
  non-zero rate names a missing signal.

## Implementation Plan

### Prerequisites

- [ ] RDR-205 Wake amendment text agreed in this RDR's gate.
- [ ] The park_stats sample during bob's 48/64 stopgap (analysis 57239,
  section 4): `global_in_use`, `refused_global`, `max_global` every 10 s for
  an hour, beside the edge's long-poll refusals; with pg_stat_statements
  calls a second for the four candidate selects (plain read, row-level
  announce, per-subscriber announce, `claimOnce`; research 267-research-5),
  it gives k_avg and the cost this RDR removes. Sam's cloud window; read-only.
  **Decision rule**: Step 3 starts only after this sample is read. k_avg is
  the four selects' summed calls a second divided by `global_in_use` (every
  parked call counts, single-subspace `rd`/`in` parks as 1, so it is a
  mix-weighted average). If k_avg is under 1.5 (a judgement, not derived),
  the polling Step 3 removes is too small to justify its size, and Steps 3
  and 4 are deferred; Steps 1 and 2 (the EXPLAIN, nack signals, shutdown
  wakes `waitAny`) fix standing defects and go ahead either way.

### Minimum Viable Validation

On a local engine with 30 parked `waitAny` calls of 4 per-subscriber board
subspaces each and no writes, the per-subscriber announce select's calls a
second fall from about 125
(30 x 4 x 26 / 25) to under 20 (the design gives 30 x 4 x 3 / 25 = 14.4),
and a 2 s delayed row is still picked up within 1.5 to 5.0 s.

### Phase 1: Code Implementation

#### Step 1: Due-query EXPLAIN

Seed a local engine with a large queue and EXPLAIN the due queries (CA 2).

#### Step 2: Nack signals and shutdown wakes waitAny

Nack signals the subspace when it makes a row available or moves its retry;
shutdown wakes every `MultiWaiter`. Tests first: a parked `in` gets a nacked
row with no timer; a parked `waitAny` returns at shutdown within 100 ms.

#### Step 3: Re-query only signalled specs, with due instants and the computed park

One step, so no build leaves a timer wake with nothing to re-query. `waitAny` uses the
drained set; the waiter-token check still covers every spec. Add the due
query, park until the earliest due instant or the safety interval, and apply
the same to single-subspace `rd`/`in`. Update the two timer tests;
`TupleDelayedVisibilityTest` must pass unchanged. Tests first: a write to one
of four subspaces runs one query (counted by a query counter this step adds
for tests; inferred that none exists today), the rolled-back claim (CA 3),
the out-of-passes claim, and the announce and board scenarios in the Test
Plan.

#### Step 4: park_stats counter and the RDR-205 amendment

Add the safety-round find counter; amend RDR-205's Wake section to this
design.

### Phase 2: Operational Activation

#### Activation Step 1: Ride a later engine cut

Ships in an engine cut after the next one (Sam's cut). After deploy, read
park_stats and pg_stat_statements in an announced window: the delivery
candidate selects' calls a second per parked wait should fall about
8.7-fold, and the safety-round find counter should stay near zero
(`AspectQueueDrain` signals once after its loop, so a few finds during a
drain are expected).

### Day 2 Operations

| Resource | List | Info | Verify | Remove/Revoke | Backup/Restore | In scope? |
| --- | --- | --- | --- | --- | --- | --- |
| `NX_TUPLE_SAFETY_RECHECK_SECONDS` setting | engine config | park_stats | MVV test | unset = default 15 s | n/a | Yes |
| safety-round find counter | park_stats | park_stats | Activation Step 1 | n/a | n/a | Yes |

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
  **Verify**: the wait does not re-query at 250 ms; its next due is the lease
  end.
- **Scenario**: a board row under a parked per-subscriber wait, re-announce
  allowed by the spec. **Verify**: announced again at about its interval.
- **Scenario**: a board post created before the subscriber's `since`
  watermark, undelivered, under a parked per-subscriber wait. **Verify**: no
  250 ms re-query; the wait parks until the safety round.
- **Scenario**: a dead nack on a row replaced while claimed, under a parked
  `in`. **Verify**: the requeued row is delivered on the signal.
- **Scenario**: a claim whose lease lapses (5 s) under a parked `in` of
  another claimant. **Verify**: delivered at about the lease end, not at the
  safety round.
- **Scenario**: shutdown with a parked `waitAny`. **Verify**: returns within
  100 ms.
- **Scenario**: a row inserted by hand SQL (no signal). **Verify**: delivered
  by the safety round, and the counter rises.

## Validation

### Testing Strategy

Engine unit and integration tests against the local PG (Testcontainers), as
the existing tuple tests run. No mocks of the registry: the tests park real
waits and count queries with the counter Step 3 adds.

### Performance Expectations

Inferred, not measured: an idle 25 s wait with k specs costs 3k
transactions instead of about 26k, about 8.7 times fewer (about 6k
statements with the due query); a write to a subspace N
waits watch costs N queries instead of N x k. The MVV and Activation Step 1
measure it.

## Finalization Gate

### Contradiction Check

This RDR changes one stated behaviour of RDR-205, the one-second timer in
Wake, and says so in Relationship to Prior RDRs; Phase 1 Step 4 amends that
text. It also brings the code back to a sentence of Wake that the code does
not meet today ("On shutdown every waiter is signalled", Gap 4). The
per-wait-kind due sources and the 250 ms re-check are defined in Technical
Design (the 250 ms value also appears in the Test Plan); the 15 s safety
interval is also repeated in Approach, Risks and Day 2, all with the same
value.

### Assumption Verification

CA 1 verified by the census; CA 2 and CA 3 verified in Phase 1, Steps 1 and 3.

#### API Verification

| API Call | Library | Verification |
| --- | --- | --- |
| `Condition.awaitNanos` | JDK | existing use in TWR |

### Scope Verification

The MVV is in scope and runs in Phase 1.

### Cross-Cutting Concerns

- **Versioning**: none (no wire change).
- **Build tool compatibility**: none.
- **Licensing**: none.
- **Deployment model**: one JVM; a second JVM falls back to the safety
  interval (Consequences).
- **IDE compatibility**: none.
- **Incremental adoption**: the safety interval is a setting; setting it to 1
  restores today's timing.
- **Secret/credential lifecycle**: none.
- **Memory management**: one `due` field per spec.

### Proportionality

Engine-only, about 400 to 800 lines with tests (analysis 57239); four steps,
one code phase and one activation phase, Steps 3 and 4 started only past the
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
