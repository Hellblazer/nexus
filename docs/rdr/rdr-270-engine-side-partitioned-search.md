---
title: "Engine-side partitioned search: split a multi-collection /v1/vectors/search into per-collection-index arms"
id: RDR-270
type: Architecture
status: accepted
accepted_date: 2026-12-16
priority: high
author: Hal Hildebrand
reviewed-by: self
created: 2026-12-14
related_issues: [RDR-226, RDR-227]
---

# RDR-270: Engine-side partitioned search

> Revise during planning; lock at implementation.
> If wrong, abandon code and iterate RDR.
> Prose: see REGISTER.md beside this template. Write for a smart reader who
> may not know the jargon; define terms on first use; simplified, never
> simplistic.

Code citations are to the engine branch `feature/search-timeout-503-engine` at `1382ff040f`, which
carries the typed 503 (an HTTP 503 response with a named error reason) this RDR builds on and is not yet on `develop`. `R` is
`service/src/main/java/dev/nexus/service/vectors/PgVectorRepository.java`, `S` is
`service/src/main/java/dev/nexus/service/db/PgSession.java`.

## Problem Statement

Labels: A1 to A7 are assumptions, Gap 1 to Gap 4 name the problems, D1 is the failure rule, S3 and S4 are the arm gate and the off-switch (Technical Design), D3 is Sam's 2026-11-11 stop of the per-collection default (Alternative 1), and D4 is the pass bar (Validation). Terms. A **leaf** is the partition of the chunks table holding one embedding model's rows for one
tenant (RDR-225). Every `code__*` collection of tenant `nexus` lives in one leaf, under one shared
HNSW index (a graph index for approximate nearest-neighbour search). A **PCI** (per-collection
index) is a partial HNSW index over one collection, built for a collection of at least 20,000 rows
(RDR-227; `S:872`; at most 16 per leaf, `S:882`). The **router** chooses, per statement (one SQL query), between an
exact scan (read every selected row, sort by distance) and an HNSW walk (a search that follows links between graph nodes): it counts the selected rows
up to T + 1, with T = 20,000 (`S:824`), and walks when the count exceeds T (`R:1779-1791`).
`/v1/vectors/search` is the batched route the client uses by default: one request names several
collections of one model and gets the nearest `n_results` rows (the number of rows the caller asks for) across all of them.

### Enumerated gaps to close

#### Gap 1: A multi-collection search over a large leaf times out walking the shared index

On 2026-12-14 production `/v1/vectors/search` hit the 30 s statement timeout (the limit on one SQL query, `S:204`) 29 times in
24 hours: 23 answered 500, and 6 more ran out the clock after the client had gone (T2, the persistent memory store,
`conexus/prod-log-read-engine-5xx-classification-2026-12-15`, entry 58117). Of the 23, 22 were tenant
`nexus` and one was tenant `gate-xr789`; all were `code__*__voyage-code-3` searches over 5 to 21
collections, in bursts of 2 to 6 a minute. 20 were route `hnsw@600` with `probed_rows=20001` (the
count stopped at T + 1) and 3 were exact. Time spread: 13 of the 23 fell between 15:26 and 15:33Z,
the minutes after the 0.1.211 deploy restarted the engine; the other 10 were 2 at 05:57Z (before the
deploy), 6 at 21:57Z and 2 at 02:34Z. So the restart window holds more than half the failures, and
the rest recur on ordinary hours; T2 58117 calls this "a pre-existing slow-HNSW class".

Mechanism, from code and from the capped measurements. `searchWithTokensUnlabelled` (`R:1593-1655`)
runs ONE statement with `collection_id = ANY(ids)`. A PCI is used only when a statement names exactly
one collection (`R:1737-1740`), so a multi-collection statement over more than T rows walks the shared
leaf index at `ef_search` 600 (`S:116`; the size of the candidate list the search keeps) under `hnsw.iterative_scan = relaxed_order` (pgvector's setting to keep scanning until enough rows pass the filter), and it keeps walking
until enough rows pass the collection filter, up to `hnsw.max_scan_tuples` 200,000 visited tuples (a tuple is one stored row version)
(`S:142`). The code leaf holds 419,521 rows and its index is 3.44 GB (prod sizing CSVs of 2026-11-20,
`nexus-wt/wren-p32/scripts/bench/rdr229_p32/prod_sizes/sizing_02_leaf_rows.csv`,
`sizing_05_hnsw.csv`). The cloud database has 4 GB of `shared_buffers` (PostgreSQL's in-memory page cache), 10.8 GB of indexes and gp3
storage (AWS's SSD volume type) at 3,000 IOPS (I/O operations per second, the device's read budget; T1, the session scratch store, `ba18218c`). The indexes do not fit in memory, so cold walks (walks over pages not in memory) recur without
a restart.

The timeout is a shared-budget effect. Concurrent cold walks share the disk's read budget, so one
call does not have to read 90,000 pages to time out. A cold call on fixture 2 (a test store built to production's shape) reads 16,000 to 37,000
pages (Validation). Research-11 E8 records the rule the measurements follow: the wall time of a burst is
about K (the number of concurrent searches) times one walk's device operations, divided by 3,000 read IOPS. At K=4 and K=6 the capped
fixture 2 timed out (112 timeouts in 300 cold calls; A7), so the timeout comes from the burst sharing
one budget. A1 records this as verified for fixture 2.

Two cohorts are kept apart. The restart cohort is the 13 of 23 that fell in the 15:26-15:33Z window
right after the restart, when the caches were cold. The steady-state cohort is the other 10. Production
K is inferred, not read: the log shows bursts of 2 to 6 a minute. K = 6 is a floor for production concurrency, not a ceiling (inferred from failure counts, not read); the engine logs a statement only when it runs 1,000 ms or more (`logIfSlow`, `PgVectorRepository.java:2115-2118`), so each search's start and elapsed time are not in the log today. The decision line (Technical Design) and Step 3 add them.

The typed 503 `search_statement_timeout` (bead search-503; client half `fb4297acd8` on `develop`)
reports the timeout. It does not prevent it.

#### Gap 2: The per-collection indexes that exist are never used by a batched search

The code leaf has five PCIs (`code__1-87` 110,847 rows, `code__1-1` 100,154, `code__1-2` 45,525,
`code__1-20` 29,355, `code__1-72` 27,893; same CSVs). A batched `/search` naming any of them beside
other collections ignores them (`R:1737-1740`) and walks the 3.44 GB shared index instead. The round-1
critique counts 7 canary indexes on the leaf against these 5; that count was not re-read here.

#### Gap 3: The only per-collection path is slower warm (pages already in memory) and needs a client opt-in

`/v1/vectors/search-per-collection` runs one arm per collection (`R:3205`, worker loop
`R:3340-3391`). The client takes it only when `NX_SEARCH_PER_COLLECTION` is set
(`src/nexus/db/http_vector_client.py:3499-3507`, `src/nexus/search_engine.py:2081-2084`). Sam
stopped it as a default on 2026-11-11 (commit `9e738253ef`): 2.77 s against 1.42 s warm for batched,
bound by 105 exact scans per request. For code it runs 62 exact arms. A fix there also needs a
client release; released clients send batched `/search`.

#### Gap 4: Recall is poor for queries from outside the group

Today's walk returns recall@10 (the share of the true 10 nearest rows that the search returns) of 0.375 to 0.596 for queries from outside the group on fixture 2 (the
table in Validation), against 0.79 to 0.88 for queries inside it. The walk stops at its page limit
or its 200,000-tuple cap before it finds the true neighbours; that mechanism is this RDR's reading
and was not re-verified in this round. The partition measured 0.94 to 0.99 (research-7 and
research-8). This is a gap of its own: the timeouts of Gap 1 are a separate failure, and the recall
criteria in Validation check this gap, not the timeout.

## Relationship to Prior RDRs

Searched `docs/rdr/` and T3 (the permanent knowledge store) for "per-collection", "one statement per leaf", "router threshold" and
"fan-out".

| Prior RDR | Relationship | What it means for this one |
| --- | --- | --- |
| RDR-225 | Origin | One leaf and one HNSW graph per (model, tenant). That shared graph is what a multi-collection walk crosses. Its rationale (breadth is cheap) holds for small selections, which this RDR leaves alone. |
| RDR-226 | Precedent, abandoned | Tried to collapse the per-collection fan-out into one statement per leaf (grouped exact, `LATERAL`). Abandoned 2026-10-09: grouping did no less database work and was slower in SQL than separate statements. This RDR goes the other way: it splits one walking statement into several bounded ones. |
| RDR-227 | Origin of PCIs | Built PCIs and set T = 20,000. Its Gap 2 (large exact arms held permits so long that a request waited 6.5-7.2 s) is why no collection goes into an exact bin here. Its Gap 3 (cold first touch) is open; prewarm stays out of scope (T2 `nexus_rdr/227-prewarm-decision`, deferred by Sam 2026-10-09). |
| RDR-247 | Related, open item 7 | RDR-247 has `Open item 7: many small collections`, with no measured rule for a multi-collection search over many small collections whose union is over the exact threshold (RDR-247:567-572). Its concurrency note names the pool and arm-permit defaults as the lever (RDR-247:732-734); the Arm gate section here sizes them. |

## Context

### Background

Once search-503 turned the 500s into a typed 503, the production log read (T2 58117) showed every
one was a statement timeout on a multi-collection code search. The read-only analysis is T1
`b9366e48` and `ba18218c`.

### Technical Environment

Java engine, PG17 (PostgreSQL 17) with pgvector (its vector-search extension), jOOQ (a Java library for writing SQL in code). The fan-out machinery (the code that runs one request's arms in parallel) reused here: a cross-request arm gate
(a semaphore, a counter of permits each held by one running arm, of 10 permits by default (`pool/2` until 2026-12-22), never above `pool - 2`, where `pool` is the database connection pool; `R:2675-2678`, created at `R:3319`),
per-request parallelism `pool/2` (`R:2650-2651`), a 25 s fan-out wall budget (20 s until 2026-12-22; the wall-clock limit for all arms of one request; `R:2212`), a 256
collection cap (`R:2190`), per-arm bounds `min(search bound, fan-out remaining, request remaining)`
(`runArm`, `R:3693-3716`), and a deterministic merge by (distance, id, collection) (`MERGE_ORDER`,
`R:2348-2351`). The default database connection pool is 12 (`NX_POOL_SIZE`, `TenantScope.DEFAULT_POOL_SIZE`, which `Main.java:144` reads; it was 10 until 2026-12-22), and the default arm permit count is 10 (`DEFAULT_FANOUT_ARM_PERMITS`, held to the ceiling `pool - 2`; it was `pool/2`, so 5, until 2026-12-22); `NX_SEARCH_FANOUT_ARM_PERMITS` overrides the
count, and the cloud sets it from SSM (AWS Systems Manager's parameter store; conexus `render-engine-runtime-knobs-block.sh:41`). The
SSM values of both were read on 2026-12-15 (A6): both were the defaults then, which gave 5 permits. No deploy file sets `NX_POOL_SIZE`, so the cloud pool follows the engine default (10 then, 12 from 2026-12-22); the running container's environment was not read.

Admission. Every statement, an arm's included, enters `TenantScope.withTenant` (the engine's entry point for one database statement), whose admission
semaphore allows `2 x pool` callers at once per DataSource (`TenantScope.java:80-100, 137`), and
then takes a pooled connection. The arm gate is a separate semaphore taken before `withTenant`
(`TenantScope.java:164-185`). Parked tuple waits (a wait for a tuple from the tuple space, held without a database connection) have their own gate: the engine-wide park cap
(`TupleWaitRegistry.java:141, 761`; `max_global`, seeded 64 in the cloud). A parked wait holds a
park slot and no connection, but its re-query, once a second and on every signal, for each subspace
in the wait, runs through the same `withTenant` admission and pool (`TupleRepository.java:1339`).
So search arms never compete with parked waits for park slots or arm permits; they compete for
admission permits and connections. In the 2026-12-14 one-hour cloud window the parked waiters W
were mean 38.36, max 40 of `max_global` 64, with 0 refusals (T2
`nexus/park-stats-baseline-2026-12-14`, 57703): about 40 waits each re-querying 2 to 5 subspaces
a second (k from T2 57239, section 1), each re-query a short transaction.

## Research Findings

### Investigation

Read the code above; the client route gate on `develop`; T2 58117 (prod 5xx), 58166 (search-503
critique), 29624 (latency root cause 2026-10-08); the prod sizing CSVs; RDR-226 and RDR-227; T3
`debug-finding-search-per-collection-row-gap-2026-11-10`.

#### Dependency Source Verification

| Dependency | Source Searched? | Key Findings |
| --- | --- | --- |
| pgvector HNSW settings | Yes (engine use, `S:81-142`) | `ef_search` max 1000; `relaxed_order`; `max_scan_tuples` set to 200,000. |
| Engine fan-out (`runArm`, `FanoutMerger`) | Yes | Runs arms over a collection subset; settles failures per arm instead of throwing. |
| Client 503 reader (`src/nexus/db/engine_errors/vector_errors.py:55-76`) | Yes | Reads `bound_ms`, `collection_count`, `route` as opaque figures; a new `route` value needs no client change. |

### Key Discoveries

- **Documented** (source): multi-collection statements never use a PCI; the probe counts the whole
  selection (`R:1885`); past T it walks.
- **Documented** (source): a one-collection statement with no valid PCI walks at `ef_search` 1000
  (`walkWide`, `R:1740`; `S:90`).
- **Verified** (prod log and CSVs): the figures in Gaps 1 and 2.
- **Documented** (math): the nearest `n` rows of a union of disjoint sets are the nearest `n` of the
  union of each set's nearest `n`. So arms that each ask `n_results`, merged and cut, return what
  one exact statement over the union returns. The 2026-11-10 row gap came from arms asking fewer
  rows than the batched `LIMIT`; here `k = n_results`.

### Critical Assumptions

- [ ] **A1** The `hnsw@600` timeouts are cold random reads of the shared walk.
  — **Status**: Verified (spike): fixture 2 reads 16,000 to 37,000 pages a cold call and times out at 3,000 read IOPS under K = 4 to 6 — **Method**: Spike (Phase 1 before run)
- [ ] **A2** A PCI arm on a 28k-45k-row collection finishes cold far inside its bound (RDR-227
  measured a first touch of 86-189 ms with the OS cache intact; from disk is unmeasured).
  — **Status**: Verified (spike, fixture 2 at 3,000 read IOPS). research-11 E6: G-small (a 6-collection group, fixture 2), 6 indexes,
  0 of 55 cold calls failed, 0.5 pages per row. research-11 E8: G-mid and G-21 (fixture 2's 15- and 21-collection groups), 0 failures in every
  variant, wall 15.5-23.6 s at K=6 — **Method**: Spike
- [ ] **A3** A scan of at most T rows finishes inside its bound under a cold burst. 3 of the 23
  production timeouts were exact, cause unknown. The design no longer uses exact bins (Alternative 3).
  — **Status**: Cold part verified (research-11 E5: 0 failed exact queries at K=1, 4 and 6 in every
  group). Open: the 3 production exact log lines are not read — **Method**: Spike, and a read of those 3 log lines
- [ ] **A4** Retired. The search path needs no grouped count: the sweep's pass counts (Technical Design, Leaf gate; `PciReconciler.java:1032-1038`) and the search reads the published snapshot. research-11
  E5 records one at about 100 ms and 300-800 pages, for the record.
  — **Status**: Not used — **Method**: none
- [ ] **A5** Per-arm top-`n_results`, merged and cut, equals one exact statement's page when every
  arm is exact (argument in Key Discoveries; `MERGE_ORDER` is a total order).
  — **Status**: Verified — **Method**: Source Search; a test pins it
- [ ] **A6** The cloud engine's database pool (`NX_POOL_SIZE`) and arm permit count
  (`NX_SEARCH_FANOUT_ARM_PERMITS`) are known before the pass bar is read. The 2026-12-15 read states them (research-9). The
  48 in T2 57239 section 6 (since 2026-12-13 14:18Z, conexus-oqed) is the conexus edge's long-poll
  admission pool, 16 is the edge's main pool and 64 is the engine park cap; none is the engine's
  connection pool. No conexus deploy file sets `NX_POOL_SIZE` (conexus `6459610e89`),
  so the engine ran the default 10 (5 permits) on that date unless its container environment says otherwise, which was not read.
  Read on 2026-12-15 (research-11 E11): the SSM values `search-fanout-arm-permits` and
  `search-fanout-concurrency` are both `default`, and no deploy file sets `NX_POOL_SIZE`, so the
  cloud engine ran pool 10 and 5 arm permits. The 10-permit form needs `NX_POOL_SIZE` of at least
  12; from 2026-12-22 both are the engine's shipped defaults (see Revision History). The running container's environment
  was not read.
  — **Status**: Verified by source search and a read-only SSM read; the running container's environment is unread — **Method**: Source Search and SSM read (2026-12-15)
- [ ] **A7** The chas (the shared lab test host) harness at production row counts reproduces the timeout cold.
  — **Status**: Verified for fixture 2 at 3,000 read IOPS (112 timeouts in 300 cold calls); false for fixture 1
  — **Method**: Spike (non-vacuity, a check that the harness can show the failure at all; in Validation)

## Proposed Solution

### Approach

When a `/search` names two or more collections and the router would walk the shared index (router
on, count over T), the engine splits the selection into **arms** (one statement per collection, run
on the fan-out machinery) instead of running the one walking statement. Every collection that enters the required set of its leaf (Technical Design, Leaf gate)
gets a PCI (the build threshold drops from 20,000 rows to 1, and the per-leaf cap rises to the leaf's collection count), so each arm walks its own index:

1. Each collection with a valid PCI is its own arm. An arm without an exact-route anchor walks its own index whatever its row count: it skips the router probe (a new `forceHnsw` argument to `runPlainSearchStatement`). Today a one-collection statement goes exact when it has at most 20,000 rows (`PgVectorRepository.java:1787-1791`), so a small PCI would never be walked. A PCI the recall canary (a check of each index's recall against exact answers)
   holds red is still valid and is used, as the one-collection path uses it today (the search path
   has no `red_unfixed` check (that name is absent from `PgVectorRepository.java`); a red index with an anchor takes an exact route up to its own bound,
   `PgVectorRepository.java:1741-1744`). An arm whose collection carries such an anchor does not force the walk:
   it keeps today's route, exact up to the anchor's bound and its PCI above it (research-26). A red arm without an
   anchor walks its PCI and inherits that index's lower recall. Production holds `code__1-87` (min recall 0.825) and `code__1-20` red (the canary's failing state) at m=16 (graph links per node),
   ef_construction=64 (the build-time search width; T2 `conexus/recall-canary-held-red-indexes-2026-12-15`). The rebuild that
   would fix them is a separate engine defect, outside this RDR.
2. The partition runs only when every collection of the leaf's required set (Technical Design, Leaf gate) has a valid PCI. Otherwise the search
   takes today's single walk, unchanged. Two cases walk a shared index inside a partitioned search: a PCI that turns invalid after planning
   (Risks), and an outside-set collection above T rows (Technical Design, Collections outside the set).

There are no exact bins. An exact scan costs each query every row it reads, and the measured warm
cost of exact bins fails the warm criterion on the 15-collection group G-mid (research-7; see
Alternative 3).

Every arm asks `n_results`. Rows merge by (distance, id, collection), are cut to `n_results` and
enriched once. The request thread holds no connection while arms run. A success has the same wire
shape as today. Below the trigger nothing changes.

### Technical Design

**Trigger.** In `searchWithTokensUnlabelled`, after the registry and dimension checks: two or more
collections, router on (`searchExactMaxRows() > 0`), and not a `chash_allow` search (those run exact
already). The existing whole-selection probe decides whether the selection would walk (count over
T); only then does the planner run. Below T nothing changes.

**Decision line.** Every search that meets this trigger logs one line when it ends: `event=search_partition_decision`, with `outcome` (`partitioned`, `gate_shut`, `no_snapshot` for a leaf with no published required set within its age bound, three sweep periods plus the catalog read bound: never computed, or older than the bound, `over_cap`, `over_256`, `off` for the kill switch (`NX_SEARCH_PARTITION=off`), or `error` for a search that fails, which is logged in a `finally` so a failed partitioned search still writes its line), `start_ms` (the wall-clock start of the search), `elapsed_ms`, and `collections` (N). The share of `partitioned` lines is the Day 2 metric (Day 2 Operations). The start and elapsed time are what the production concurrency read needs (Step 4); the slow-statement log cannot supply them, since it holds only statements at or above 1,000 ms (`PgVectorRepository.java:2115-2118`).

**Planner input.** PCI validity is read in memory (`pciIndexes.hasValidIdIndex`). No count statement
is needed: every collection of the selection is one arm. The search path does no registry read and no count. **Leaf gate.** The required set of a leaf is the set of id-index candidates the PCI planner builds: live, not superseded, with a registry id, with at least B rows, or, for a collection that keeps a name index, with 0 rows or at least B/2 rows (`PciReconcilePlanner.java:440-460`; the carve-out is `nameIndexed.contains(row.name()) && (n == 0 || (long) n * 2 >= b)`), for the leaf's tenant and model (`PciReconcilePlanner.java:38-39`). The carve-out is there so that a collection with a valid name index is reachable by an id index; the gate reads the id index (`hasValidIdIndex`). Each sweep pass computes it, because it already reads the registry and counts every live or indexed collection, capped at B+1 (`PciReconciler.java:1032-1038`; class doc `PciReconciler.java:87-88`). The pass publishes, per leaf, the qualifying set, the qualifying count and the cap, for the gate to read beside the index set (`PciIndexSweep`). That publication is a build requirement, not yet written. The pass runs only on the builder-lock holder (`PciReconciler.java:546`), and the read half runs on every engine (`PgSession.java:897`), so a snapshot held only in the holder's memory would not reach the other engines (inferred, not read; the build must write the snapshot to the catalog, one row per leaf, and the sweep's read half must read it back). The gate runs the partition when the leaf has a snapshot, its qualifying count is at most `NX_SEARCH_PCI_MAX_PER_LEAF`, and every collection of the snapshot has a valid PCI in the index set. A leaf whose qualifying collections exceed `NX_SEARCH_PCI_MAX_PER_LEAF` takes today's single walk: the planner's cap trims the set it builds for (`PciGate3CoverageScanIntegrationTest.java:96-97`), so a capped set does not stand for the leaf (inferred from that test, not read as a rule). Any other leaf whose required set is not fully indexed takes today's single walk, unchanged. A leaf with no published required set within its age bound (three sweep periods plus the catalog read bound) takes today's walk, outcome `no_snapshot`: either no pass has computed one, or the one in the catalog is older than the bound, which the read half (`PciIndexSweep`) serves as absent. A set is a catalog row, so it survives an engine restart and serves while it is within the bound. A snapshot can be one sweep period old (`NX_SEARCH_PCI_SWEEP_SECONDS`, 600 s by default, `PgSession.java:877`; the pass runs on that period, `PciReconciler.java:594`).

**Collections outside the set.** A selected collection outside the required set gets its own arm on the single-collection route. If it still has a valid PCI, the arm uses it (`forceHnsw`, Arms). If not, the arm is exact up to T rows (`PgVectorRepository.java:1789-1791`) and walkWide above T (`PgVectorRepository.java:1740`), which walks the shared leaf index at `ef_search` 1000 (Key Discoveries). A collection is outside the set when it is not live, is superseded, is not an id-index candidate (fewer than B rows, unless it keeps a name index with 0 rows or at least B/2 rows; `PciReconcilePlanner.java:440-460`), or has not yet been seen by a pass. It enters the set at the first pass that sees it as a candidate. That pass also builds its PCI if a slot is free and the collection is not backed off: the plan's builds run in sequence in the same pass (`PciReconciler.java:54`, `PciReconciler.java:995`; inferred that every candidate with a free slot is built, not read as a rule). The snapshot publishes after the pass's builds (at the pass's end), so a collection building in this pass is an outside-set arm and the gate stays open (a successful build refreshes the index set, `PciReconciler.java:108`). The gate shuts only for a candidate whose build failed, is backed off, or has no free slot, and stays shut until a slot frees or the backoff ends; a leaf over the cap takes today's walk (Leaf gate). A zero-row collection is outside the set unless it keeps a name index, in which case the planner builds its id index and it is in the set.

**Build gate (2026-12-22, corrected the same day).** The D4 benchmark that justified turning the partition on ran only on fresh indexes built at `m=16`, `ef_construction=200`; production also holds older ones (16/64 legacy, 32/200 of engines up to 0.1.212, 16/128), which nothing rewrites by itself. By Sam's decision (board ask `rdr270-old-indexes`, option 3; T2 `nexus/sam-rdr270-old-indexes-2026-12-22`) the partition takes a PCI as an arm only when the anchor on it records a build at `m=16` and `ef_construction` of 200 or more (`PciBuildGate`; the red-canary remedy's 16/400 passes). The first version gave a left-out outside-set collection the no-PCI arm (exact up to T, wide walk above it). Review found that this is not what Postgres does: the index still exists, so an arm for its collection (a partial index on `collection_id = N`) may be picked by the planner at `ef_search` 1000, which is neither today's statement nor anything D4 measured. The rule is therefore: when ANY collection of the search, or of the leaf's required set, has a valid PCI that fails the gate, the whole request is `gate_shut` and takes today's single statement over the union (`PartitionedSearch.Divert` decides it; `PciPartitionIndexSet` hides the failing index from the planner, so a required-set member that fails also shuts the gate in the planner). A collection with no PCI at all keeps its outside-set arm, as before. An anchor with no recorded build (a legacy build, or an index adopted at the legacy pair) fails, and so does an index with no anchor yet. The gate applies to the partitioned search only; a search of one collection still uses an older index. The decision line carries `build_gated=<n>` and, when n is above 0, `gated_builds=<m>/<ef_construction>x<count>,...`, so a `gate_shut` caused by the gate is told apart from one caused by an unbuilt index. A leaf therefore partitions only once every index of its required set and of the search is at 16/200 or above in the gate's sense; until the operator job below has run, a leaf with older indexes reads `gate_shut`.

**Arm count bound.** N collections in the selection, at most 256 (`MAX_FANOUT_COLLECTIONS`,
`R:2190`); above 256 the search runs today's single statement on every route, since the batched route has no cap of its own and the per-collection route rejects it (`R:3227`). Arms = N: P collections with a valid PCI walk their own index; O collections outside the set with no valid PCI take the single-collection route (Collections outside the set). L counts arms whose PCI went
invalid after planning (Risks), which also walk the shared index; the gate makes L zero otherwise. Every partitioned search logs P, L, O and the arm count
(`event=search_partitioned`).

**Arms.** `ArmTask`s through the existing worker loop and arm gate (`R:3340-3391`), each calling
`runPlainSearchStatement` with the selector restricted to its collection (`allSel.only(col)`, as
at `R:3377`), and with `forceHnsw` set when the collection has a valid PCI and no exact-route anchor (research-26), so the statement skips the router and walks that index. Each arm's bound is `runArm`'s three-way minimum; the wall budget is
`DEFAULT_FANOUT_BUDGET_MS` (25 s since 2026-12-22, 20 s before; settable by `NX_SEARCH_FANOUT_BUDGET_MS`, `R:2205`). The value is the edge's 30 s bound minus a 5 s margin, because cold arms at K=6 reach 23.6 s (research-13).
`ArmPhases` (permit wait, setup, probe, statement, route) are logged per arm.

**Failure (D1).** Any arm failure fails the request; partial pages are never served. Two causes get
two typed 503s, because the client treats them differently.

- An arm's own statement runs past its bound: `search_statement_timeout`, naming the failed
  collections, with `route` = `partitioned:<arms>`. The client does not resend it: "The client does
  not resend it (the same statement runs to the same bound)" (`vector_errors.py:56`).
- The arm-permit wait or the fan-out budget (`DEFAULT_FANOUT_BUDGET_MS`, 25 s, settable by
  `NX_SEARCH_FANOUT_BUDGET_MS`) runs out before an arm starts, or cuts an arm while it runs: a new reason, `search_fanout_exhausted`,
  naming the collections not yet finished, the running one included, with the same `route`. A request-budget cut while an arm runs gets the same reason here; today's per-collection route raises `RequestDeadlineExceededException` for it (`PgVectorRepository.java:3664-3666`), and this RDR changes that for the partitioned search only. It is retryable, because permits free up
  as other requests finish. The released client already resends a 503 of this kind (`http_vector_client.py:1686-1687`), but it records a shared gateway hold for a reason it does not know (`gateway_hold.py:440-441`). Adding the reason to `ENGINE_BUSY_REASONS` removes that hold; the change is part of the client release in Step 5. That release also cuts the resend to one, paced by the longer of the ladder's next step (2 s on a first refusal) and the response's `Retry-After`, after which the client raises the typed `SearchFanoutExhausted`; it records no shared hold. Each attempt can spend the whole fan-out budget, so the 2/5/10 s ladder would spend four.

Any other failure answers the error the single statement would have raised. The new reason is not
additive on the wire (an old client cannot take it unchanged), so it needs its own entry beside `fb4297acd8` in
`docs/wire-contract-pending.md` (engine branch). The engine deploy that carries this RDR waits on the client release (Step 5): the release that adds the `search_fanout_exhausted` entry to `ENGINE_BUSY_REASONS` and exempts it from the per-collection refan (`search_engine.py:1962-1996`). `fb4297acd8` is already in v8.9.0. The `route` value needs no client change, because the client reads it as an opaque string (`vector_errors.py:93`). A released client resends a 503 of any reason in the retry set (`gateway_backoff.py:33`), except `search_statement_timeout`, which it raises at once (`http_vector_client.py:1673-1674`).

**Arm gate (S3).** The default route now runs its arms through the arm gate that
`/search-per-collection` uses. That gate was sized for the opt-in route: `max(1, pool / 2)` permits,
5 at the old default pool of 10 (research-10 E1). Criterion 2 on G-mid needed 10 permits (research-8),
so the engine's defaults are now `NX_SEARCH_FANOUT_ARM_PERMITS=10` and `NX_POOL_SIZE=12` (2026-12-22), because the
permit ceiling is `max(1, pool - 2)` (research-10 E1; research-11 E11). A cloud that sets either variable keeps its setting. A separate gate for the default route is not proposed here. RDR-247 names the
pool and the arm-permit defaults as the lever (RDR-247:732-734).

**Off-switch (S4).** `NX_SEARCH_PARTITION`, default `on` again since 2026-12-22 (it was `off` from 2026-12-18 to 2026-12-22; see Revision History).
`on`, or unset, enables the partition; `off` is today's single walking statement. The switch is an environment variable, read once at class init. The existing router
knob, `NX_SEARCH_EXACT_MAX_ROWS`, is read the same way (`PgSession.java:831`). Turning the partition
off or on therefore takes an engine restart. In the cloud that is a settings change Sam approves.

**Ring vector.** The recall canary's query-ring admission keeps today's several-collection rule: the
collection of the nearest merged row (`R:1649-1651`).

```text
// Illustrative, verify during implementation
record PartitionPlan(List<Arm> arms, int pci, int largeNoPci)
sealed interface Arm permits PciArm, LargeArm
```

### Existing Infrastructure Audit

| Proposed Component | Existing Module | Decision |
| --- | --- | --- |
| Arm execution, permits, budgets | `searchPerCollectionUnlabelled` worker loop, `acquireArmSlot`, `armBound` | Reuse: extract the loop so both routes share it |
| Merge | `FanoutMerger`, `MERGE_ORDER` (`R:2348`, `R:2360`) | Reuse with no thresholds and limit `n_results` |
| Per-arm statement | `runPlainSearchStatement` (`R:1716`) | Reuse, with one new argument, `forceHnsw`, that skips the router probe (unset for a collection with an exact-route anchor) |
| Build threshold and per-leaf cap | `DEFAULT_SEARCH_PCI_BUILD_MIN_ROWS` (`S:872`), `DEFAULT_SEARCH_PCI_MAX_PER_LEAF` (`S:882`) | Change: threshold 1; cap raised to the leaf's collection count (39 for the code leaf) |
| Typed 503, engine | `SearchStatementTimeoutException`; `SearchFanoutExhaustedException` (`service/src/main/java/dev/nexus/service/vectors/SearchFanoutExhaustedException.java`), reason `search_fanout_exhausted` | Extend the timeout to name the failed arms; new: the exhausted-fan-out 503, naming the collections not yet finished |
| Typed 503, client | `SearchStatementTimeout` (`vector_errors.py:53`); `SearchFanoutExhausted` (`vector_errors.py:110`), body factory `search_fanout_exhausted_from_body` (`vector_errors.py:145`) | Reuse the timeout class as is; new: the sibling class `SearchFanoutExhausted` (Step 5), carrying the reason, the cut and the collections not yet finished |
| Required-set snapshot | `PciReconciler` pass (`PciReconciler.java:1032-1057`); read half `PciIndexSweep` (`PciIndexSweep.java:28`) | New: the pass publishes the qualifying set, count and cap per leaf; the read half serves it to the gate on every engine. The cross-engine store (a catalog row per leaf) is a build requirement (inferred, not read) |
| Decision line | `searchWithTokensUnlabelled` trigger (`R:1593-1655` per Technical Design; not re-read in this round) | New: one `search_partition_decision` line per trigger search (Technical Design) |

### Decision Rationale

It replaces the walk that times out (Gap 1) with one walk per collection, over that collection's own
index, so no arm walks the shared leaf index for a collection that has its own. It uses the PCIs that
exist and adds one for every other collection (Gap 2). It runs one arm per collection, as the client
route does, and needs no client release for the success path (Gap 3). Small selections keep the one
statement RDR-226 could not beat.

The measured warm cost chose the index-everything form (research-7, research-8). On the 15-collection
group G-mid (fixture 2's 15-collection group), with every collection indexed and 10 arm permits, warm p50 was 162 ms at K=4 and 234 ms at
K=6, against 156 ms and 124 ms for the single walk (1.04x and 1.9x). Exact bins on G-mid ran 3.9x to 7.4x
the walk at K=4 and K=6 (research-7). On G-21 (fixture 2's 21-collection group with two PCIs), with every collection indexed and 10 permits, warm p50
was 239 ms at K=4 and 321 ms at K=6, against 272 and 236 ms for the walk (0.9x and 1.4x; +85 ms at
K=6), and recall@10 was 0.940 (research-13).

## Alternatives Considered

### Alternative 1: Turn the client per-collection route on by default

**Description**: `NX_SEARCH_PER_COLLECTION` on by default. **Pros**: Exists and is tested. **Cons**:
2x slower warm; 62 exact arms for code; needs a client release. **Reason for rejection**: Sam
stopped it 2026-11-11 for the warm cost (D3).

### Alternative 2: One `LATERAL` statement over the collections

**Description**: `unnest(ids) CROSS JOIN LATERAL (top-n per collection)`. **Cons**: RDR-226 measured
grouping as no cheaper; HNSW inside a `LATERAL` needs planner pins; its inner walks run serially in
one backend under one 30 s bound. **Reason for rejection**: Same cost, one bound, no parallelism.

### Alternative 3: Exact bins for collections without a PCI

**Description**: collections without a PCI, packed first-fit decreasing into bins of at most T rows,
each bin run as one exact scan. **Pros**: no index build; exact recall. **Cons**: each query reads
every row of its bin, so warm cost grows with rows: about 6 microseconds a row at K=1 and 16 at K=6
(research-7). Warm p50 on G-mid was 3.9x to 7.4x the walk at K=4 and K=6 (research-7). Hybrids that
index the larger collections and bin the rest reached 319 ms at K=6 on G-mid against 124 ms for the
walk, 2.6x (at least 2k rows), and 465 ms, 3.8x (at least 5k rows) (research-8). **Reason for
rejection**: fails criterion 2 (within 2x and at most 150 ms slower) on G-mid at K=4 and K=6.

### Alternative 4: Index only collections at or above the existing 20,000-row threshold

**Description**: keep the threshold of 20,000 rows (`S:872`) and bin the smaller collections exactly.
**Pros**: no new indexes for small collections, so index storage stays near today's. **Cons**: the
smaller collections run exact bins. **Reason for rejection**: the exact-bin form fails criterion 2 on
G-mid at K=4 and K=6 (research-7), and the 2k and 5k hybrids fail it at K=6 (research-8, Alternative 3).
The index-everything form passes on G-mid (Decision Rationale).

### Alternative 5: Infrastructure, more gp3 IOPS or more RAM

**Description**: buy more read IOPS on the cloud's gp3 volume, or enough memory to hold the indexes
(10.8 GB of indexes against 4 GB of `shared_buffers`, Gap 1). **Pros**: no engine change. **Cons**:
the cost is not priced here, and the added IOPS would have to cover the burst's device operations
(the wall rule, research-11 E8). **Reason for rejection**: Sam's ruling of 2026-12-15 rejected it
(option c, "stop, buy IOPS or RAM"; T2 `nexus_rdr/270-criterion-2-ruling-2026-12-15`, research-12 R1).

### Alternative 6: Walk first, partition as a fallback

**Description**: run today's single walk, and partition only when it times out. **Pros**: no change on
the success path. **Cons**: a warm call that does not time out keeps the walk's recall of 0.38 to 0.60
for queries from outside the group (Gap 4). **Reason for rejection**: Sam's ruling of 2026-12-15
rejected it (option b, "walk first, partition as fallback; keeps warm recall at 0.38-0.60"; research-12 R1).

### Briefly Rejected

- **Route only `code__*`**: the cause is leaf size, not content type.
- **Client threshold by collection count**: the client knows neither row counts nor PCI validity,
  and released clients would not get it.
- **Lower `max_scan_tuples`**: bounds time by returning fewer or worse rows, silently (RDR-227 Gap
  1).
- **Raise the statement bound**: the edge's upstream bound is also 30 s (T2 58166); the client would
  see a gateway error instead.
- **Raise T**: RDR-227 Gap 2's permit waits, and an exact scan of the whole code selection reads
  every vector.
- **Prewarm**: deferred by Sam 2026-10-09 with a reopen trigger; 10.8 GB of indexes do not fit in 4
  GB of `shared_buffers`.

## Trade-offs

### Consequences

- Positive: a multi-collection search over a large leaf runs one statement per collection, each
  bounded by that collection's own index.
- Positive: no client release for the success path.
- Negative: a partitioned search takes one arm permit per collection it names, from the gate it shares
  with `/search-per-collection`. No count statement runs per arm or per search: the pass publishes the set (Leaf gate; A4 retired). A PCI arm without an exact-route anchor skips the router.
  The whole-selection probe that decides the trigger stays.
- Negative: its wall budget is 25 s by default (20 s until 2026-12-22), not 30 s. The budget is settable by `NX_SEARCH_FANOUT_BUDGET_MS`
  (up to 600 s; research-10 E1).
- Negative: index storage. research-8 measured 8,195 bytes a row. Applied to the code leaf's 419,521
  rows, a full set of per-collection indexes is about 3.44 GB (inferred, not read). The five existing PCIs cover
  313,774 rows, so the net new is about 0.87 GB for the 105,747 rows of the 34 collections without a PCI
  (inferred, not read), on top of the shared index that stays for collections without a PCI.

### Risks and Mitigations

- **Risk**: Permit contention: K parallel requests of N arms each (N up to 21 in the measured groups)
  queue behind the 10 arm permits (a pool of at least 12) and spend the 25 s budget. RDR-247
  measured the fan-out at 2.4 to 2.5 times the leaf graph under five concurrent multi-collection
  requests, and named the pool and arm-permit defaults as the lever (RDR-247:732-734). Arms also share
  `withTenant` admission and
  connections with the re-queries of about 40 parked tuple waits (Technical Environment, T2 57703).
  The fixtures ran at the defaults of 2026-12-15, pool 10 and 5 permits, which were the cloud's values then (A6). Fixture 2
  ran with no parked-wait load; fixture 1 ran with about 40 parked waits and its figures moved under 10%. **Mitigation**: the pass bar measures K up to 6 cold; arm counts are bounded and
  logged. Step 4 records cold K = 8, 10 and 12 beside it, as figures, not pass criteria.
- **Risk**: Pages differ from today's (per-collection walks against one filtered walk).
  **Mitigation**: recall@10 against brute-force exact (the true nearest rows, found by scanning every row) must not drop. The 2026-11-10 row-count gap
  does not arise, since every arm asks `n_results`.
- **Risk**: Index build time and storage. research-8 measured 8,195 bytes a row and 41-44 s of serial
  build for 34 non-PCI collections (105,747 rows) under the 3,000 IOPS cap. **Mitigation**: the build
  is one-off per collection and runs in the background sweep. This RDR changes what the sweep builds: a PCI for every collection that enters a leaf's required set (Technical Design, Leaf gate), at a build threshold of 1 (Day 2 Operations).
- **Risk**: A PCI turns invalid between planning and its arm. **Mitigation**: the arm re-checks
  validity (`R:1737-1740`) and walks at `ef_search` 1000 if the index is gone: correct, slower.
- **Risk**: Exact scans for selections at or under T still time out (A3). **Mitigation**: read the
  three production exact-route log lines before Phase 1 closes; the pass bar counts every timeout.

- **Risk**: an outside-set arm above T walks the shared leaf index (walkWide, `ef_search` 1000) inside a partitioned search, which is the Gap 1 walk for that one collection. **Mitigation**: the arm is counted in O and logged; the window is the pass that first sees a new live collection until its build (Collections outside the set); the after-run scenarios measure an arm above T.
- **Risk**: the snapshot is one sweep period old, or does not reach an engine. **Mitigation**: a stale member without a valid index shuts the gate (today's walk); a collection not yet seen runs as an outside-set arm; a leaf with no published set within its age bound (never computed, or older than three sweep periods plus the catalog read bound) takes today's walk. The catalog write that closes the cross-engine gap is a build requirement (Leaf gate).

### Failure Modes

A failed arm is a typed 503 naming its collections, with `route=partitioned:<n>` and per-arm phases
in the log: `search_statement_timeout` when the arm's own statement ran past its bound, and
`search_fanout_exhausted` when a permit wait or a budget ran out first, or a budget cut an arm while it ran. No partial page is served.
Diagnose from `event=search_partitioned` and the per-arm
phase lines.

## Implementation Plan

Phase 1 covers `/v1/vectors/search` only. `/hybrid-search`, the scoped routes (metadata, aspect,
graph-hop) and `/search-per-collection` are out of scope; a later phase may extend the partition to
them.

### Prerequisites

- [x] A6 read on 2026-12-15 (research-11 E11): cloud pool 10, 5 arm permits (both have been the engine defaults 12 and 10 since 2026-12-22). Open: the running container's environment.
- [x] A2 measured (research-11 E6, E8). A1 and A7 verified on fixture 2 at 3,000 read IOPS.
- [ ] A3: read the three production exact log lines (open).
- [ ] Snapshot write and read (Leaf gate): the pass publishes the required set per leaf, and the sweep's read half serves it on every engine. A build requirement.
- [x] Client release that adds `search_fanout_exhausted` to `ENGINE_BUSY_REASONS` and exempts it from the per-collection refan (Step 5); the engine deploy waits on it. Shipped in conexus v8.10.5 (the resend pacing in v8.10.8).
- [x] `NX_POOL_SIZE` of at least 12 before the 10-permit form is deployed: the engine's default pool is 12 since 2026-12-22 (nexus-w47y6.19).
- [ ] Built on the search-503 engine branch, or after it merges (D1 needs its typed 503).
- [ ] Harness: the Phase 1 harness (`scripts/bench/rdr270/`) is on the local spike branch and not pushed; its size files carry production collection names.

### Minimum Viable Validation

The D4 pass bar (Validation), before and after, on chas at production row counts.

### Phase 1: Partition `/search`, behind a measurement gate

#### Step 1: Before numbers (done 2026-12-15)

Fixture 2 at 3,000 read IOPS, today's engine (table in Validation). Timeouts at K=4 and K=6 under
cold bursts show the harness reproduces production, so the stop rule (no timeout at any K) does not
apply (A7).

#### Step 1b: Measure the arms before building (done 2026-12-15)

Measured on the capped fixture 2 for G-small, G-mid and G-21 at K = 1, 4 and 6: exact bins
(research-11 E5, from research-6), G-small PCI arms (research-11 E6, from research-7), and G-mid and
G-21 PCI arms against the walk (research-11 E7, E8, from research-8). The ruled design drops exact
bins, so the go/no-go on pages per row no longer decides anything; the measured 1.4-1.9 pages per row
stays on record. The three production exact log lines are not read yet (A3).

#### Step 2: Tests first

Planner unit tests (classification, the arm count bound); engine-substrate integration tests from
the Test Plan.

#### Step 3: Planner, arms, merge, typed 503

As in Technical Design; add the wire-contract entry for the new reason, the decision line (Technical Design, Decision line), and the snapshot publish at the end of each pass (Leaf gate).

#### Step 3b: Size the indexes, then set the knobs

Across every tenant, for each collection without a PCI, measure its rows, its index bytes (research-8
measured 8,195 bytes a row) and its build seconds. Then set `NX_SEARCH_PCI_BUILD_MIN_ROWS=1` and
`NX_SEARCH_PCI_MAX_PER_LEAF` to the largest leaf's collection count (its maximum is 1,000, `PgSession.java:883`; the default is 16, `PgSession.java:882`). Both are engine-wide, resolved once
at class init (`PgSession.java:928-930`), so each change is a restart.

#### Step 4: After numbers and the gate

Same harness and fixture, at the defaults as they stood on 2026-12-15 (pool 10, 5 permits), which were production's values (A6); the fresh D4 of 2026-12-22 ran at the new defaults (pool 12, 10 permits, 25 s budget). Cold bursts at K = 8, 10 and 12 are added as recorded figures, not pass criteria: K <= 6 is a floor on production concurrency, not a ceiling. Production concurrency is read from the `start_ms` and `elapsed_ms` of the `search_partition_decision` lines once Step 3 ships, not inferred from failure counts; until then K stays inferred (Problem Statement). The
research-13 criterion-2 figures are at 10 permits; they did not stand for the 5-permit config, and 10 permits is now the default. Ship only if every D4 line passes.

#### Step 5: Client release, before Phase 2

Tests first, then the change. Add the reason constant `SEARCH_FANOUT_EXHAUSTED_REASON = "search_fanout_exhausted"` beside `SEARCH_STATEMENT_TIMEOUT_REASON` in `src/nexus/db/engine_reasons.py` (line 159). In `_once_with_gateway_retry` resend a `search_fanout_exhausted` 503 once (`SEARCH_FANOUT_MAX_RESENDS`, counted per call in fan-out cuts, apart from the ladder index), paced by the longer of the ladder's next step (2 s on a first refusal) and `Retry-After`, then raise the typed error. Add a typed class `SearchFanoutExhausted` in `src/nexus/db/engine_errors/vector_errors.py`, a sibling of `SearchStatementTimeout` (line 51), that carries the reason, and list the reason in `ENGINE_BUSY_REASONS` (`src/nexus/db/gateway_hold.py:95-97`). Then each `SearchStatementTimeout` site in `src/nexus/search_engine.py` decides for the new class: the dimension-mismatch classification at 1377 and the per-collection error kind at 1386-1387 (`search_fanout_exhausted`) take it too; the refan exemption at 1962 becomes `isinstance(exc, (SearchStatementTimeout, SearchFanoutExhausted))`, and the refan range is 1962-1996; the all-failed aggregate at 2517-2518 and its raise at 2629 raise `SearchFanoutExhausted` when every part is that class. A mix of the two classes also raises `SearchFanoutExhausted`, because a statement timeout is not retried and a fan-out 503 is (inferred design, to be settled by its test). `src/nexus/retry.py:307-308` does not change: only `search_statement_timeout` is non-retryable. Then cut a client release. `fb4297acd8` is already in v8.9.0 and is not part of this step.

### Phase 2: Operational Activation

Engine deploy, after the client release in Step 5. Then
compare 24 hours of `search_statement_timeout` and `search_fanout_exhausted` 503s and `search_partitioned` log lines with the 2026-12-14
steady-state timeouts (the 10 outside the restart window). Minutes after each engine restart are left
out of both days, using a proposed 30-minute window, so the restart cohort does not decide the
comparison.

### Day 2 Operations

Persistent resources: one PCI per collection of each leaf, built by the PCI sweep (`NX_SEARCH_PCI_SWEEP_SECONDS`,
default 600 s, `PgSession.java:877`), at the bytes and build time sized in Step 3b. Operational surface: the
`search_partitioned` log line, the count of valid PCIs per leaf against its collection count, the index bytes, and the Day 2 metric: the share of `search_partition_decision` lines with outcome `partitioned`, out of all such lines.
Day 2 settings: `NX_SEARCH_FANOUT_BUDGET_MS=25000` (the edge's 30 s bound minus a 5 s margin; cold K=6 walls reach 23.6 s, research-13), `NX_POOL_SIZE` of at least 12 with
`NX_SEARCH_FANOUT_ARM_PERMITS=10` (all three are the engine's defaults since 2026-12-22), and, each a cloud change that waits for Sam's go, `NX_SEARCH_PCI_BUILD_MIN_ROWS=1` and `NX_SEARCH_PCI_MAX_PER_LEAF` at least the largest leaf's collection count
(39 on the code leaf), engine-wide and read at class init, so each is a restart; and `NX_SEARCH_PARTITION`, which is `on` by default again since 2026-12-22 (`off` is the rollback).

**Rebuilding the older indexes (2026-12-22).** `POST /v1/admin/pci-rebuild` (root token; `GET` reads it, `DELETE` stops it; `docs/configuration.md`) is the operator's job that brings every PCI the build gate leaves out to 16/200. It runs only when Sam starts it, never at boot (the 2026-11-10 rule against boot-time data migrations). The request is carried out by the reconciler's pass on the builder-lock holder (`PciReindexPhase#runRebuildJob`), one index at a time, smallest first, with the remedy's own `ALTER INDEX ... SET` and `REINDEX INDEX CONCURRENTLY` (`PciBuilderSession.Pass#rebuildAt`) at `PciRedRemedy.NEW_BUILD`, then a fresh anchor that records 16/200 and no `prior_build`; it does not go through `PciRedRemedy.decide`, which holds an index above the policy's `m` as `rebuild_exhausted`, because here the operator chose the target. It is visible (the report names each index with its build before and its outcome, and the log carries `event=pci_rebuild_*`) and resumable (the list is read from the anchors at the start of each run, so a passing index is skipped, a failed one is tried again by the next request, and a second run after a finished one is a no-op). A request that does not say `"dry_run": false` is a dry run, which lists what it would rebuild. The route is 409 on an engine that is not the index builder (`builder_state` other than `ok`), and a request no pass takes within three sweep periods expires. A run stops after 10 minutes in the pass (`PciReindexPhase.REBUILD_PASS_BUDGET`), because required-set rows expire at three periods and a job that held the pass for hours would read every leaf `no_snapshot`; the job returns to `requested` and the next pass resumes. Each index is judged on the anchor the engine holds when its turn comes, so a remedy's 16/400 rebuild earlier in the pass is never brought down to 16/200. A residual: if a job rebuild fails after its ALTER and an engine REINDEX runs on that index before the next request, the anchor keeps the old build, so the index stays out of partitioned search until the next request rebuilds it. The 10-minute budget is checked between indexes, so one REINDEX is not cut by it.

### New Dependencies

None.

## Test Plan

- **Scenario**: two collections, at most T rows — **Verify**: one exact statement, no partition.
- **Scenario**: a selection of several collections with PCIs, over T in total — **Verify**: one PCI
  arm per collection, arm count equal to N and logged.
- **Scenario**: a partitioned search over several collections, each with a valid PCI and at most 20,000 rows,
  over T in total — **Verify**: each arm walks its own index (its phases record a walk, not an exact route).
- **Scenario**: the same search where one collection's PCI carries an exact-route anchor and has fewer rows than
  the anchor's bound — **Verify**: that arm takes the exact route; every other arm walks its index (research-26).
- **Scenario**: a selected collection outside the required set (not live, superseded, not an id-index candidate (below B rows with no kept name index at 0 or at least B/2 rows), or not yet seen by a pass; no valid PCI) in a partitioned selection — **Verify**: its own arm on the single-collection route (exact up to T rows, walkWide above); the other arms walk their PCIs; the outcome is `partitioned` and O is logged.
- **Scenario**: a not-live collection (quarantined) with no PCI in a leaf whose other set members are indexed — **Verify**: the gate stays open and the partition runs.
- **Scenario**: a collection in the snapshot with no valid PCI — **Verify**: the gate is shut; today's single statement; outcome `gate_shut`; no partition.
- **Scenario**: a leaf with no published required set within its age bound (never computed, or older than three sweep periods plus the catalog read bound) — **Verify**: outcome `no_snapshot`; today's single statement.
- **Scenario**: a new live collection with at least B rows seen by a pass with a free slot — **Verify**: its PCI is built in that pass and the snapshot published at the pass's end lists it; while it builds it is an outside-set arm and the gate stays open, and the gate shuts only on a failed, backed-off or no-slot build (nexus-w47y6.9).
- **Scenario**: cold p50 and max wall at K = 8, 10 and 12 concurrent searches (Step 4) — **Verify**: recorded, not a pass criterion; it measures the arm gate (Technical Design, Arm gate).
- **Scenario**: every trigger search — **Verify**: exactly one `search_partition_decision` line per search, with `outcome`, `start_ms` and `elapsed_ms`; each of the seven outcomes (`partitioned`, `gate_shut`, `no_snapshot`, `over_cap`, `over_256`, `off`, `error`) is produced by some test.
- **Scenario**: every arm exact, in a test-only mode (a proposal; not in the engine today) —
  **Verify**: page identical, rows and order, to one exact statement over the union (A5).
- **Scenario**: one arm's statement times out — **Verify**: typed 503 `search_statement_timeout`
  naming the collection; no rows served.
- **Scenario**: permits run out, or the budget ends, before an arm starts — **Verify**: typed 503
  `search_fanout_exhausted`, naming the collections not yet run; no rows served.
- **Scenario**: a budget ends while an arm's statement runs — **Verify**: typed 503
  `search_fanout_exhausted` naming that collection, not `search_statement_timeout`; no rows served.
- **Scenario**: `NX_SEARCH_PARTITION=off` (unset is `on` since 2026-12-22) — **Verify**: today's single statement, with no partition,
  after a restart with the variable set to `off`; the decision line's outcome is `off`.
- **Scenario**: a PCI dropped after planning — **Verify**: that arm walks wide; the request
  succeeds.
- **Scenario**: the request thread while arms run — **Verify**: holds no pooled connection.
- **Scenario**: `chash_allow` or one collection — **Verify**: unchanged path.
- **Scenario**: a selection of more than 256 collections — **Verify**: today's single statement, no partition, on every route.
- **Scenario**: a leaf whose qualifying collections exceed `NX_SEARCH_PCI_MAX_PER_LEAF` — **Verify**: today's single statement, no partition.

After-run scenarios, not measured in Phase 1. The fixture has no PCI over 100,000 rows and no large
arm (Validation, known gaps).

- **Scenario**: a PCI over 100,000 rows (production has 110,847 and 100,154) — **Verify**: a cold arm
  inside its bound at K <= 6; build time and bytes recorded.
- **Scenario**: an outside-set collection with no valid PCI above T rows (walkWide, the shared leaf index) — **Verify**: its arm finishes inside its bound at K <= 6 cold; the window until a new live collection's build is recorded.
- **Scenario**: a `where` or manifest filter, `exclude_sensitive`, a zero-row collection (outside the set unless it keeps a name index, so it holds the gate shut only in that case), equal
  distances — **Verify**: each returns what the single exact statement returns for the same rule; the
  tie order is `MERGE_ORDER`.
- **Scenario**: a PCI arm that returns fewer than `n_results` rows — **Verify**: no exact fallback
  scans the whole 110,000-row PCI without a bound. The round-1 critique names `exactOnUnderReturn` as
  the path to check; it was not read in this round.
- **Scenario**: a client disconnects while its arms run (6 of the 29 production timeouts ran on after
  the client had gone, T2 58117) — **Verify**: the arms stop; not read in this round.

## Validation

### Testing Strategy

**Pass bar (D4, declared 2026-12-14, before fixture 1's result).** A local engine on chas at production
row counts. Three amendments are dated 2026-12-15 and recorded in this section: the 3,000 read IOPS cap
used for fixture 2 (added after fixture 1 failed, so it is not part of the original declaration), criterion 2
(Sam's ruling), and the 0.94 floor in criterion 3 (the same ruling).
Fixture: a 15-collection code group (two PCI collections of about 45k and 28k rows, and 13
collections of 16k down to 1.9k rows) plus filler collections in the same leaf so a walk can reach
200,000 visits. Cold: CHECKPOINT, stop PG, `posix_fadvise(DONTNEED)` on the data files, start.
Bursts of K = 1, 2, 4, 6 parallel batched `/search` requests over the group (the criteria), and K = 8, 10 and 12 (recorded figures, Step 4), at least 5 cold cycles
per K. Record p50, p95 and max wall, status, typed 503s, route, per-arm phases, `park_stats`, and
blocks read projected to 3,000 IOPS.

Pass requires all of (the criteria, numbered 1 to 4):

1. Zero failed requests at K <= 6 cold: no `search_statement_timeout` and no `search_fanout_exhausted`
   503.
   From the next run on (Sam, 2026-12-20): in each group at most 5% of the cold calls at K <= 6 fail this way, and fewer
   than with partitioning off in the same run. Runs up to 2026-12-20 are read against zero.
2. Warm p50 within 2x of before at K <= 6 concurrent searches, and at most 150 ms slower absolute
   (Sam's ruling of 2026-12-15, T2 `nexus_rdr/270-criterion-2-ruling-2026-12-15`).
3. recall@10 against brute-force exact at least before's, and at least 0.94 for queries from outside
   the group. Before is 0.375 to 0.596 for those queries (Gap 4); 0.94 is the lowest partitioned
   figure on record (research-8, G-21). Sam added the 0.94 floor on 2026-12-15 (T2
   `nexus_rdr/270-criterion-2-ruling-2026-12-15`).
4. Every partitioned search's arm count within the Technical Design bound, and logged.

Non-vacuity: the before run must show at least one timeout at some K <= 6 cold. If it shows none,
the harness does not reproduce production and the gate stops for a new fixture (A7).

**Before run, fixture 1 (2026-12-14, chas, develop `617e19207a` gate jar; fails non-vacuity).**
Engine defaults at that date: pool 10, 5 arm permits, `ef_search` 600, 30 s statement timeout. Production row
counts for the 39-collection code leaf (419,521 rows); the group is the 15 collections above
(166,512 rows, 40% of the leaf). Rows are 64 centroids shared by every collection, plus noise.
40 cold starts (5 cycles x K x with and without 40 parked waits); all 1,170 calls answered 200.
Every logged route was `hnsw@600`. Wall times are chas NVMe; the gp3 column is median blocks read
per round of K calls divided by 3,000. Warm is warm_fresh (same neighbourhoods, new vectors). With
40 parked waits the figures move by under 10%.

| K | cold p50 | cold p95 | cold max | timeouts | blocks/round (gp3 s) | warm p50 | recall@10 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | 1,066 ms | 1,330 ms | 1,334 ms | 0 | 5,079 (1.7) | 116 ms | 0.939 overall |
| 2 | 1,126 ms | 1,522 ms | 1,523 ms | 0 | 9,861 (3.3) | 89 ms | |
| 4 | 1,271 ms | 1,635 ms | 1,636 ms | 0 | 19,742 (6.6) | 147 ms | |
| 6 | 1,430 ms | 1,840 ms | 1,868 ms | 0 | 27,983 (9.3) | 158 ms | |

No timeout, even projected to gp3, so fixture 1 does not reproduce production and A7 is false for
it. A cold call reads about 5,000 pages, below the 16,000 to 37,000 that fixture 2 reads. The
fixture is too easy for the walk: every collection shares the same centroids and the group is 40% of
the leaf, so rows passing the filter turn up within a few hundred visits. Recall@10 against brute
force is 0.897 for queries inside the group and 0.976 outside; one query scores 0.0 on all 42 calls
(10 group rows returned, none of the true top 10), a recall defect of the filtered leaf-wide walk.
Fixture 2 gives each collection its own centroids, uses groups at about 5%, 10-15% and a 21-collection
mix with the two PCI collections, draws two thirds of the queries from outside the group, and sets
`shared_buffers` to the cloud's 4 GB. Fixture 2 is the first fixture that passes non-vacuity (below).

**If fixture 2 also misses (declared 2026-12-14, before its results).** A miss is no timeout at
K <= 6 cold and under about 20,000 pages read per cold call in its lowest-selectivity group. Then
the causal claim of Gap 1 (the walk alone times out) is unproven, and Phase 1 is not justified by
timeouts. The Problem Statement is rewritten around recall (the filtered leaf-wide walk misses the
true neighbours; the partition gives each collection its own index). Timeouts become an open question
for A6 and the read of the post-deploy burst, with pool or permit starvation and a cold start after
restart as the candidates. The fixture is not tuned further to force a reproduction. Fixture 2 met non-vacuity (below), so this
rule did not apply; recall is Gap 4 either way.

**Before run, fixture 2 (2026-12-15, chas, same jar and defaults, `shared_buffers` 4 GB).** Every
collection has its own 2 to 4 centroids; two thirds of the queries come from outside the group.
3,510 calls over three groups, all 200: no timeout and no typed 503 on NVMe. By the rule above
this is not a miss: a cold call reads 16,000 to 37,000 pages, and G-small reads 32,114 a call
without background load (19,717 with it), around and above the 20,000 line.

| Group | rows (share of leaf) | cold reads/call, K=1 | cold p95 / max | gp3 s/round, K=4 / K=6 | recall@10 inside / outside |
| --- | --- | --- | --- | --- | --- |
| G-small, 6 collections, no PCI | 20,977 (5.0%) | 32,114 | 11.1 s / 17.0 s | 29.8 / 33.6 | 0.876 / 0.375 |
| G-mid, 15 collections, no PCI | 55,591 (13.3%) | 22,553 | 12.3 s / 14.0 s | 25.7 / 33.2 | 0.790 / 0.596 |
| G-21, with both PCI collections | 94,983 (22.6%) | 27,727 | 17.4 s / 25.4 s | 35.7 / 39.8 | 0.835 / 0.536 |

Projected to gp3 at 3,000 IOPS shared by the K calls of a round, cold rounds of K = 4 to 6 reach
26 to 40 s, past the 30 s bound; K = 1 projects to 7 to 13 s. That is arithmetic, not a measured
timeout, so non-vacuity (a timeout observed at some K <= 6 cold) was not met by this table. The capped
run below turned the projection into a measurement without changing the fixture. Recall of the filtered
walk is the larger finding: for queries from outside the group it is 0.375 to 0.596, because the
walk stops at the 200,000-tuple cap or the page limit before it finds the true neighbours. Exact
bins answered those collections with recall 1.0 (research-12 R4). The per-collection indexes give 0.94
to 0.99 (Gap 4).

**Before run, fixture 2 at 3,000 read IOPS (2026-12-15; meets non-vacuity).** The same store and
cold method, with Postgres in a container capped at 3,000 read IOPS on the store's device
(`--device-read-iops`; checked by the container's `io.max`, a direct-I/O read test at 3,030 IOPS,
and 2,989 to 3,138 device reads a second during the run). Writes are not capped; the engine runs on
the host. Background load 0, cold phase only, 5 cycles. This is the before baseline the pass bar is
read against.

| Group | K | calls | p50 | p95 | max | timeouts (share) |
| --- | --- | --- | --- | --- | --- | --- |
| G-small | 4 | 60 | 23.9 s | 32.3 s | 33.6 s | 22 (37%) |
| G-small | 6 | 90 | 29.2 s | 33.2 s | 36.1 s | 44 (49%) |
| G-21 | 4 | 60 | 14.4 s | 31.4 s | 32.1 s | 17 (28%) |
| G-21 | 6 | 90 | 16.6 s | 32.1 s | 32.4 s | 29 (32%) |

Every one of the 20 cold blocks had timeouts. All 112 are the production signature: route
`hnsw@600`, `probed_rows=20001`, `completed=false`, PostgreSQL 57014, answered as a bare 500 (the
bench jar predates the search-503 engine half). Reads per block equal 3,000 IOPS times the block's
91 to 98 s, so the uncapped projection held. A7 holds for fixture 2 capped, and A1 is verified for it:
the timeouts are cold random reads of the shared walk, at production storage speed, under bursts of
4 to 6. Harness: `capped_pg.py` and `--read-iops`, and `scripts/bench/rdr270/`, on the local spike branch.
That branch is not pushed: its size files carry production collection names.

Warm baseline for criterion 2 (fixture 2). The single walk, against which warm p50 is read: G-mid 212,
156 and 124 ms at K = 1, 4 and 6; G-21 172, 272 and 236 ms; G-small 85 to 151 ms across K (research-8
and research-7). The research-8 runs shared chas with CI (the continuous-integration test runs; research-11 E7), so this baseline carries
that load. The partitioned figures are in research-11 E6 and E7, and the G-mid and G-21 figures at
10 permits, with p95 and permit waits, are in research-13.

The arm and exact-bin costs behind the design are recorded in research-6 (exact bins, cold and warm),
research-7 (G-small: PCI arms and exact bins) and research-8 (G-mid and G-21: PCI arms against the
walk), at K = 1, 4 and 6. The psql caveat (about 7 ms an arm) and the shared chas host apply to them
(research-11 E7).

Known gaps of the evidence. No PCI over 100,000 rows and no large (L) arm was measured: the fixture's
PCIs are about 45,000 and 28,000 rows, and production's are 110,847 and 100,154 (Gap 2). These are
after-run scenarios in the Test Plan.

### Performance Expectations

None beyond the pass bar; criterion 2 checks the warm cost.

## Finalization Gate

### Contradiction Check

Two tensions. "An engine deploy alone fixes released clients" holds for the success path, but D1's
new reason is not additive, so the deploy waits on the client release. Clients with the Step 5 release then resend
`search_fanout_exhausted` once, paced by the longer of the ladder's next step (2 s on a first refusal) and `Retry-After`, record no shared hold and then raise `SearchFanoutExhausted`, and do not resend `search_statement_timeout`. A3 concerns the 3 of 23 production timeouts
that ran exact (cause not yet read); exact scans still run for selections at or under T.

### Assumption Verification

A5 is verified by argument and pinned by a test. A1, A2 and A7 are verified on fixture 2 (Step 1 and
Step 1b). A3 stays open until the three production exact log lines are read. A4 is retired. A6 is
read (research-11 E11); the running container's environment is not.

#### API Verification

| API Call | Library | Verification |
| --- | --- | --- |
| `runPlainSearchStatement`, `acquireArmSlot`, `armBound`, `FanoutMerger` | engine | Source Search |
| `hnsw.ef_search`, `iterative_scan`, `max_scan_tuples` | pgvector | Source Search (engine use) |

### Scope Verification

The D4 measurement is Phase 1 Steps 1 and 4, in scope and blocking.

### Cross-Cutting Concerns

- **Versioning**: the search-503 not-additive ledger entry (the list of wire changes that old clients cannot take unchanged).
- **Build tool compatibility**: N/A
- **Licensing**: N/A
- **Deployment model**: engine, plus one client release for the new busy reason (Step 5); same code locally and in the cloud.
- **IDE compatibility**: N/A
- **Incremental adoption**: on by default again since 2026-12-22 (it was opt-in from 2026-12-18); the trigger is automatic and `NX_SEARCH_PARTITION=off` returns the single walk
  (Technical Design, Off-switch).
- **Secret/credential lifecycle**: N/A
- **Memory management**: at most arms x `n_results` rows in flight per request.

### Proportionality

Short by request. Hybrid and scoped routes, and prewarm, get their own record if wanted.

## References

- T2 58117 `conexus/prod-log-read-engine-5xx-classification-2026-12-15`; 58166
  `nexus/critique-e61217fe63-search-503-2026-12-15`; 29624
  `nexus/search-latency-root-cause-2026-10-08`; 29845 `nexus_rdr/227-prewarm-decision`;
  57239 `nexus/subscription-scaling-analysis-2026-12-12`; 57703 `nexus/park-stats-baseline-2026-12-14`
- T1 `b9366e48`, `ba18218c` (tag `search-503-structural`)
- T3 `debug-finding-search-per-collection-row-gap-2026-11-10`
- RDR-226, RDR-227; commit `9e738253ef`
- Prod sizing CSVs, `nexus-wt/wren-p32/scripts/bench/rdr229_p32/prod_sizes/`

## Revision History

- 2026-12-14: drafted.
- 2026-12-15: Gate round 1 — PASSED (0 Critical, 6 Significant, 0 ship-blocker(s)); blob `e4b191ecdd59`; critique `nexus_rdr/270-gate-critique-2026-12-15-r2`.
- 2026-12-15: Accepted by Sam (all four accept rulings; ~15:35 PST, confirmed in session ~15:40). Residual dispositions: leaf gate over the planner's set -> 1dc42fdabf + 41910ff6161b (fix checks `nexus_rdr/270-fix-check-2a35dc24fcb1` FAIL, `nexus_rdr/270-fix-check-967ae4a7e2a2` PASS); client step -> same commits and checks; Step 4 configuration -> nexus-w47y6.1; search_statement_timeout per arm -> nexus-w47y6.2; Test Plan no-PCI scenarios -> nexus-w47y6.3; 256 fallback per route -> nexus-w47y6.4; client refan exemption -> nexus-w47y6.5; forceHnsw vs arm-time re-check -> nexus-w47y6.6.
- 2026-12-16: wording amended to reviewed code under standing grant 3: required-set carve-out, outcomes off/error, Test Plan 9 per residual .9 (critique `nexus/critique-ed8a96c0f4-nexus-w47y6.13-2026-12-16-r2`; research `nexus_rdr/270-research-29`).
- 2026-12-16: Step 5 and the two sentences that describe the client resending (D1, Contradiction Check) amended to the reviewed client code under standing grant 3: one resend of `search_fanout_exhausted`, paced by the longer of the ladder's next step (2 s on a first refusal) and `Retry-After`, then the typed error, no shared hold (nexus-w47y6.17, reviewed commit bb287e9636; no design change).
- 2026-12-18: wording amended to reviewed code under standing grant 3: `no_snapshot` covers a leaf whose published required set is absent or older than its age bound (three sweep periods plus the catalog read bound), and a set survives an engine restart as a catalog row (nexus-w47y6.8; `SearchPartitionPlanner`, `PciIndexSweep`, `PciLeafRequiredSetSnapshotIntegrationTest.aSnapshotOlderThanItsAgeBound_readsAsAbsent`); the Existing Infrastructure Audit's Typed 503 row names the engine `SearchFanoutExhaustedException` and the client `SearchFanoutExhausted` (nexus-w47y6.12). No design change.
- 2026-12-18: default of `NX_SEARCH_PARTITION` changed from `on` to `off` by Sam's decision (board ask `rdr270-d4-fail`, option a) after D4 failed at the shipped defaults (criterion 2, warm p50, 5 arm permits; T2 `nexus/rdr-270-step4-d4-results-2026-12-18`). It goes back on only after a passing D4 at `NX_SEARCH_FANOUT_ARM_PERMITS=10` and `NX_POOL_SIZE` of at least 12. The D4 criteria and results are unchanged (nexus-w47y6.16).
- 2026-12-20: D4 criterion 1 changed from zero failed cold requests to at most 5% per group and fewer than with partitioning off, by Sam's decision (board ask `rdr270-cold-bar`, option 1; T2 `nexus/sam-rdr270-cold-bar-5pct-2026-12-20`), from the next run on. The figure was chosen after the Step 3c run, where group g failed 8 of 195 (4.1%) at the Day 2 settings; that run stays a fail, on criterion 3 as well. Criteria 2 to 4 are unchanged (nexus-w47y6.16).
- 2026-12-22: default of `NX_SEARCH_PARTITION` back to on, with `NX_SEARCH_FANOUT_ARM_PERMITS` 10, `NX_POOL_SIZE` 12 and `NX_SEARCH_FANOUT_BUDGET_MS` 25000 as the shipped defaults, by Sam's decision (board ask `rdr270-partition-on`, option 1; T2 `nexus/sam-rdr270-partition-on-2026-12-22`) after the fresh D4 on 16/200 passed criteria 1-4 in s, m and g at these settings (T2 `nexus/rdr-270-step4-d4f-16x200-verdict-2026-12-22`) (nexus-w47y6.19).
- 2026-12-22: the build gate and the operator rebuild job added (Technical Design, Build gate; Day 2 Operations), by Sam's decision (board ask `rdr270-old-indexes`, option 3; T2 `nexus/sam-rdr270-old-indexes-2026-12-22`): the partition takes only a PCI built at `m=16`, `ef_construction>=200`, and an operator-started job rebuilds the others at 16/200 (nexus-w47y6.19). Fix round 2 (same day): a collection of the search with a left-out PCI shuts the whole request (`gate_shut`) instead of getting a no-PCI arm, since Postgres could still pick the old index; a bare POST to the job is a dry run; the route refuses an engine that is not the builder; the run is budgeted per pass.
