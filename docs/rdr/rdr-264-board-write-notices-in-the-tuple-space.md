---
title: "Board write notices in the tuple space: the engine announces each write to the threads and asks projects"
id: RDR-264
type: Feature
status: closed
closed_date: 2026-12-16
accepted_date: 2026-12-06
priority: medium
author: Hal Hildebrand
reviewed-by: self
created: 2026-12-06
related_issues: [nexus-mm7xj, nexus-kp0xx]
---

# RDR-264: Board write notices in the tuple space

> Revise during planning; lock at implementation.
> If wrong, abandon code and iterate RDR.
> Prose: see REGISTER.md beside this template. Write for a smart reader who
> may not know the jargon; define terms on first use; simplified, never
> simplistic.

## Problem Statement

A lab panel on chas (labrun-916r, the "midnite" panel) shows what waits on Sam:
the open asks on the threads board and the due dates of board threads. Its collector polls the
engine once a minute: `GET /v1/memory/list?project=threads`, then `GET
/v1/memory/get` for changed titles and for the answer record of each open ask. The panel holds no nexus token today (264-research-29): no tenant token was copied, and the `board-read` scope from nexus-kp0xx (on origin/develop as `1de72d4a2d`) has not been minted for it. The collector runs as an interim launchd job on Sam's laptop, with the laptop's `nx` login, and pushes a sanitised snapshot to chas. The chas timer is installed and disabled, waiting for the `board-read` token.
Sam's design intent is that a reader like this is driven by the tuple space
(the engine's shared message store, RDR-205), not by polling. RDR-205 left any
wrapping of scratch, memory or plans to an RDR of its own (rdr-205 :537-539,
:1646-1648). This is that RDR. Sam chose it on 2026-12-06: "New nexus RDR, poll
meanwhile".

### Enumerated gaps to close

#### Gap 1: A board reader cannot learn that the board changed without polling

No tuple, event or other signal tells a reader that a row in project `threads`
or `asks` was written. A quiet board still costs one list call a minute, and a
change shows up only at the next poll.

#### Gap 2: Only the engine sees every board write

Board rows are written by `nx` sessions, the ask answer path, the drain and
consolidation paths, imports and renames (the full list is 264-research-2). A notice posted by any one client
misses the others, so the announcement has to come from the engine's memory
write path.

#### Gap 3: The board-read token cannot wait on the tuple space

`board-read` admits only GET on three memory routes. A reader that waits for
notices needs a blocking read on the notice subspace and nothing else in the
tuple space. (RDR-265 Step 3 later added `session/state` to the admitted
subspaces.)

## Relationship to Prior RDRs

Searched the RDR index for: tuple, board, notice, announce, subscribe, memory
write, threads, asks, board-read, LISTEN/NOTIFY, heat. RDR-205 and RDR-211 are
the rule this RDR meets; RDR-220 and RDR-252 are the nearest precedents.

| Prior RDR | Relationship | What it means for this one |
| --- | --- | --- |
| RDR-205 (closed), Linda tuple space over Postgres | Origin of the rule this RDR meets | It shipped the tuple space with named consumers only, excluded "any wrapping of scratch, memory or plans", and said "a consumer not named here needs its own RDR" (`rdr-205-linda-tuple-space-over-postgres.md:537-541`; 264-research-12). This RDR is that RDR for one consumer: notices of writes to two memory projects. It adds one template and no new tuple semantics; it declines `LISTEN/NOTIFY` for the reason RDR-205 gave, since its trigger (a second engine JVM) has not happened. |
| RDR-211 (closed), board, queue and lock templates | Precedent | It met RDR-205's rule the same way ("This is that RDR", `rdr-211-board-queue-and-lock-tuple-templates.md:60-61`) and created `board/<topic>`. The notices do not use `board/<topic>`: that template is client-writable, keeps rows 7 days and caps a topic at 500 live rows (264-research-5). |
| RDR-220 (closed), CI status to the tuple space | Precedent | CI posts are written by an outside adapter through `POST /v1/tuples/out` with a `board-ci` token held to one template (264-research-12). It shows a narrow token scope checked in the tuple handler against the resolved template, which is the shape this RDR uses for the read side. Its own three-segment template (`board/ci/<topic>`) is the precedent for a template of its own instead of a topic under `board/<topic>`. |
| RDR-252 (closed), one responder | Precedent | Its owner stamper is the engine writing tuples itself (`board/OwnerStamper.java:382-383`), with a dim value no client may write. The notices are engine-written too, and the template refuses every client write. |
| RDR-213 (closed), channel delivery | Adjacent, finished | Its per-subscriber announce mode (nexus-q82tk) is the engine's answer to the since-cursor late-commit defect (264-research-6). This RDR does not use it: announce mode writes delivery rows, `board-read` stays strictly read-only, and the consumer accepted the skip with its own look-back read (264-research-13). |
| RDR-209 (closed), heat-based graduation | Constraint | Every tracked memory read bumps `access_count` (`MemoryRepository.java:1262`, `:1278`). A notice on that write would make a reader's own read post a notice that wakes it again, so access tracking posts nothing (264-research-3). Heat is otherwise untouched: the reader's `/get` calls are the ones it makes today, and the `board-read` `/get` records no access (nexus-kp0xx wire entry). |
| RDR-207 (closed), summarization at the expiry boundary | Constraint | Expiry quarantines a row instead of deleting it, and every read hides a quarantined row. For a board reader a quarantine is a delete and a restore is an upsert; the design maps them so. |
| RDR-245 (closed), structured asks; RDR-253 (accepted), session identity | Origin of the two projects | RDR-245 created the `asks` answer records on the `threads` board. RDR-253 added engine-side writes to `threads`: the retitle on identity promote and rename, and the delete of an identity's entry when it is tombstoned or purged (264-research-2). Those writes have no client, which is Gap 2. |
| nexus-kp0xx (bead, not an RDR; closed; on develop since 2026-12-05, engine commit `1de72d4a2d`) | Prerequisite | It adds the `board-read` token scope this RDR widens. This RDR builds on its `BoardReadGuard` and its board-read check in `AuthFilter` (on develop, `AuthFilter.java:348-356`), and cannot land before it (Prerequisites). |

## Context

### Background

The midnite panel (labrun-916r on chas, run by the lab session labrun_79e)
shows Sam what waits on him: open asks and board thread due dates. It is built to read
with a `board-read` token and poll once a minute; today it holds no nexus token and runs from the laptop (Problem Statement). Its
author sent the consumer constraints on 2026-12-06; they are recorded in T2
`nexus_rdr/264-research-1` and this design honours each of them:

- one subspace per project, `threads` and `asks`, named exactly, so `board-read`
  can admit those two and nothing else (RDR-265 Step 3 later added
  `session/state`);
- a notice carries project, title, operation and the row's server timestamp at
  full precision (the `/list` timestamp is whole seconds), and never content: a
  notice is a trigger, not data;
- a monotonic sequence is optional; without one, an hourly `/list` reconcile
  covers gaps;
- a blocking read at the server cap (25 s today; any value from 10 to 60 s works);
- a lifetime of about 10 minutes (1 hour gives margin), because after a restart
  the panel reconciles with `/list` and reads from the tail;
- deletes matter for `threads`, not for `asks`; a rename is a delete of the old
  title and an upsert of the new one;
- one notice per write; coalescing is optional, since the panel dedupes titles
  per wake.

The panel's author answered the first draft's open questions on 2026-12-06
(264-research-13): the since-cursor skip of a late-committing notice is
acceptable, covered by a re-read of the last 60 s after each wake and the
hourly reconcile, and the engine should not close it; `board-read` stays
strictly read-only; retention is 600 s; one parked `/v1/tuples/wait` over both
subspaces at the 25 s cap, with a 400 above it; no sequence number; nothing is
posted on tenant import, because a reader reconciles on start; a rename is a
delete of the old title and an upsert of the new one. They asked one question,
answered under What `ts` means: is a notice's `ts` the same instant as the
row's `timestamp` that `/list` and `/get` show in whole seconds?

The panel's author then fixed the reader rule (264-research-15): dedupe
notices on the tuple id, collect the distinct titles in a batch, and
`GET /v1/memory/get` each title once after the batch; a 404 means deleted and
a 200 means current. The reader's rule relies on neither `ts` nor the order of
notices, and reads `op` only to recognise `reconcile` (accepted, 264-research-29). The one guarantee it needs from the engine is that each committed
write produces at least one notice naming its title, except the exceptions under What a reader can rely on.

The panel's author answered the design again on 2026-12-06 (264-research-29). The
author accepts `op: reconcile`, which re-lists the project through the collector's full
reconcile, and never `/get`s a null title. The author asks for two statements, which
this RDR now makes: a reconcile notice is not counted toward the cap (The cap path), and a 429 on the
two-parked-call limit means back off and retry, not fail (Admission, reader step 6). The author also accepts one re-list per project per wake when several reconcile notices arrive (reader step 3). The
reader parks one call at a time: one `/wait` over both subspaces, and the 60 s look-back read.

Sam's direction on 2026-12-06: "New nexus RDR, poll meanwhile". The panel keeps
polling until this ships and falls back to polling against any engine that
lacks it.

### Technical Environment

- The engine: one Java service (one JVM) in front of Postgres. Memory (T2) rows
  live in `nexus.memory`, written through jOOQ (a Java library that builds
  SQL statements) in `MemoryRepository` and, for
  identity paths, `IdentityBoard`. Every call runs in `TenantScope.withTenant`,
  one transaction per call, with row-level security on the `nexus.tenant`
  setting.
- The tuple space (RDR-205): table `nexus.tuples`, a registry of templates
  loaded from classpath YAML at boot, HTTP routes under `/v1/tuples`, and an
  in-process wait registry that wakes parked readers after a commit. A
  *subspace* is a named partition (`board/ci/nexus-develop`); a *template* is
  the schema a subspace resolves to (`board/ci/<topic>`). A *blocking read*
  (`rd` with a timeout, or `wait` over several subspaces) *parks*: the engine
  holds the call until a matching row commits or the timeout ends. A *since
  cursor* is the `(created_at, id)` pair of the last row a reader saw; a read
  with it returns only rows that sort after it. The *sweep* is the engine's
  periodic job that deletes expired rows.
- A *savepoint* is a marker inside a Postgres transaction: a failure after it
  can be rolled back to it without aborting the rest of the transaction.
- *Quarantine* (RDR-207) marks a memory row hidden from every read without
  deleting it; *restore* clears the mark.
- Token scopes: `AuthFilter` maps each bearer to a tenant and a scope. Narrow
  scopes (`board-ci`, and `board-read`, which kp0xx put on develop at `AuthFilter.java:348-356`) are checked at the
  filter by method and path, and again in the handler.
- Release: an engine change ships as an `engine-service-v*` tag through the
  `engine-release` skill, separately from the conexus client release. This RDR
  changes the client in two ways: the `nx service` help for `--scope board-read` (`src/nexus/commands/service_cmd.py:97`), and a typed error, `BoardReadParkCapError`, for the 429 (the `TupleError` classes moved to the module `nexus.db.t2.tuple_errors`, which `http_tuple_store` re-exports); its behaviour is otherwise unchanged.

## Research Findings

### Investigation

Read the engine at develop `b68827992c` (the worktree's base), the kp0xx commit `1de72d4a2d` on origin/develop (its branch tip was `189c297b63`)
read through `git show`, RDR-205, RDR-209, RDR-211 and RDR-220, and
the tuple templates under `service/src/main/resources/tuples/templates/`. Ran
`nx memory list` against the live tenant for row counts. Line numbers are from the base
unless marked develop. Between the base and origin/develop the cited writer lines of
`MemoryRepository` and the `TupleRepository` park and cap lines are the same; the files
that differ are `MemoryRepository`'s `findByTitle` (develop `:123-138`, the kp0xx tracking switch), the kp0xx
files (`AuthFilter`, `BoardReadGuard`), `MemoryHandler` (the board-read refusal at `:185`), `NexusService` (15 changed lines, which can move the wiring's base lines `:702`, `:896`, `:901`; 264-research-53), and `TenantExport`'s registry (`data("memory")` at
`:486` on the base, `:553` on develop). Records, in T2 project `nexus_rdr`:

| Title | What it holds |
| --- | --- |
| 264-research-1 | The consumer's constraints (documented, from the panel's author) |
| 264-research-2 | The census of every engine path that writes a memory row, by file and line |
| 264-research-3 | The memory writes that change nothing a reader sees, and why each posts no notice |
| 264-research-4 | The in-transaction tuple write that exists today, and the savepoint precedent |
| 264-research-5 | How templates are registered and resolved; field and body limits |
| 264-research-6 | The blocking `rd`, its since cursor, the timeout cap, park slots, and the late-commit skip |
| 264-research-7 | That no monotonic sequence exists for a reader |
| 264-research-8 | Expiry, the 6-hour sweep, the claim-log boot check, `max_live_rows` |
| 264-research-9 | The `board-read` guard and where a tuple-route check has to sit; tenancy of reads |
| 264-research-10 | Live row counts and timestamp precision |
| 264-research-11 | File-size caps on the files this touches; the reflection-derived path test precedent |
| 264-research-12 | RDR-205's consumer rule and `LISTEN/NOTIFY` decision; RDR-211, RDR-220 and RDR-252 precedents |
| 264-research-13 | The consumer's answers to the first draft's open questions (documented) |
| 264-research-14 | Where `nexus.memory.timestamp` is set on each write path, and how `/list` renders it |
| 264-research-15 | The consumer's reader rule: dedupe on tuple id, one `/get` per distinct title per batch (documented) |
| 264-research-16 | The order `rd` and `wait` return rows in, and how `created_at` is stamped |
| 264-research-17 | The `nexus.memory` writer census by file and method |
| 264-research-18 | Wiring: the ten `MemoryRepository` construction sites and the tuple repository's late construction |
| 264-research-19 | The `wait` park with no claimant (`TupleRepository.java:1906-1907`) |
| 264-research-20 | `enforceMaxLiveRows` counts live rows in the subspace, inside the insert's transaction |
| 264-research-21 | The kp0xx commit on origin/develop and the release state |
| 264-research-22 | The tenant-reset route and its registration |
| 264-research-23 | The `created_at` stamp in `writeOut` (transaction start today) |
| 264-research-24 | The look-back arithmetic and its premise (assumed; inferred arithmetic) |
| 264-research-25 | The import callers that move with `MemoryImports` |
| 264-research-26 | The reconcile growth consequence of the cap path (inferred) |
| 264-research-27 | The consumer's rule, as the RDR's own text records it (documented) |
| 264-research-28 | Ties between notices of one write (inferred) |
| 264-research-29 | The panel author's answers of 2026-12-06 on reconcile, the cap, the 429 and the reader's parking (documented) |
| 264-research-30 | The `removeOwned` order: board deletes precede the audit insert |
| 264-research-31 | Where a park slot is taken: after the immediate probe, in `rd`, `wait` and `in` |
| 264-research-32 | `RequestContext.Principal` and why it is a thread-local, not an exchange attribute |
| 264-research-33 | Duplicate template names are refused; the package-private registry core is the test seam |
| 264-research-34 | The writer census by method, with the registry entry and the raw-SQL writer |
| 264-research-35 | The Step 1 gate's two tests, and the advisory-lock precedent in `BoardTopicLock` |
| 264-research-36 | Wiring counts for construction and `importRow` call sites; the upsert clock line |
| 264-research-37 | The `since` cursor is strict on `(created_at, id)`: exclusive |
| 264-research-38 | The read limit clamp, and that an ascending response carries no `limit` |
| 264-research-39 | `IdentityBoard.deleteEntries` is a count, filtered to project `threads` |
| 264-research-40 | Callers of the identity retitles, including the race test |
| 264-research-41 | The board-read refusal text, its three sites and its two pins |
| 264-research-42 | Existing `lock_timeout` settings in the changelogs |
| 264-research-43 | The p35c census script's line-keyed reason strings and its `--write` |
| 264-research-44 | Expiry clock on the tuple insert and the refire path (line 701 corrected by -54) |
| 264-research-45 | File-size ceilings for `MemoryRepository` and `TupleRepository` |
| 264-research-46 | The `/park_stats` body and its dispatch |
| 264-research-47 | `ExecuteListener` already used in service tests |
| 264-research-48 | No write method of `MemoryRepository` calls another (line 634 corrected by -49) |
| 264-research-49 | Correction to -48 |
| 264-research-50 | labrun_79e accepts paged look-back with id dedupe and a page budget (documented) |
| 264-research-51 | Pages per look-back window at the cap (assumed; inferred arithmetic) |
| 264-research-52 | Call sites of `parseImportRow` in `MemoryHandler` |
| 264-research-53 | Base-to-develop differences in `service/src/main` |
| 264-research-54 | Correction to -44: the insert's expiry is line 701 |
| 264-research-55 | The template count pins, and that no shipped template has an `op` dimension |

#### Dependency Source Verification

| Dependency | Source Searched? | Key Findings |
| --- | --- | --- |
| Engine `MemoryRepository`, `IdentityBoard`, `IdentityFenceReads`, `TenantImportLoad` | Yes | Every runtime write to `nexus.memory` (264-research-2, -3) |
| Engine `TupleRepository`, `TupleWaitRegistry`, `TupleHandler` | Yes | `drainReplaceWithin` writes inside a caller's transaction; `rd` and its cursor; 25 s timeout cap; 1 s re-run timer; 16 global park slots (264-research-4, -6) |
| Engine `TemplateRegistry`, `TemplateSchema`, `TupleLimits` | Yes | Classpath template list; segment-count resolution; pinned key values; 256-byte field and 4096-byte body limits (264-research-5) |
| kp0xx `BoardReadGuard`, `AuthFilter` | Yes, on develop (`AuthFilter.java:348-356`; 264-research-21) | Method and URI checks only; the body is never read (264-research-9) |
| Postgres sequences and savepoints | No (general Postgres behaviour) | A sequence value is not returned on rollback, and values are allocated before commit; a savepoint rollback leaves the outer transaction usable. Inferred, not read; the savepoint behaviour has an in-repo precedent (264-research-4). |

### Key Discoveries

- **Documented**: the board-read panel needs per-project subspaces, a content-free
  notice with a full-precision timestamp, a blocking read at the server cap, and
  a lifetime of about 10 minutes (264-research-1).
- **Verified**: the memory write surface is small and closed. Runtime writes to
  `nexus.memory` are jOOQ statements in `MemoryRepository` (put, replace,
  put-or-merge, delete by title and by id, expire, restore, merge, import one
  and batch), in `IdentityBoard` (two retitles and one delete, all in project
  `threads`) and in the tenant import load. There is no rename route; the two
  ways a row changes title are a put with `replaces` and the identity retitle
  (264-research-2).
- **Verified**: several writes must post nothing. Access tracking on a read,
  the identity stamp after a write, the rollup mark, the reap of already-hidden
  rows, and the tenant import into an empty tenant (264-research-3).
- **Verified**: a tuple can be written inside another repository's transaction
  today (`TupleRepository.drainReplaceWithin`, `TupleRepository.java:973`),
  with the wake signalled after commit (`:952`) (264-research-4).
- **Verified**: a new subspace family needs its own template, loaded from a
  classpath YAML named in `TemplateRegistry.java:96-101`, with no database
  change. A two-segment `board/threads` would resolve to the client-writable
  `board/<topic>` (264-research-5).
- **Verified**: the blocking `rd` with a since cursor exists, its timeout is
  capped at 25 s by default and refused above the cap, and its cursor can
  permanently skip a row whose transaction started before, and committed
  after, a row the reader already read (264-research-6).
- **Verified**: no monotonic sequence is available, and a new one would not
  make a gap mean a lost notice (264-research-7).
- **Verified**: a memory row's `timestamp` has no database default and no
  trigger. Put, put-or-merge and merge set it from the engine's Java clock;
  import writes the client's value; expire, the replaced row's quarantine,
  restore and the identity retitle leave it unchanged. `/list` and `/get` drop
  the fraction of a second. Every write statement can return the stored value
  itself (264-research-14).
- **Documented**: the consumer accepts the design's open points as drafted,
  with 600 s retention and one parked `wait` (264-research-13), and reads with
  a rule that needs only one guarantee: at least one notice naming the title
  of each committed write, except the exceptions under What a reader can rely on (264-research-15).
- **Verified**: within one subspace, `rd` and `wait` return the visible rows
  after the cursor in `(created_at, id)` order (264-research-16). Today's tuple writes
  stamp `created_at` from `DSL.currentOffsetDateTime()` (264-research-23), which the
  repository's javadoc reads as the transaction start (rendering inferred, not read).
- **Inferred, not read**: the notices of one write can share a `created_at` microsecond,
  and the id breaks such a tie arbitrarily (264-research-28). The design does not use
  the order of notices within a write.
- **Verified**: `board-read`'s guard sees method and URI only; a subspace in a
  POST body has to be checked in the tuple handler (264-research-9).
- **Verified**: `MemoryRepository.java` is exactly at the 1500-line cap and
  `TupleRepository.java` is over it, so the new code lives in new modules
  (264-research-11).
- **Verified by a live read**: 28 `threads` rows and 225 `asks` rows on
  2026-12-05; the current longest title is under 100 characters. The write rate
  per day was not measured (264-research-10).

### Critical Assumptions

- [x] An engine path can write a tuple inside the memory write's transaction. —
  **Status**: Verified: `drainReplaceWithin(DSLContext ctx, ...)` does exactly
  this for the aspect drain, and the private `writeOut(ctx, ...)` it sits beside
  takes the caller's context (`TupleRepository.java:658`, `:973`;
  264-research-4). — **Method**: Source Search
- [x] A failed notice insert can be undone without aborting the memory write. —
  **Status**: Verified by precedent: `IdentityBoard.retitleKeepingTaken` sets a
  savepoint, and on a failure rolls back to it and lets the caller's
  transaction go on (`IdentityBoard.java:81-91`; 264-research-4). Phase 1
  Step 4 tests it for the notice. — **Method**: Source Search
- [x] Every write that changes what a board reader sees is in the census.
  **Status**: Verified for the current census (develop `b68827992c`; 264-research-2, -3, -17). The `nexus.memory` writers in `service/src/main` are `MemoryRepository` (upsert via `doUpsert`, delete, deleteById, expire, reap, restore, insertSummary, mergeMemories, replaceMemory, putOrMerge, importRow via `doImport`, importBatch, and the access-tracking writers `trackAccess` and `batchTrackAccess`, exempt by design), `IdentityBoard` (retitle and retitleKeepingTaken through `setTitle`, and deleteEntries), `IdentityFenceReads` (the identity stamp), and `TenantImportLoad` (one generic `INSERT ... SELECT` per registry table, with `memory` among them: the registry entry is `data("memory")` at `TenantExport.java:553` on develop, `:486` on the base). The full census by method, with lines, is 264-research-34. A writer added later is caught by the source scan in Phase 1 Step 4, which fails on any writer it cannot classify and on a count below the census.
  **Method**: Source Search
- [ ] A since-cursor reader that repeats a short look-back read catches the
  notices the cursor skips. **Status**: Unverified. It holds when a notice's
  commit latency (the time from its insert to the commit, which includes the
  remaining notice inserts of its write) plus the consumer's look-back interval (at most
  25 s, a consumer obligation and not an engine fact) is under the look-back
  window of 60 s, that is, a commit latency under 35 s (264-research-24). The
  commit latency was not measured; Step 4 measures the per-notice cost, and the per-write limit bounds the tail at 501 inserts to one subspace, and at 1,002 across the two (500 notices and one reconcile to each). The consumer accepted the 60 s window with
  the hourly reconcile (264-research-13). Phase 1 Step 4 checks the stamp: each
  notice's `created_at` is not earlier than its write's last statement. The
  consumer's first-week reconcile is the production check. **Method**: Spike
  (Phase 1 Step 4 and the first-week reconcile)
  **Evidence at close (2026-12-16)**: still open as a verified claim. The Step 4
  bench (nexus-mm7xj.4 comment, one run, one host) puts the tail bound at 3.09 s
  (1,002 notices at 1.09 ms plus the 2 s lock wait; 3.29 s at the put's 1.285 ms
  per notice) against the 35 s allowed. No production commit-latency datum
  exists. The first-week report (nexus-mm7xj.9) found one change in 124 hourly
  reconciles, at 2026-12-16 03:21:38Z, which the next ordinary notice pass named
  1 to 3 s later: the reconcile ran ahead of delivery, which is not the
  late-commit window. The bench is the only support for this assumption.
  **Disposition**: accepted unverified at close by Sam, 2026-12-16 (in session, ask rdr264-assumption4: "Accept unverified"), on the bench's margin (3.09 s against 35 s) and a first week with no skipped notice.
- [x] The extra statements on a `threads` or `asks` write cost little. —
  **Status**: Measured in Phase 1 Step 4 (`MemoryNoticesMeasurementTest`, one run
  on chas `lab-m`, 2026-12-06; nexus-mm7xj.4 comment): a `threads` put with a
  notice took 1.905 ms against 0.620 ms with none, 1.285 ms added (300
  interleaved warm puts each); one 500-notice import took 585.6 ms against
  40.7 ms without, 1.09 ms per notice (median of 3). There was no target set in
  advance. One run on one host. — **Method**: Spike

**Method definitions**:

- **Source Search**: API verified against dependency
  source code (standard method for libraries)
- **Spike**: Behavior verified by running code
  against a live service (for opaque services only)
- **Docs Only**: Based on documentation reading alone
  (insufficient for load-bearing assumptions)

## Proposed Solution

### Approach

The engine posts one notice tuple for every write that changes what a reader of
project `threads` or `asks` sees, from inside the memory write's own
transaction, whoever made the write. A notice says which row changed and how,
and nothing about its content. Notices go to two subspaces, one per project,
under a new engine-only template with a 10-minute lifetime. The `board-read`
token is widened to admit a blocking read with a since cursor on exactly those
two subspaces, and nothing else in the tuple space. (Later widened: RDR-265
Step 3, nexus-9hs8z.3, added `session/state` to the admitted subspaces; see
`BoardReadGuard.ADMITTED_SUBSPACES` on develop. This RDR's admission is the
two notice subspaces.) Readers that miss a notice
recover by reconciling with `/v1/memory/list`, as they do now.

Terms: an *upsert notice* means "re-read this title"; a *delete notice* means
"this title is gone from reads". A *reconcile* is the reader's full
`/v1/memory/list` (or `/all`) of a project, compared with what it holds.

### Technical Design

#### The template and its subspaces

A new classpath template, `service/src/main/resources/tuples/templates/memory-notice.yaml`,
named in the registry's load list (`TemplateRegistry.java:96-101`):

```text
name: notice/memory/<project>
keys:        project, pinned to the values {threads, asks}
dimensions:  op (string, required): upsert | delete | reconcile
id_from:     keys+nonce          (the nonce is a random UUID per notice, as OwnerStamper does)
take:        enabled: false      (read-only; nobody claims a notice)
retention_seconds: 600
max_live_rows:     5000
doc:         summary, writers (the engine alone), readers (a board-read panel; nx tuple rd), fields
```

Illustrative; the YAML is the authority and its parser decides the exact field
spelling. The two subspaces are `notice/memory/threads` and
`notice/memory/asks`. Three segments keep them off `board/<topic>`, which
resolves by segment count (264-research-5).

Why a fresh id per notice: with `id_from: keys` a second write to the same
title would be a refire, which moves only `expires_at` and keeps `created_at`
(`TupleRepository.java:742-745`), so a reader holding a cursor past the first
notice would never see the second. A random nonce makes each write its own
row, an append-only log as `board/<topic>` is.

Why 600 seconds: a notice is useful only to a reader that is running. A
restarted reader takes the tail cursor and reconciles, so it never needs a notice
older than its own restart (264-research-1). Ten minutes covers a reader's
network drop or an engine restart (tuples persist in Postgres across it).
The panel's author first asked for about 10 minutes with 1 hour as margin,
then settled on 600 s (264-research-13); the template's retention is a
ceiling, and raising it later is one YAML value.
Expired rows stop being readable at once and are deleted by the 6-hour sweep
(264-research-8). The claim-log boot check (claim-log TTL greater than
retention plus one sweep interval) holds with the 180-day default.

Why `max_live_rows: 5000`: it bounds a runaway writer. Live rows are the
unexpired ones. The cap counts per subspace, which is per project (`TupleRepository.java:781-792`), so it allows 5000 live notices for `threads` and 5000 for `asks`: 5000 notices in any 600-second window. A write that posts one notice (a put) counts as one, and a write that posts two (a rename posts a delete and an upsert) counts as two, so the cap is about 5000 writes to one project only when each posts one notice. A write past
the cap still commits; its notices after the first refusal are dropped and logged, and one reconcile notice tells readers to re-list (below).

#### The notice

```text
keys:  {"project": "threads"}
dims:  {"op": "upsert"}
body:  {"project": "threads", "title": "<title>", "op": "upsert",
        "ts": "2026-12-06T14:03:07.123456Z"}
body:  {"project": "threads", "title": null, "op": "reconcile", "ts": null}
```

- `title` is in the body, not in a key or dim, because a key or dim value is
  limited to 256 bytes and a memory title is unbounded (264-research-5). The
  body limit is the global 4096 bytes. A title too long for the body is
  replaced by `"title": null, "title_omitted": true`; a reader treats that
  notice as "reconcile this project now". Today's titles are under 100
  characters (264-research-10).
- `ts` is a row timestamp, so it is set only on upsert and delete notices; a
  reconcile notice names no row and carries `ts: null`. For an upsert or a delete,
  `ts` is a value of the row's `timestamp` column, returned by the
  statement that made the change (`RETURNING timestamp`, in the same
  transaction), never a second read of any clock. For an upsert it is the
  column after the write; for a delete it is the column as the row stood when
  it was removed or hidden. It is rendered as ISO-8601 UTC with exactly six
  fractional digits (microseconds, the column's precision), so two values
  compare as strings. See What `ts` means, below.
- Expiry. A tuple insert's `expires_at` comes from the write's own clock call (`TupleRepository.java:701`, 264-research-54), so a notice's 600 s runs from its transaction's clock call, not from its own insert (inferred, not read: that call renders as the transaction start, 264-research-16). Its `created_at` is the stamp argument `createdAt` in `outWithin`: `clock_timestamp()` for a notice.
- No sequence number. None exists, and a new one would not make a gap mean a
  lost notice (264-research-7). The reader's tuple cursor and the reconcile
  take its place.
- `op` has three values. `upsert` means re-read this title. `delete` means this title is gone from reads. `reconcile` means re-list the project: its `title` is null, and the engine posts it only on the cap path. A reader that sees `op: "reconcile"` re-lists the project.
- No content, tags, session, agent or identity.

#### What `ts` means

Where the stored value comes from, per write (264-research-14):

| Write | Row `timestamp` after the write | Notice `ts` |
| --- | --- | --- |
| put; replace's new row; put-or-merge, inserted | engine Java clock at the write (`MemoryRepository.java:1460`) | the stored value |
| put-or-merge, merged; merge's kept row | engine Java clock at the write (`:1202`, `:970`) | the stored value |
| import, import batch | the client's value, verbatim (`MemoryHandler.java:895-900`) | the stored value |
| restore | unchanged (`:759-766`) | the stored value, which is the row's old timestamp |
| identity retitle | unchanged (`IdentityBoard.java:96-99`) | delete and upsert both carry the row's unchanged timestamp |
| replace's old title; expire | unchanged; only `quarantined_at` is stamped (`:1115`, `:712-715`) | the row's timestamp as it stood (delete notice) |
| delete, delete by id, merge's deleted rows, identity entry delete | row removed | the removed row's last timestamp (delete notice) |
| reconcile (cap path) | no row | null |

What a reader may assume:

1. For an upsert notice, `ts` is exactly the instant stored in the row's
   `timestamp` column by that write, at full stored precision. Cut to whole
   seconds (the fraction dropped, not rounded), it is the value `/list` and
   `/get` showed for the row right after that write (`MemoryRepository.java:63-64`).
   Phase 1 Step 4 tests this equality against the column and against `/get`.
2. For a delete notice, `ts` is the `timestamp` the row held when it left
   reads. When no write came between, it equals the `ts` of that row's last
   upsert notice. It is not the time of the delete.
3. `ts` is not the time of the write and is not monotonic per title: a restore
   and an identity retitle keep the row's earlier timestamp, and an import
   carries the client's timestamp, which may be older than anything already
   seen.
4. So `(project, title, ts)` does not identify one notice. A put followed by a
   delete with no write between gives two notices with the same triple, and a
   restore repeats the triple of the upsert before the quarantine. The tuple
   `id` that `rd` and `wait` return is unique per notice. The consumer's
   reader dedupes on it and does not use `ts`, and reads `op` only to recognise `reconcile` (264-research-15, -29);
   `ts` and `op` are there for a reader that wants them.
5. A reconcile notice has `title: null` and `ts: null`. A reader that sees
   `op: "reconcile"` re-lists the project and takes no timestamp from the notice.

Why read back and not take a clock: the instant the reader compares against
is the stored column, and the stored value can differ from the Java value the
engine computed (the JVM clock may carry nanoseconds and the column keeps
microseconds; inferred, not read). Returning the column from the write
statement removes that question. The write statements can return columns in
the same statement (`RETURNING`, already used by upsert, import and `reap`;
264-research-14), so this costs no extra statement.

#### Which writes post which notices

Only rows in project `threads` or `asks` post. For any other project the cost
is one set lookup and no tuple SQL. The `RETURNING` columns named below are added to the project's own statement for every project, which adds no statement. Each path below is from 264-research-2; the
statement that changes the row returns the project, title and `timestamp` it
changed (`RETURNING`), so a delete by id or a merge still knows what to
announce, and `ts` comes from the same statement. The identity retitle also
reads the entry's old title in the select that finds the entry, since an
`UPDATE ... RETURNING` gives only the new title.

| Write | Notices |
| --- | --- |
| `upsert` (`POST /v1/memory/put`) | upsert of the title |
| `replaceMemory` (put with `replaces`) | delete of the replaced title (it is quarantined), upsert of the new title |
| `putOrMerge`, inserted | upsert of the title |
| `putOrMerge`, merged | upsert of the best-match row's title, which is not the requested title |
| `delete`, `deleteById` | delete of the deleted row's title, when a row was deleted |
| `expire` | delete of each quarantined row's title |
| `restore` | upsert of the restored row's title |
| `mergeMemories` | upsert of the kept row's title, delete of each deleted row's title |
| `importRow`, `importBatch` (`/import`, `/import_batch`) | upsert of each title |
| `IdentityBoard.retitle`, `retitleKeepingTaken` | delete of the old title, upsert of the new one, when the title changed |
| `IdentityBoard.deleteEntries` (called by `IdentityRetention.removeOwned`) | delete of each deleted entry's title, posted by removeOwned's caller after its audit insert |

A rename is therefore always a delete of the old title and an upsert of the new
one, as the consumer asked. A write that changes nothing (a delete that found
no row, a retitle refused as `title_taken`) posts nothing.

Writes that post nothing, each for its reason in 264-research-3: access
tracking on a read (`trackAccess` and `batchTrackAccess`), the identity stamp after a write, the rollup mark of
`insertSummary`, `reap` (it deletes rows a quarantine already hid, and their
delete notice went out then), the tenant import load (it fills an empty tenant;
a reader reconciles when it starts), and Liquibase changesets.

The identity deletes are the one path where the rule needs a change of place.
`IdentityRetention.removeOwned` deletes the board entries first (`IdentityRetention.java:77`),
then the mailbox, work, membership and record rows, and the caller's audit insert follows
(`:132` for the purge, `:174` for the tombstone pass). So `IdentityBoard.deleteEntries`
posts nothing. It returns the `(title, timestamp)` of each row it deleted, by a `DELETE ... RETURNING project, title, timestamp` (today it returns a count, `IdentityBoard.java:128-130`; 264-research-39), and `removeOwned` returns them with its
counts, and the caller posts the delete notices after its audit insert, so they are the
transaction's last statements (264-research-30). The purge's scratch delete runs after
the commit (`:143-144`) and posts nothing. `deleteEntries` therefore takes no poster.

For a write that posts several notices, notice k's `created_at` trails the commit by the
remaining notice inserts and the commit. The commit-latency premise (Critical Assumption 4,
Risks) covers that whole tail, measured from each notice's own insert. The per-write limit caps that tail at 501 inserts to one subspace, 1,002 across the two subspaces (500 notices and one reconcile to each).

#### What a reader can rely on

The guarantee: every committed write that changes what `/v1/memory/get` or
`/v1/memory/list` returns for a row in `threads` or `asks` produces at least
one notice naming that row's title, in that project's subspace, committed in
the same transaction as the write. A write that names two titles (a rename, a
replace, a merge) produces a notice for each. Checked against every path in
the census (264-research-2), using the table above:

- put, replace (both titles), put-or-merge (the row actually changed), delete
  and delete by id (when a row was removed), expire (each row it hides),
  restore, merge (the kept row and each deleted row), import and import batch
  (each row, including an overwrite that changes nothing), the identity
  retitle (both titles) and the identity entry delete (each entry): each
  returns the changed rows from its own statement and posts for each. A write
  that changes no row (a delete that found nothing, a retitle refused as
  `title_taken`, a put refused by the identity fence) posts nothing and
  needs nothing.

The exceptions, each covered by the reader's reconcile:

- **A failed notice insert.** The write commits without this call's notices and the
  engine logs `memory_notice_failed` (Transaction semantics, step 3). One savepoint covers every notice of one `MemoryNotices.post` call: a failure rolls them all back together and drops the call's pending cap reconcile, and a reconcile notice takes its own savepoint.
- **The cap path.** A write past the subspace's `max_live_rows` commits; the notices
  after its first refusal are not posted, and one `reconcile` notice for the project is
  posted instead (The cap path). The reader re-lists the project on it.
- **The tenant import load.** It fills an empty tenant and posts nothing; a
  reader reconciles when it starts (264-research-3, -13).
- **No tuple engine.** With the tuple engine off there is no poster, and notices are skipped (Wiring).
- **Writes that post nothing by design**, because they change nothing the
  reader acts on: access tracking (it changes `access_count` and
  `last_accessed`, which `/get` shows, and a notice there would loop the
  reader through its own reads), the identity stamp (`identity` is not a
  field `/get` returns; `MemoryHandler.java:950-967`), the rollup mark, `reap`
  (it removes rows already hidden, whose delete notice went out at
  quarantine), the tenant reset route (below), and Liquibase changesets.

The tenant reset route (`POST /v1/_test/tenant-reset`) is also by design. It is registered only with `NX_TEST_TENANT_RESET_ROUTE=1` (`NexusService.java:1072-1076`), and the engine writes no `nexus.memory` row in it: the harness deletes its rows and calls the route after the DELETE (`TenantResetHandler.java:24-25`). The route aborts the tenant's parked waits (`TupleRepository.java:354-360`) and clears its TokenCache, which closes the old bearer (`NexusService.java:1091-1092`).

The order, as a fact and not a promise: within one subspace, `rd` and `wait`
return the notices visible to the reading statement that sort after the since
cursor, in ascending `(created_at, id)` order (`TupleRepository.java:1336-1343`,
`:1381-1383`; 264-research-16). Each notice's `created_at` is `clock_timestamp()`
at its own insert, and the notices are the last statements of their write (see
Transaction semantics). So `created_at` is the instant the notice was written,
not the transaction start. Notices of one write differ by the time between their
inserts, and two of them can share a microsecond. A tie is broken by the id, a
hash over a random nonce, which is arbitrary (inferred, not read: two inserts in
one transaction can land on the same microsecond; 264-research-28). Order is
therefore defined across writes, and the notices of one write are a set.

A notice can become visible after one with a later `created_at` that the reader
has already passed, and the cursor never returns it. The reader's 60 s look-back
read bounds that: it returns again every visible notice whose `created_at` is
within 60 s before the cursor, page by page (reader step 4). A skipped notice's `created_at` trails the cursor
by at most its commit latency plus the look-back interval, so the look-back
catches it while that sum is under 60 s: a commit latency under 35 s with a
25 s interval (What a reader can rely on, Critical Assumptions). The hourly
reconcile covers a longer one. Because the reader acts on distinct titles with a
fresh `/get` and never on `ts` or on order (it reads `op` only for `reconcile`), a batch that holds an upsert and a
delete of one title in either order ends with the right state: the `/get`
answers what is current.

#### Transaction semantics

The rule is that a transaction's notice inserts are its last statements: the write's own statements run first, then its notice inserts, then the commit. The notice is written in the memory write's transaction, as the last statements
of the write:

1. The write runs as today and returns the rows its statements changed
   (`RETURNING`).
2. If the change touches `threads` or `asks`, the engine sets a savepoint, writes
   each notice through the tuple repository's in-transaction write with
   `created_at` set to `clock_timestamp()` at that insert, and releases the
   savepoint. `writeOut` stamps `created_at` today with
   `DSL.currentOffsetDateTime()` (`TupleRepository.java:701-702`), so the
   in-transaction path takes the stamp as an argument, and the other tuple writes
   keep theirs (264-research-23). Postgres's `clock_timestamp()` returns the
   instant of the call, where `current_timestamp` returns the transaction start
   (inferred, not read: Postgres manual).
3. If a notice insert fails, with any `TupleException` or database error (a lock timeout included), the engine rolls back to the
   savepoint, logs `event=memory_notice_failed tenant= project= op= reason=`, and
   lets the memory write commit. A board write is never refused because its
   notice could not be posted. A notice refused by `max_live_rows` takes the cap
   path below.
4. After the transaction commits, each subspace the write posted to is signalled on the wait
   registry. `MemoryRepository` signals it itself, right after its own `withTenant` returns; the identity callers signal after their transaction commits, as `drainReplaceWithin`'s callers do
   (264-research-4). Where a path does not signal (an identity sweep, say), a
   parked reader still finds the row within one second, on the wait registry's
   re-run timer (264-research-6).

The per-write limit. A write posts at most 500 notices to one subspace in its transaction (upsert and delete notices; a reconcile notice is outside that count). When a 501st notice would be posted, the engine stops posting to that subspace and posts one reconcile notice for the project by the cap path below, logging `event=memory_notice_cap ... reason=write_limit` once. So notice 1 of a write trails its commit by at most 501 inserts to one subspace, and by up to 1,002 across the two (500 notices and one reconcile to each), a latency bound of 1,002 times the per-notice cost, which Phase 1 Step 4 measures (Prerequisites). The limit is per subspace because a write can reach both: `importBatch`, `expire` and `mergeMemories` can name both projects.

The cap path. On the first cap refusal for a subspace within one write's
transaction, the engine stops posting further notices to that subspace in that
transaction, logs `event=memory_notice_cap tenant= project= subspace= reason=cap` once, and
posts one notice with `op: "reconcile"` for the project. A reconcile notice is
exempt from the cap through the cap-exempt flag of `outWithin` (the flag skips `enforceMaxLiveRows` and nothing else), and at most one is posted per transaction per
subspace. A new reconcile notice replaces the live one for the same project and
subspace (the old row is removed in the same transaction), so at most one
reconcile row per project and subspace is live, and a reader whose cursor has
passed the old one still sees the new one, with a later `created_at` and a new
id. The replace is done in the write's transaction, in this order. `MemoryNotices`
takes `pg_advisory_xact_lock` keyed on (tenant, subspace, reconcile), in the two-key form
`BoardTopicLock` uses (264-research-35), so two writers that reach the cap at once
serialise on that key. Reconcile locks are taken in sorted project order (`asks`, then `threads`), so two writers that stop in both subspaces at once lock in one order. The 2 s bound, `SET LOCAL lock_timeout = '2s'` (the changelogs set a lock timeout the same way, 264-research-42), covers the whole `post()` call, the main notice inserts included, and stays through the reconcile insert; `post()` restores the caller's setting after the last reconcile. A timeout, on a main insert or on the reconcile lock wait, rolls back to the savepoint and is logged as `memory_notice_failed`, so the write still commits. Under the lock it deletes the live reconcile row of the project
and subspace, if there is one, and then inserts the new one through `outWithin` with a
new nonce and so a new id. Without the lock, two transactions could each see no live
reconcile row and each insert one, and the "at most one live" rule would fail under
concurrency. The reconcile row is not counted toward the cap: the count of live rows in
`enforceMaxLiveRows` must skip rows whose `op` dimension is `reconcile`, and only in the notice template (no shipped template declares an `op` dimension today, 264-research-55), so the cap
bounds upsert and delete notices and the live reconcile row adds at most one row per
subspace. That count predicate is a proposed change (inferred, not read: the count is
in `TupleRepository.java:781-792`, and `writeOut` (`TupleRepository.java:658`) binds the dims into `TUPLES.DIMS`). A reader that sees
`op: "reconcile"` re-lists the project.

What this gives: a rolled-back write leaves no notice, because the notice rolls
back with it. A committed write has a notice unless step 3 fired, and step 3
always leaves a log line. A cap refusal leaves its log line and a reconcile
notice. Posting after commit in a second transaction was considered and rejected
(Alternative 2).

Cost on the write path, for `threads` and `asks` writes only: a savepoint and its
release, the `tuple_tenants` refresh the insert path makes (`maintainTenant`, at most once a
minute per tenant: a write, not a read, which serialises that tenant's writers on one row), the `max_live_rows` count, and the insert itself
(264-research-8). Not measured; Phase 1 Step 4 measures it.

#### Code placement

- A new class `MemoryNotices` in `dev.nexus.service.db` holds the project
  filter, the body builder, the savepoint, the logging and the list of
  subspaces to signal. `MemoryRepository` and `IdentityBoard` call it with the
  rows their statements returned.
- `MemoryRepository.java` is at its 1500-line cap and `TupleRepository.java` is
  over its cap (264-research-11). Before adding to either, the implementation
  moves code out: the three import methods and the `ImportRow` record leave
  `MemoryRepository` for a `MemoryImports` class, and `drainReplaceWithin`
  moves with the new in-transaction `out` into a small class beside
  `TupleRepository` (for example `TupleWritesWithin`), with `writeOut` and the
  preparation it needs made package-private. The exact split is the
  implementer's; the rule is that `MemoryRepository` stays at or under its 1,500-line cap and `TupleRepository` gains no net line: it is listed in `scripts/file-size-exceptions.txt` at 3587, and growth there is reported with its delta (264-research-45). The `DrainWrite` result type that moves with `drainReplaceWithin` is package-private in `TupleWritesWithin` (it was public before the move).
- Two test seams live in production classes: `ExecuteListenerSeam` (`dev.nexus.service.db`; `TenantScope` calls it for every transaction it opens, and in production it is one volatile read of an empty listener) and the `MemoryNotices.Probe` interface (a no-op; its hooks run inside the savepoint just before a notice insert and after a subspace's first cap refusal).

Wiring, as the current code stands (264-research-18, -25):

- `MemoryRepository` is built in `NexusService.java:702` (`new MemoryRepository(tenantScope)`) and in nine test classes. Its constructor gains the notice poster, so ten construction sites change: that one and nine in `service/src/test` (`MemoryRepositoryReplacesTest`, `MemoryRepositoryTest`, `TenantPoolingIsolationTest`, `PgBouncerTenantIsolationTest`, `MemorySearchPageTest`, `MemoryRepositoryQuarantineTest`, `MemoryRepositoryWritePathQuarantineTest`, `MemoryRepositoryQuarantineReadPathTest`, `db/MemorySearchPageStatementsTest`). The javadoc at `MemoryRepository.java:42` is not a site.
- The tuple repository is built later, by `TupleRepository.fromEnv` at `NexusService.java:896`, and `tupleRepo` is null at `:901` when the tuple engine is off. The poster therefore cannot be built from `tupleRepo` at line 702. The implementer either builds the tuple repository earlier or passes a holder that `NexusService` fills at `:896`. With no tuple engine the poster is absent and notices are skipped.
- `IdentityBoard`'s static methods `retitleKeepingTaken` and `retitle` take the poster as an argument; `deleteEntries` takes none, and its caller posts (see the identity deletes above). Their callers are `IdentityRetention.java:77` (deleteEntries) and `IdentityRepository.java:297` and `:701`, `IdentityBoard.java:66`, the test `IdentityAliasReadAndRetitleRaceTest.java:68` (264-research-40), and `IdentityRetention` is built at `IdentityRepository.java:94`, so those signatures and constructors change. `IdentityRetention` takes the poster as well: its purge and its tombstone pass post the removed titles after their audit insert.
- `MemoryRepository`'s write methods keep their return types: `long` (`upsert`, `importRow`), `boolean`, `int` (`importBatch`), `long[]` (`putOrMerge`), a record (`expire`, `replaceMemory`) or `void` (`mergeMemories`) (`MemoryRepository.java:95`, `:646`, `:657`, `:685`, `:759`, `:952`, `:1040`, `:1163`, `:1320`, `:1363`). Each one posts its notices inside its own `withTenant` and signals the wait registry itself, right after that `withTenant` returns. None calls another public write, so no signal is nested (264-research-48, -49). `IdentityBoard`'s static methods are the exception: their transaction belongs to `IdentityRepository` and `IdentityRetention`, so `retitleKeepingTaken` and `retitle` return the subspaces they posted to, and those callers signal after commit.
- The import move: `MemoryHandler.java:747` (`importRow`) and `:817` (`importBatch`), and the `ImportRow` and `parseImportRow` uses at `:745`, `:790`, `:797`, `:800`, `:802`, `:886` and `:924`, move with `MemoryImports`. The 17 `importRow` lines in the five test files that construct `MemoryRepository` change with them, and so do the `importBatch` lines of `MemoryRepositoryWritePathQuarantineTest` (264-research-36). This RDR edits the callers and keeps no delegating stubs in `MemoryRepository`. Three signatures change beyond those named above: `MemoryHandler`'s constructor and `TenantDataRoutes.register` take the `MemoryImports`, and `IdentityRepository`'s constructors take the `MemoryNotices` poster (which it hands to `IdentityRetention` and to the `IdentityBoard` calls).

Interfaces (illustrative; verify signatures during implementation):

```text
// TupleWritesWithin (new), inside the caller's tenant-scoped transaction
byte[] outWithin(DSLContext ctx, String tenant, String subspace,
                 Map<String,String> keys, Map<String,String> dims,
                 String body, String nonce, Field<OffsetDateTime> createdAt, boolean capExempt)
  throws TooLargeException, SchemaViolationException,
         MaxLiveRowsExceededException, UnknownSubspaceException

// MemoryNotices (new)
record Change(String project, String title, Op op, OffsetDateTime ts)   // Op: UPSERT | DELETE | RECONCILE; title and ts are null for RECONCILE
Set<String> post(DSLContext ctx, String tenant, List<Change> changes)  // subspaces written; catches only `TupleException` and `DataAccessException`, inside its savepoint, and a test forces each declared exception; any other exception (a `NullPointerException`, say) propagates and rolls the write back
void signal(String tenant, Set<String> subspaces)                       // MemoryRepository: right after its own withTenant; identity callers: after their commit
```

#### Client writes to the template are refused

`TupleHandler` refuses `out` (and an `ack` reply) whose subspace resolves to
`notice/memory/<project>`, with 403 and code `reserved_template`, whatever the
token. It refuses a client `/wait` with `announce` (row-level or per-subscriber) on that template the same way, before the repository stamps a row; a `/wait` without `announce` is a read and is unchanged. The engine writes notices through the repository, never through the
route, as the owner stamper does (264-research-5). A forged notice could only
make a reader re-read, but a template whose doc says "the engine alone"
should hold to it.

#### The board-read admission

On develop (kp0xx, `1de72d4a2d`) the `board-read` scope admits GET on three memory routes
(264-research-9). This RDR adds two tuple routes, judged in two places as the
memory routes are. The subspace list below is this RDR's two notice subspaces; RDR-265 Step 3
(nexus-9hs8z.3) later added `session/state` to `BoardReadGuard.ADMITTED_SUBSPACES`, whose
javadoc names the two notice subspaces and, since RDR-265 Step 3, `session/state`:

- `AuthFilter` (through `BoardReadGuard.admits`) admits `POST /v1/tuples/rd`
  and `POST /v1/tuples/wait`, with no query string. Every other tuple route
  stays refused.
- `TupleHandler`, which reads the body, refuses a `board-read` request unless:
  - for `/rd`: `subspace` is exactly `notice/memory/threads` or
    `notice/memory/asks` (string equality, not template resolution);
    `keys_pattern` is absent, null, `{}` (an empty pattern reads as an absent one, `BoardReadGuard.admitsTupleBody`) or `{"project": <that project>}`;
  - for `/wait`: every spec names one of those two subspaces under the same
    rule, and no spec carries `announce` (announce mode writes delivery rows,
    which a read-only token must not do);
  - `timeout_s` is within the engine's existing cap. There is no separate cap
    for this scope: the engine-wide `NX_TUPLE_TIMEOUT_CAP_SECONDS` (default
    25 s, inside the 10 to 60 s the panel accepts) applies, and a larger value
    is the existing 400 `TimeoutTooLong` (264-research-6).
- Refusals are 403 with a body that names `board-read`, as kp0xx's are. `BoardReadGuard.REFUSAL_BODY` also names the two tuple routes; its first clause, which `tests/test_ask_board_read_token.py:157` pins, stays as it is (264-research-41).
- At most two parked calls per `board-read` bearer. A `board-read` bearer may hold at most two parked `/wait` or `/rd` calls at once, and a third gets 429 with error code `BoardReadParkCap`, whose detail names the two-call limit. Tenant tokens are not counted. The count is taken where a park slot is taken, in `TupleWaitRegistry`: `rd` and `wait` take a slot only after the immediate probe finds nothing (`TupleRepository.java:1255`, `:1908`), so an immediate return is not counted and only a call that would park is (264-research-31). Neither `rd` nor `wait` is under the per-claimant cap, so this per-bearer limit is the only per-caller limit they have. The key is the bearer's `credentialHash` from `RequestContext.Principal`, which `TupleHandler` reads for a principal whose scope is `board-read` and asserts non-null (a missing hash refuses the call with 403 instead of skipping the count); it is not an `HttpExchange` attribute, because `RequestContext`'s javadoc says exchange attributes live on the shared `HttpContext`, so concurrent requests on one context race on the same keys, a cross-tenant leak (264-research-32). `rd` and `wait` gain a bearer-key argument, which `TupleHandler` passes (null for every other caller), and the release in the same `finally` as the slot's release drops the count. A refused call returns the empty probe shape (`"tuples": []` for `rd`, `"results": []` for `wait`, beside `error` and `detail`); only `BoardReadParkCapException` renders it, through its own catch in `TupleHandler`, and `ParkCapExceeded` has no such catch and is unchanged. `BoardReadParkCap` is a new `TupleException` subclass, a new code and not a reuse of `ParkCapExceeded`: that code's scope field names only the engine-wide and per-claimant caps, and an operator counts the bearer limit apart from them under its own code. The consumer's back-off rule is the same for both codes. The two calls already parked are unaffected. `GET /v1/tuples/park_stats` reports these refusals as a `board_read_park_cap` counter beside `refused_global` (264-research-46).

Why `/wait` as well as `/rd`: a reader of both projects with `/rd` alone parks
two calls and holds two of the engine's 16 global park slots; one `/wait`
over both subspaces holds one (264-research-6). `/rd` stays for the tail read
(`order: desc`, which `/wait` does not take).

Tenancy: the token's tenant scopes every read through row-level security and
an explicit tenant equality (264-research-9), and notices are written in the
writer's tenant, so a `board-read` token sees only its own tenant's notices.

#### The reader's loop (consumer side, for the panel; not built here)

1. On start: for each subspace take the tail cursor with
   `rd {order: "desc", n: 1, timeout_s: 0}` (no row means "from the start",
   which is at most 10 minutes of notices); then reconcile both projects. The
   cursor comes first so that a write landing between the two is read by the
   first wait, not left to the look-back (gate round 3, observation 6).
2. Wait: `wait {subspaces: [{subspace, since: <cursor>, n: 300}, ...],
   timeout_s: 25}`.
3. Collect the batch: drop any notice whose tuple `id` was already seen,
   then take the distinct titles per project. A `title_omitted` notice means
   reconcile that project instead, and so does an `op: "reconcile"` notice (accepted by the consumer, 264-research-29; several such notices for one project in one wake mean one re-list). Advance each cursor to its last row's
   `(created_at, id)`.
4. Read back a short window after every return, timeouts included (at most 25 s apart, a consumer obligation and not an engine fact), with
   `rd {order: "asc", since: {created_at: <cursor - W>, id: "00..00"}, n: 300, timeout_s: 0}`
   per subspace, and add its unseen notices to the batch. The `since` cursor is exclusive on `(created_at, id)` (264-research-37), so this page starts after the row `(cursor - W, 00..00)`. Page it: when a page holds 300 rows, repeat the read with `since` set to that page's last row, until a page is shorter than 300. An ascending response carries no `limit` key (264-research-38), so a reader cannot see the engine's read cap; if an operator lowers `NX_TUPLE_READ_MAX` below 300, every page looks short and paging stops early, and the hourly reconcile covers that. Dedupe every page's notices on tuple id. The page budget is three pages per look-back per subspace (the reader's number; the consumer accepted paging with id dedupe and asked for a budget, 264-research-50). A look-back that fills the budget stops paging, re-lists the project with `GET /v1/memory/list` (a full reconcile of that project), and moves its cursor to the window's end: the newest `(created_at, id)` it has read. A re-list covers every notice whose transaction committed before the list; a notice inserted before the list and committed after it is left to the hourly reconcile, the same bound the late-commit premise has (inferred, not read: the re-list is a snapshot, so a later commit is not in it). This catches a
   notice whose transaction started before, and committed after, one the
   reader already read: the cursor skips such a row for good (What a reader
   can rely on). The consumer uses W = 60 s (264-research-13); Phase 1 Step 4's
   commit-latency premise (What a reader can rely on) is bounded by the per-write limit and by the per-notice cost that Step 4 records; the first-week reconcile (Validation, item 3) checks it in production.
5. After the batch, `GET /v1/memory/get` each distinct title once: a 404 means
   the row is gone, a 200 is its current state (264-research-15). The reader
   uses neither `ts` nor the order of notices, and reads `op` only to see `reconcile`.
6. Reconcile every hour, and at once after an error, a 429 (`ParkCapExceeded` or
   `BoardReadParkCap`: back off and retry, not fail), or a gap longer than 10 minutes since the last
   successful read.
7. Fall back to the one-minute poll on a 403 or 404 from the tuple routes: an
   engine without this RDR answers 404 `UnknownSubspace` or, with kp0xx only,
   403.

### Existing Infrastructure Audit

| Proposed Component | Existing Module | Decision |
| --- | --- | --- |
| Notice template | `tuples/templates/board.yaml`, `board-ci.yaml` | Extend the registry with a new template: `board/<topic>` is client-writable with a 7-day retention, and the notices need engine-only writes and a 10-minute life |
| In-transaction tuple write | `TupleRepository.drainReplaceWithin`, private `writeOut` | Reuse `writeOut`; move `drainReplaceWithin` and the new `outWithin` into a small class, since `TupleRepository.java` is over its cap |
| Post-commit wake | `TupleRepository.signalAvailable`, `TupleWaitRegistry` | Reuse unchanged |
| Notice building and savepoint | `IdentityBoard.retitleKeepingTaken`'s savepoint pattern | New `MemoryNotices` class following that pattern |
| Client-write refusal | `BoardCiGuard.reservedDimRefusal` in `TupleHandler.handleOut` | Extend `TupleHandler` with a template refusal of the same shape |
| Scope admission | kp0xx `BoardReadGuard`, `AuthFilter`, the board-ci op guard in `TupleHandler` | Extend `BoardReadGuard` for the two tuple paths; add a body check in `TupleHandler` alongside the board-ci guard |
| Blocking read, cursor, cap | `TupleRepository.rd`, `waitAny`, `NX_TUPLE_TIMEOUT_CAP_SECONDS` | Reuse unchanged; no new setting |
| Reflection-derived path test | `MemoryRepositoryQuarantineReadPathTest` | Follow its shape for the write-path test |

### Decision Rationale

The engine is the only place that sees every board write (Gap 2), and inside
the engine the memory write's own transaction is the only place where "no
notice for a rolled-back write" holds by construction. The savepoint keeps the
opposite failure, a board write refused because a notice could not be posted,
from ever happening, at the price of a rare logged write with no notice, which
the reader's reconcile covers. Writing through the tuple repository keeps one
writer of `nexus.tuples` with one id derivation and one set of template checks.
Two subspaces and one engine-only template give `board-read` an exact, small
surface to admit (Gap 3; RDR-265 Step 3 later added `session/state` to it). The 10-minute life matches what a running reader
needs and keeps the table small.

Settled with the consumer on 2026-12-06 (264-research-13), and no longer open:

- The late-commit skip stays a reader concern, covered by the 60 s look-back
  and the hourly reconcile. The engine does not close it, and `board-read`
  gets no route that writes (Briefly Rejected: per-subscriber announce mode).
- Retention is 600 s.
- `board-read` is admitted to `wait` as well as `rd`, so one parked call covers
  both subspaces; the cap is the engine's existing 25 s and a larger
  `timeout_s` is the existing 400.
- No sequence number.
- Tenant import posts nothing: the load fills an empty tenant, and a reader
  reconciles when it starts. This is the decision, not an open point.
- A rename is a delete of the old title and an upsert of the new one.
- `ts` is the stored row timestamp read back from the write (What `ts` means).
- The reader dedupes on tuple id and re-reads each distinct title once per
  batch; the engine promises at least one notice per committed write naming
  its title, and no order, with the exceptions listed under What a reader can rely on (264-research-15).

Settled in the design revisions after the consumer's answers of 2026-12-06 (264-research-29). A notice's `created_at` is `clock_timestamp()` at its insert, and a transaction's notice inserts are its last statements, with the identity deletes posted after their audit insert (What a reader can rely on; Transaction semantics). A `board-read` bearer holds at most two parked calls, counted at the park slot (Admission). A cap refusal posts one `op: reconcile` notice per transaction per subspace, exempt from the cap, which replaces the live reconcile row of its project under an advisory lock (The cap path). That replace bounds the reconcile rows, so no open point remains (Risks).

## Alternatives Considered

### Alternative 1: The client posts the notice after its own write

**Description**: `nx`, the MCP tools and the ask path call `tuple_out` after
each write to `threads` or `asks`.

**Pros**:

- No engine change for the write side.

**Cons**:

- Misses every writer that is not that client: the identity retitles and
  deletes the engine makes inside its own transactions, the expire sweep,
  merges from consolidation, older clients, and raw HTTP callers (264-research-2).
- The notice and the write are two calls, so a client crash between them loses
  the notice and a failed write can still post one.

**Reason for rejection**: it does not close Gap 2.

### Alternative 2: The engine posts after commit, in its own transaction

**Description**: as proposed, but the notice is written by a plain `out` after
the memory transaction returns.

**Pros**:

- The memory transaction is untouched; a notice failure cannot affect it.

**Cons**:

- A crash, a restart or a failed connection between the commit and the `out`
  loses the notice with no record.
- A second transaction per board write.
- `IdentityBoard`'s writes run inside `IdentityRepository`'s transaction, so
  each caller would need its own after-commit hook.

**Reason for rejection**: the savepoint gives the same protection to the write
without the silent loss. The later `created_at` that Alternative 2 would give is also had in the
proposed design: a notice stamped with `clock_timestamp()` at its insert trails the commit by the remaining notice inserts of its write and the commit. The rejection does not
depend on the look-back window.

### Alternative 3: A Postgres trigger on `nexus.memory`

**Description**: an `AFTER INSERT OR UPDATE OR DELETE` row trigger on
`nexus.memory`, filtered to the two projects, writes the notice, either as a
row in `nexus.tuples` or through `pg_notify` (`LISTEN/NOTIFY`).

**Pros**:

- Covers every writer by construction, the tenant import and changesets
  included.

**Cons**:

- A tuple row written in SQL is a second writer of `nexus.tuples`, outside the
  registry: the SHA-256 id, the template checks, `max_live_rows` and the
  tuple-tenant row would all be re-implemented in PL/pgSQL and could drift from
  `TupleRepository`.
- It fires on access tracking unless its condition excludes those columns,
  and on the identity stamp and the rollup mark; the filter becomes a second
  copy of the census.
- No wake: readers find rows on the one-second timer only.
- `LISTEN/NOTIFY` is the option RDR-205 declined until a second engine JVM
  exists, because `LISTEN` does not work through a transaction-mode pooler and
  one JVM commits every write (264-research-12). That trigger has not happened.

**Reason for rejection**: it trades a census in Java, pinned by a test, for a
second implementation of the tuple write in SQL.

### Alternative 4: Polling only

**Description**: keep the one-minute `/list` poll.

**Pros**:

- Nothing to build; it works today.

**Cons**:

- A change shows up only at the next poll, and a quiet board still costs a
  list call a minute (Gap 1).

**Reason for rejection**: Sam chose notices on 2026-12-06; polling stays as the
fallback and until this ships.

### Briefly Rejected

- **A monotonic sequence on each notice**: none exists, a new Postgres sequence
  orders allocation rather than commit, and a rolled-back write burns a value,
  so a gap would not mean a lost notice (264-research-7).
- **Subspaces under `board/<topic>`** (`board/threads`): client-writable,
  7-day retention, 500-row cap (264-research-5).
- **One subspace for both projects**: the consumer asked for one per project,
  so `board-read` admits each by name (264-research-1).
- **Per-subscriber announce mode for `board-read`**: it avoids the late-commit
  skip in the engine, but it writes delivery rows, and `board-read` writes
  nothing (kp0xx wire entry). The consumer rejected it and accepted the skip
  with its look-back read (264-research-13).
- **Coalescing notices per title**: optional for the consumer, who dedupes per
  wake; one notice per write is simpler to test.
- **A notice for the tenant import load**: it fills an empty tenant, and a
  reader reconciles on start; the consumer agreed (264-research-13).

## Trade-offs

### Consequences

- A board reader learns of a change within about a second of its commit
  (positive). The delivered benefit is latency, and the evidence is one
  observation: labrun_79e's board write at 16:34:13Z on 2026-12-09 reached the
  panel on chas at 16:34:14Z (nexus-mm7xj.9 comment, 2026-12-09 16:34). Call
  volume against the one-minute poll was not measured. The reader's look-back
  `rd` after every return (reader step 4) means its call count can rise even
  though each call is cheaper than a list, so Gap 1's cost half is not shown.
- Every write the census lists is covered, old clients and engine-internal paths included,
  because the engine posts (positive; the source scan in Phase 1 Step 4 keeps the census complete).
- Each `threads` or `asks` write does a few more statements in its
  transaction; other projects are unaffected (negative, small, measured in
  Phase 1 Step 4).
- `MemoryRepository` and `TupleRepository` lose some code to new modules
  before they gain any (neutral; required by the file-size rule).
- A reader that parks holds one of the engine's 16 global park slots, and a `board-read` bearer holds at most two of them
  (negative; see Risks).
- `board-read` gains two routes, each held to two named subspaces (neutral;
  the surface is still read-only; RDR-265 Step 3 later added `session/state`
  to the admitted subspaces).

### Risks and Mitigations

- **Risk**: a since cursor skips a notice whose transaction committed late
  (264-research-6).
  **Mitigation**: the reader's look-back read after every return, and the
  hourly reconcile. The skip window is the notice's commit latency, from its insert to the
  commit, which includes the remaining notice inserts of its write. The per-write limit bounds that latency at 1,002 inserts (501 to each subspace) times the measured per-notice cost. The look-back catches it while that latency plus
  the 25 s interval is under 60 s.
- **Risk**: write-path cost on busy board writes.
  **Mitigation**: the cost is limited to two projects; Phase 1 Step 4 measures
  it before the change is reviewed.
- **Risk**: tuple-table growth. Notices live 10 minutes but stay in the table
  until the 6-hourly sweep (264-research-8).
  **Mitigation**: the table holds at most about six hours and ten minutes of
  board writes per tenant; `max_live_rows` bounds a runaway writer's live rows.
  The daily write rate was not measured (264-research-10).
- **Risk**: park-slot pressure. The engine allows 16 parked reads in all by
  default, shared with session channel waits.
  **Mitigation**: one `/wait` per reader for both subspaces; a full engine
  answers 429 and the reader backs off; `NX_TUPLE_PARK_CAP_GLOBAL` can be raised. A `board-read` bearer may hold at most two parked calls and a third gets 429 (Admission), so one read-only token cannot hold the pool. A tenant token can still park the pool; that is unchanged.
- **Risk**: the cloud edge's own long-poll admission, which sits in front of the engine and is separate from its park slots. With 24 edge permits, a parked `/wait` past the 24th was refused 503 with `Retry-After: 2` at the edge on 2026-12-12 (Validation, item 3).
  **Mitigation**: the reader reconciles at once after an error (reader step 6); in the 12-12 stretch notices resumed without a restart (nexus-mm7xj.9). conexus-oqed raised the edge pool to 48 and the engine park cap to 64 on 2026-12-13; the rollout record shows no `edge_admission_refused` from 14:18:06Z to 14:40Z after it. The limit is an edge setting, outside this RDR's code.
- **Risk**: a new write path added to `MemoryRepository`, `IdentityBoard` or another class that writes `nexus.memory` later posts nothing.
  **Mitigation**: the source scan and the reflection test fail on any `nexus.memory` writer they cannot classify (Phase 1 Step 4).
- **Risk**: access tracking posting notices would make every reader's read wake
  it again.
  **Mitigation**: access tracking is on the no-notice list and a test asserts a
  `/get` posts nothing.
- **Risk**: a reconcile notice is exempt from `max_live_rows` and is posted for each write past the cap, so without a bound a writer past the cap would add live rows at its write rate (264-research-26; inferred, not read).
  **Mitigation**: a new reconcile notice replaces the live one for the same project and subspace (The cap path), under the advisory lock, so at most one reconcile row per project and subspace is live, and the cap does not count it. Skipping the post while one is live was rejected: a reader that had already re-listed would miss the later write.
- **Risk**: a `board-read` bearer that needs more than two parked calls gets 429 on the third (Admission).
  **Mitigation**: one `/wait` covers both subspaces. A reader that needs more calls waits for one to end.

### Failure Modes

- **A notice insert fails**: the write commits, the engine logs
  `event=memory_notice_failed` with tenant, project, op and reason. A reader
  sees the change at its next reconcile. Diagnose with the log line and
  `nx tuple` stats on the subspace.
- **The reader is away longer than 10 minutes**: the notices it missed have
  expired; it knows from its own clock and reconciles.
- **Old engine**: no template, so `/v1/tuples/rd` answers 404
  `UnknownSubspace`; an engine with kp0xx but not this RDR answers 403 to a
  `board-read` tuple read. The reader falls back to polling. Writes are
  unaffected.
- **Old client with a new engine**: notices are still posted, because the
  engine posts them.
- **Engine rollback below the release that carries this**: the subspaces stop
  receiving notices and the template is gone; readers fall back to polling.
  Nothing to undo in the database.
- **A forged notice**: refused (403 `reserved_template`).
- **A board-read bearer's third parked call**: 429 with error code `BoardReadParkCap`, whose body names the two-call limit; the first two calls are unaffected.
- **A write crosses the cap or the per-write limit**: the write commits; the notices after the first refusal in that transaction are not posted; one `op: "reconcile"` notice is posted; `event=memory_notice_cap` is logged once.

## Implementation Plan

### Prerequisites

- [x] All Critical Assumptions verified, or assigned a measurement in Phase 1 Step 4 (the look-back window, whose bound is 1,002 (501 to each subspace) times the per-notice cost that Step 4 records, and the write-path cost). Step 4 recorded both measurements on nexus-mm7xj.4 (2026-12-06): 1.09 ms per notice and a tail bound of 3.09 s against the 35 s the premise allows, and 1.285 ms added per put. Assumption 4 is not verified in production; see its status.
- [x] nexus-kp0xx merged to develop: `1de72d4a2d` is an ancestor of `origin/develop` (264-research-21). This RDR extends its `BoardReadGuard` and its board-read check in `AuthFilter` (`AuthFilter.java:348-356`). This RDR adds no changeset, but it ships no earlier than the first engine tag that carries `service-tokens-008`, which is after the `catalog-054-1` hold lifts (Activation Step 1).

### Minimum Viable Validation

One engine test against Postgres: a `board-read` token parks
`POST /v1/tuples/wait` on `notice/memory/threads` and `notice/memory/asks`; a
tenant token then does `POST /v1/memory/put` to `threads` (an upsert), then a put with
`replaces` (a rename) in `threads`, and a delete in `asks`; the parked call
returns within one second of the first commit, and the reader, following its
cursor, sees, per commit, the set {upsert of the put's title}, then {delete of the old title, upsert of the new title} from the rename, then {delete of the `asks` row's title}, with the right titles and full-precision `ts`. Order is asserted only across the three commits. The same token's
`/v1/tuples/out`, its `/rd` on any other subspace, and a `/wait` with
`announce` are refused with 403.

### Phase 1: Code Implementation

#### Step 1: Make room

Move the import methods and `ImportRow` out of `MemoryRepository` into
`MemoryImports`, and `drainReplaceWithin` with its helpers' visibility into a
new class beside `TupleRepository`. The gate is that the existing tests pass after call-site edits, plus two named changes: the source path and the
three-branch floor of `MemoryRepositoryConflictBranchTest` (both move with the import
methods, `:36-38` and `:74-76`), and the `importBatch` and `ImportRow` lines of
`MemoryRepositoryWritePathQuarantineTest` (`:155-157`). A third named change is the line-keyed census: `python3 scripts/rdr229_p35c_java_reader_census.py . --write` regenerates `service/src/test/resources/rdr229/p35c-java-reader-census.tsv` and its excluded sidecar, and the reason strings at `scripts/rdr229_p35c_java_reader_census.py:337` and `:339` (which name `TupleRepository.java:1327` and `:2282`) change with the moved lines (264-research-43). No other assertion changes. The tests of import,
the aspect drain and the tuple repository pass after their call sites move, before anything else
lands.

#### Step 2: Template, tests first

Add to `TemplateRegistryTest` a case that loads `notice/memory/<project>`,
resolves both subspaces to it, refuses a third project value, and reports a
600 s retention. Then add the YAML and its name in the registry list. The two
shipped-count pins, `TemplateRegistryTest.java:100` and `:326` (six today), move
to seven in this step, as a named change (264-research-55).

#### Step 3: Client writes refused, tests first

A `TupleHandler` test: `out` and an `ack` reply to `notice/memory/threads` with
a tenant token answer 403 `reserved_template`, and so does a `/wait` with `announce` on it, which stamps no row; `out` to `board/threads` is
unchanged. Then the guard.

#### Step 4: Notices from every write path, tests first

Tests against Postgres, one per row of the "Which writes post which notices"
table, each driving the path (through the HTTP route where one exists) and
reading the subspace: the expected notices as a set per write, their order only across writes, and their fields.
Then the negative cases: a write to another project posts nothing; a `/get`
(access tracking), the identity stamp, `insertSummary`, `reap` and a tenant
import post nothing; a write rolled back after its notice leaves no notice; a
notice failure (forced by a test hook only, one case per declared `TupleException` type and one for a lock timeout) commits
the write, posts nothing and logs `memory_notice_failed`; a full `max_live_rows` takes the
cap path instead (one reconcile notice and `memory_notice_cap`); a long title posts
`title_omitted`. A source test, after `MemoryRepositoryQuarantineReadPathTest`, scans `service/src/main`
for every class that references the `MEMORY` table, for the named raw-SQL writer
`TenantImportLoad`, and for string literals that carry DML on `nexus.memory`, so a raw-SQL writer the table scan would miss is named too. It classifies each `update`, `insertInto` or `deleteFrom` on `MEMORY`
(and the generic insert of `TenantImportLoad`) against the census of Critical Assumption 3
and 264-research-34. A writer that is neither a notice-posting write with a case above nor
a named exempt write fails the test, and so does a scan that finds fewer writers than the
census lists (non-vacuity). It also reflects on the public methods of `MemoryRepository`
and `MemoryImports`, so a new public write method is named by the test. The same step measures the added time of a `threads` put with notices against one
without, and records it in the bead. It also tests the stamp in statement order, not by a clock read after the HTTP
call: a jOOQ `ExecuteListener` in the test (`NoticeStampOrderListener`) numbers each statement of the write, and at the end of the write's last non-notice statement runs `select clock_timestamp()` on the same connection and keeps the value. The test asserts that each notice row's `created_at` is not earlier than that value (What a reader can rely on). Step 4 also times one single `put` and one 500-notice import, and records the per-notice cost that the 501-times bound uses. Then `MemoryNotices`, `outWithin`, and the calls from
`MemoryRepository` and `IdentityBoard`, with the after-commit signal. This step
edits `TupleRepository` (the `createdAt` stamp in `writeOut`), so the census
regeneration named in Step 1 runs again here.

#### Step 5: The board-read admission, tests first

`BoardReadGuardTest` cases for the two new paths (POST only, no query string)
and `BoardReadTokenScopeTest` cases end to end (written before RDR-265 Step 3 added `session/state` to the admitted subspaces): `/rd` and `/wait` on the two
subspaces admitted; another subspace, a mismatched `keys_pattern`, an
`announce` spec, `/rdp`, `/out`, `/in` and `/subspace_list` refused with 403
naming `board-read`; `timeout_s` above the cap gets the existing 400. A third parked call by one board-read bearer gets 429 `BoardReadParkCap` naming the limit, and a test parks the two-call limit against the per-bearer key from `RequestContext.Principal`. The
exception is a `TupleException` subclass with its own code, asserted by class and code. Then the
guard and the `TupleHandler` body check. This step edits `TupleRepository` (the bearer-key argument
to `rd` and `wait`), so the census regeneration named in Step 1 runs again here.

#### Step 6: Records

The wire ledger entry in `docs/wire-contract-pending.md` (additive: a new
template, a new admitted scope on two tuple routes, a new 403 code, a new notice `op` value
`reconcile`, and a new 429 for the per-bearer park limit), the widened refusal text (`BoardReadGuard.REFUSAL_BODY`, the `nx service` help at `src/nexus/commands/service_cmd.py:97`, and the kp0xx line at `docs/wire-contract-pending.md:76`), and
`changelog/unreleased/nexus-mm7xj.md`.

### Phase 2: Operational Activation

#### Activation Step 1: Engine release

Cut and deploy through the `engine-release` skill, in the first engine tag after `engine-service-v0.1.208` that carries this work. `service-tokens-008` and `catalog-054-1` both shipped in 0.1.208, so no release hold applies to this RDR. The engine needs no
client release to serve; the next client release carries the `nx service` help for `--scope board-read` and the typed `BoardReadParkCapError` (see the client changes above). The session that owns this RDR tells labrun_79e the day that engine tag deploys.

#### Activation Step 2: The panel switches

Tell labrun_79e the engine tag and the day it deploys; the session that owns this RDR sends both messages (Activation Step 1). The panel adopts the reader's loop, keeps the
poll as its fallback, and reports whether notices arrive and whether the
hourly reconcile ever finds a change the notices missed.

### Day 2 Operations

| Resource | List | Info | Delete | Verify | Backup |
| --- | --- | --- | --- | --- | --- |
| Template `notice/memory/<project>` | In scope: `GET /v1/tuples/registry` | In scope: `registry?doc=1` | N/A: removed by a later engine release | In scope: engine boot loads it | N/A: shipped in the engine |
| Subspaces `notice/memory/threads`, `notice/memory/asks` | In scope: `nx tuple` subspace list | In scope: subspace stats | N/A: rows expire in 10 minutes and the sweep deletes them | In scope: `nx tuple rd` | N/A: coordination state, excluded from tenant export (264-research-8) |

### New Dependencies

None.

## Test Plan

- **Scenario**: put to `threads` with a tenant token — **Verify**: one upsert
  notice in `notice/memory/threads` with the title and the row's `timestamp`
  at microsecond precision; a parked `rd` returns within one second.
- **Scenario**: put with `replaces` in `threads` — **Verify**: a delete of the
  old title and an upsert of the new one, as a set from one write.
- **Scenario**: identity rename and promote that retitle a board entry, and a
  promote refused as `title_taken` — **Verify**: delete plus upsert for the
  first two; nothing for the refusal.
- **Scenario**: identity tombstone sweep deletes a board entry — **Verify**: a
  delete notice for its title, inserted after the tombstone's `gc_audit` row in the same transaction (the last statements of the write).
- **Scenario**: put-or-merge that merges into another row — **Verify**: an
  upsert of the other row's title, not the requested title.
- **Scenario**: delete by id of an `asks` row; delete of a missing title —
  **Verify**: a delete notice with the row's title; nothing for the miss.
- **Scenario**: expire quarantines a `threads` row with a TTL; restore brings
  it back — **Verify**: delete, then upsert.
- **Scenario**: merge, import and import batch touching both projects and one
  other project — **Verify**: notices for the two projects only.
- **Scenario**: a write to project `knowledge-notes` — **Verify**: no notice,
  no tuple statement.
- **Scenario**: `GET /v1/memory/get` with a tenant token (access tracking),
  `insertSummary`, `reap`, tenant import — **Verify**: no notice.
- **Scenario**: the memory transaction throws after the notice was written —
  **Verify**: neither the row change nor the notice is visible.
- **Scenario**: the notice insert fails (test hook):
  **Verify**: the write commits, no notice, one `memory_notice_failed` line.
- **Scenario**: a title longer than the body allows — **Verify**: a notice
  with `title_omitted: true`.
- **Scenario**: two tenants write to `threads` — **Verify**: each tenant's
  `board-read` token reads only its own notices.
- **Scenario**: a tenant token posts `out` to `notice/memory/threads` —
  **Verify**: 403 `reserved_template`.
- **Scenario**: a `board-read` token on every tuple route, with admitted and
  refused bodies — **Verify**: as Phase 1 Step 5.
- **Scenario**: a notice older than 600 s — **Verify**: no longer returned by
  `rd`.
- **Scenario**: the late-commit case for a notice (the memory transaction of
  one write is held after its notice insert and before its commit, while a later write commits and is read) — **Verify**: the cursor read
  skips it, the look-back read with W returns it, and `rd` returns the two in
  `(created_at, id)` order, the late-committing one first.
- **Scenario**: every path in the census, run once each against Postgres —
  **Verify**: each committed write that changes a `threads` or `asks` row
  leaves at least one notice naming each title it changed; the exceptions
  (failed notice insert, tenant import, the by-design list) leave none and
  the failure leaves its log line.
- **Scenario**: a new `nexus.memory` writer, a public write method on `MemoryRepository` or a new class that writes the table, added without a
  classification: **Verify**: the source scan or the reflection test fails naming it.
- **Scenario**: put, merge and put-or-merge to `threads` — **Verify**: each
  upsert notice's `ts` equals the row's `timestamp` read from the table in
  SQL, to the microsecond, and cut to seconds equals the `timestamp` of
  `/v1/memory/get` and `/v1/memory/list` for that row.
- **Scenario**: import of a row with a client timestamp; restore; identity
  retitle — **Verify**: `ts` is the stored timestamp: the client's value, and
  the row's unchanged earlier value for restore and both retitle notices.
- **Scenario**: put then delete of one title with no write between; expire of
  a row — **Verify**: the delete notice's `ts` equals the last upsert's `ts`
  and the row's timestamp before removal; the two notices have different
  tuple ids.
- **Scenario**: a batch that crosses the cap, with `max_live_rows` lowered in the test: **Verify**: the notices before the first refusal are posted, none after it in that transaction, one `memory_notice_cap` line, and exactly one `op: reconcile` notice for the project with a null title and a null `ts`, posted although the subspace is at the cap.
- **Scenario**: a later write, in its own transaction, still at the cap: **Verify**: it posts one reconcile notice of its own (at most one per transaction per subspace), the earlier reconcile row is gone, exactly one reconcile row is live for the project and subspace, and a reader whose cursor passed the earlier one reads the new one.
- **Scenario**: the cap is lowered for the test: a `TemplateRegistry` built through the package-private core in package `dev.nexus.service.tuples` (264-research-33), with `notice/memory/<project>` at `max_live_rows: 3`, is passed to the `TupleRepository` constructor; the shipped template is unchanged (proposed, inferred, not read) — **Verify**: the fourth live notice in a subspace takes the cap path, and the shipped template still reports 5000.
- **Scenario**: two transactions for one project reach the cap at the same moment (a test barrier after each cap check, before its insert) — **Verify**: after both commit exactly one live reconcile row exists for that project and subspace, and a reader whose cursor passed the first one reads the second.
- **Scenario**: a reconcile notice is posted at the cap — **Verify**: the body is `{"project": "threads", "title": null, "op": "reconcile", "ts": null}`, and the live reconcile row is not counted, so the subspace accepts up to the cap of upsert and delete notices alongside it.
- **Scenario**: an identity delete that carries a board entry (a tombstone or purge) — **Verify**: its delete notice is inserted after the audit row, and `deleteEntries` posts nothing.
- **Scenario**: a `board-read` bearer parks three calls, and a tenant token parks three: **Verify**: the third `board-read` call gets 429 `BoardReadParkCap` naming the limit, and a `board-read` call that returns at once (no park) is not counted; the tenant's third call parks normally: `rd` and `wait` park with no claimant, so the per-claimant cap of four (which applies to `in`) does not apply to them, and only the global cap of 16 does.
- **Scenario**: each notice of a write, against the write's last statement: **Verify**: each notice's `created_at` is not earlier than the `clock_timestamp()` that `NoticeStampOrderListener` reads on the same connection at the end of the write's last non-notice statement (statement order, not a clock read after the HTTP call).
- **Scenario**: an import of 501 notices in one transaction, to `threads`; **Verify**: 500 upsert notices, then one `op: reconcile` notice with a null title and `ts`, and one `memory_notice_cap` line with `reason=write_limit`.
- **Scenario** (consumer-owned; not run in the engine suite): a look-back window of 601 notices (two full pages and a short third); **Verify**: the reader reads all 601 through three pages, dedupes on tuple id, and does not re-list.
- **Scenario** (consumer-owned; not run in the engine suite): a look-back window of 1,000 notices (more than the budget of three full pages); **Verify**: the reader stops after the third page, re-lists the project with `GET /v1/memory/list`, and moves its cursor to the newest row it has read.

The two reader scenarios above belong to the consumer, the labrun board panel, whose reader this RDR does not build. They are `host.test_lab_sessions` `NoticeWindowTest` in labrun (labrun-916r.24, PR #262): `test_601_notices_are_read_through_three_pages_deduped_and_not_re_listed` and `test_1000_notices_stop_after_page_three_re_list_and_the_cursor_goes_to_the_newest_row_read`, as nexus-mm7xj.9 assigned them. Every other scenario in this plan is an engine test.
- **Scenario**: two notices from one write: **Verify**: they are compared as a set; their order is asserted only against notices of a second write.

## Validation

### Testing Strategy

1. **Scenario**: the Minimum Viable Validation.
   **Expected**: passes against Postgres in the engine suite.
2. **Scenario**: every engine-owned Test Plan case (all but the 601- and
   1,000-notice reader scenarios, which are the consumer's, labrun PR #262).
   **Expected**: passes; the source scan and the reflection test classify
   every `nexus.memory` writer.
3. **Scenario**: the deployed engine with the panel reading.
   **Expected**: over the first week the panel's hourly reconcile finds no
   change the notices missed, or each one it finds is explained by a
   `memory_notice_failed` line, a `memory_notice_cap` line, or the late-commit window.
   **Status at close (2026-12-16)**: met. The week-one report is recorded on
   nexus-mm7xj.9. Over 124 hourly reconciles one found changes (2026-12-16
   03:21:38Z, six writes), and the next ordinary notice pass named all six 1 to
   3 s later: the reconcile ran ahead of delivery, and no notice was missed. The
   cloud engine log (CloudWatch `/conexus/dev/engine`, 2026-12-09 14:37Z to
   2026-12-16 16:00Z, read in a window Sam opened) has 0 `memory_notice_failed`
   and 0 `memory_notice_cap` lines; the positive control, the engine's boot line
   `tuple_template_registry_loaded`, appears 8 times in the same window. The
   panel's 505 503s of 2026-12-12 10:06Z-23:04Z did not come from the engine:
   its access log for that span shows 45,585 `POST /v1/tuples/wait` answered
   200, 3 answered 401 and none answered 503. They were the edge's own
   long-poll admission refusals (conexus-oqed): with 24 edge permits, a
   parked `/wait` past the 24th was refused 503 with `Retry-After: 2` without
   reaching the engine. The fix (edge pool 48, engine park cap 64) went live
   2026-12-13 14:18Z (T2 conexus/oqed-longpoll-rollout-2026-12-13). Nothing
   in this RDR's code caused them.

### Performance Expectations

No target is set. Phase 1 Step 4 measures the added time of a `threads` write
with notices and records it with the review. The comparison that motivates the
change is latency, not throughput: a change reaches the reader about a second
after its commit instead of at the next one-minute poll (one observation,
2026-12-09, nexus-mm7xj.9). Call volume was not measured. The reader's look-back
`rd` after each return (reader step 4) means the call count can rise even though
each call is cheaper than a list call.

## Finalization Gate

> Complete each item with a written response before
> marking this RDR as **Accepted**. Written responses
> prevent rubber-stamping and produce a review record.

### Contradiction Check

No conflict was found between a research record and a design statement, but
four points need the reader's attention, and one is a tension inside the RDR.
(Gate-time record; measured at close, see Critical Assumption 5.)

1. Prerequisites says "All Critical Assumptions verified", while two Critical
   Assumptions (the look-back window and the write-path cost) are marked
   Unverified and will be measured in Phase 1 Step 4, which is implementation. The
   Prerequisites line now reads "verified, or assigned a measurement in Phase 1
   Step 4" and names the two, so the two statements agree.
2. The look-back arithmetic (What a reader can rely on) says a 60 s look-back with
   a look-back after every return, at most 25 s apart, catches a skipped notice
   whose commit latency is under 35 s (264-research-24). 264-research-6 and -16
   establish that the skip exists and its cause. Nothing in the research
   establishes that commit latency is under 35 s on these projects. The notices
   are the last statements of a write, so the latency is the time from each notice's
   insert to the commit, which includes the write's remaining notice inserts; the
   statement-order stamp test checks the stamp, and Step 4's timing gives the per-notice cost that bounds the latency at 1,002 inserts (501 to each subspace). The
   safety margin follows from that timing; the consumer's first-week reconcile is the
   check.
3. Two research records cite different lines for the same clock call:
   264-research-10 puts the upsert's `OffsetDateTime.now()` at
   `MemoryRepository.java:1451`, 264-research-14 and the `ts` table in this RDR
   put it at `:1460`. Resolved: the clock call is at `:1460`, inside
   private `doUpsert`, whose signature is at `:1451` (264-research-36). The design does not
   change, and the `:1451` citation was the method's start.
4. The reader loop asks for `n: 300`, which equals the engine's default read
   cap (`DEFAULT_READ_MAX`, `TupleRepository.java:96`, 264-research-16). A
   look-back read returns the oldest 300 rows after its start, in ascending
   order (264-research-37, -38), so a window of more than 300 notices is read
   only through its first page. The guarantee that a skipped notice is caught
   therefore holds only when the reader pages the look-back (reader step 4): a
   window of up to three full pages (900 notices) is paged in full, and a longer
   one is re-listed, not paged (264-research-50, -51). An operator who lowers
   `NX_TUPLE_READ_MAX` makes every page look short, so the reader stops early;
   the hourly reconcile covers that case.

Two statements in the research are inferred, not read, and the design leans on
them lightly: that `currentOffsetDateTime()` renders as the transaction start
time (264-research-16; the in-repo test and javadoc agree), and Postgres
sequence behaviour (264-research-7, used only to reject an option).

### Assumption Verification

(Gate-time record; measured at close, see Critical Assumption 5.) Of the five Critical Assumptions, three are verified by source search
(in-transaction tuple write, savepoint recovery, completeness of the write
census; 264-research-2, -3, -4) and two are not:

- **Look-back read catches skipped notices.** Unverified. The mechanism of the
  skip is verified (264-research-6, -16, and `TupleAnnounceTest.java:425`). The
  premise is a commit latency under 35 s after the notice's insert (including the write's remaining notice inserts), with
  the 25 s interval a consumer obligation (264-research-24). Plan: the Test Plan's
  late-commit scenario checks the cursor skip and the look-back return; the stamp
  statement-order test checks `created_at`; the consumer's first-week reconcile is the production
  check (Validation, item 3). The 60 s window is the consumer's choice
  (264-research-13) and can change without an engine change.
- **Added cost on a write is small.** Unverified, by design: no target is set
  (Performance Expectations). Plan: Phase 1 Step 4 measures a `threads` put with
  and without notices, and one 500-notice import, and records the numbers in the bead before review.

These two will be measured during implementation, not before it begins; the
Prerequisites checkbox says so and names them. (Gate-time record; measured at
close, see Critical Assumption 5.)

Research records that are documented, not verified (classification
`documented`, method `docs_only`): 264-research-1 (the consumer's constraints),
264-research-13 (its answers to the first draft's questions), 264-research-15
(its reader rule), 264-research-27 (the reader rule as the RDR's own text records it), 264-research-29 (its answers of 2026-12-06), 264-research-50 (its acceptance of paged look-back and the page budget) and 264-research-12 (RDR-205, -211, -220 and -252 read as
text). The first six are another team's stated needs and cannot be checked
in this repository; they are checked by the consumer's adoption in Phase 2
Activation Step 2. The fourth is checked by reading the cited RDR lines, which
the gate reviewer can do directly. No Critical Assumption rests on a documented
record alone. Two records are assumed, not read: 264-research-24 (the look-back arithmetic) and 264-research-51 (the page count at the cap); both are inferred arithmetic, and the Critical Assumption that uses them is the unverified look-back one.

#### API Verification

| API Call | Library | Verification |
| --- | --- | --- |
| `TupleRepository.drainReplaceWithin(DSLContext, ...)` and private `writeOut(ctx, ...)` (write a tuple in the caller's transaction) | nexus engine | Source Search (264-research-4) |
| `TupleRepository.signalAvailable` after commit; `TupleWaitRegistry` one-second re-run timer | nexus engine | Source Search (264-research-4, -6) |
| `IdentityBoard.retitleKeepingTaken` savepoint (set, roll back to, release) | nexus engine, jOOQ over Postgres | Source Search (264-research-4); notice-specific behaviour is tested in Phase 1 Step 4 |
| `POST /v1/tuples/rd` with `since`, `order`, `timeout_s` | nexus engine (`TupleHandler`, `readQuery`) | Source Search (264-research-6, -16) |
| `POST /v1/tuples/wait` over several subspaces, no `announce` | nexus engine | Source Search (264-research-6, -16); `board-read` admission is new and tested in Phase 1 Step 5 |
| `NX_TUPLE_TIMEOUT_CAP_SECONDS` (25 s) and `TimeoutTooLong` 400; park slots (16) and 429 `ParkCapExceeded` | nexus engine | Source Search (264-research-6) |
| `NX_TUPLE_READ_MAX` default 300 (the reader's `n: 300`) | nexus engine | Source Search (264-research-16; default confirmed in `TupleRepository.java:96`) |
| Template load list `TemplateRegistry.java:96-101`; resolve by segment count; key pinned to listed values; `max_live_rows`; claim-log boot check | nexus engine | Source Search (264-research-5, -8) |
| `enforceMaxLiveRows` count inside the insert's transaction | nexus engine | Source Search (264-research-8) |
| Row `timestamp` column and per-path write sites; `RETURNING timestamp` on upsert, import and `reap` statements | jOOQ over Postgres (`nexus.memory`) | Source Search (264-research-14); the added `RETURNING` on the remaining statements is new code, tested in Phase 1 Step 4 |
| `BoardReadGuard.admits(method, URI)` (`BoardReadGuard.java:52`), called at `AuthFilter.java:348-356` on develop | nexus engine, develop (kp0xx landed 2026-12-05) | Source Search (264-research-9; read on origin/develop, `AuthFilter.java:348-356`) |
| `BoardCiGuard.reservedDimRefusal` in `TupleHandler.handleOut` (template refusal shape) | nexus engine | Source Search (264-research-5) |
| `OwnerStamper.post` engine-written tuple with a random nonce | nexus engine | Source Search (264-research-4) |
| `pg_advisory_xact_lock` two-key form (`BoardTopicLock`, `NAMESPACE`, `hashtext`) for the reconcile replace | nexus engine | Source Search (264-research-35) |
| `RequestContext.Principal.credentialHash`, `RequestContext.current()` (per-bearer key) | nexus engine | Source Search (264-research-32) |
| `currentOffsetDateTime()` renders as Postgres `current_timestamp` (transaction start) | jOOQ, Postgres | Docs Only for the rendering; the repository's own javadoc and `TupleAnnounceTest.java:425` agree (264-research-16) |
| `clock_timestamp()` for a notice's `created_at` (the instant of the call) | Postgres | Docs Only, inferred, not read; the notice path passes it explicitly (264-research-23, -24) |
| Postgres sequence semantics (rolled-back values burn) | Postgres | Docs Only, used only to reject an option (264-research-7) |
| `GET /v1/memory/list`, `/get` (reconcile; row read-back) | nexus engine | Spike for live row counts (264-research-10); Source Search for timestamp rendering (264-research-14) |

### Scope Verification

The Minimum Viable Validation is in scope and runs inside Phase 1, not after
it. It is one engine test against Postgres: a `board-read` token parks
`POST /v1/tuples/wait` on `notice/memory/threads` and `notice/memory/asks`; a
tenant token puts to `threads` (one commit), renames a row with a put carrying `replaces`,
and deletes an `asks` row (three commits in all); the proof is the parked call returning within one
second of the first commit and the reader seeing, per commit, the put's upsert, then the set {delete of the
old title, upsert of the new title}, then the `asks` delete, with the right titles and
full-precision `ts`, plus 403 for the same token's `/out`, its `/rd` on another
subspace, and a `/wait` with `announce`. It depends on Steps 2 to 5 of Phase 1
and on kp0xx being merged (Prerequisites). The Test Plan lists the remaining
cases; the Phase 2 week of live reading is not part of the Minimum Viable
Validation and is not a substitute for it.

### Cross-Cutting Concerns

- **Versioning**: the change is additive on the wire (a new template, two newly
  admitted `board-read` routes, a new 403 code `reserved_template`, a new notice `op` value `reconcile`, and a new 429 for the per-bearer park limit), recorded in
  the wire ledger entry (Phase 1 Step 6). No client or API version changes. It
  ships in the first engine tag after `engine-service-v0.1.208` that carries this work; no release hold applies.
- **Build tool compatibility**: N/A. No new dependency (New Dependencies:
  None); the build is the engine's existing Maven build.
- **Licensing**: N/A. No third-party code or library is added.
- **Deployment model**: engine-service release through the `engine-release`
  skill, in the first tag after `engine-service-v0.1.208` that carries this work, with no client release needed to serve (Phase 2 Activation Step 1).
  Both modes (local and cloud) run the same engine, so the engine's behaviour is
  the same in each. The cloud edge sits in front of the engine and has its own
  long-poll admission: it had 24 permits on 2026-12-12, and a parked `/wait`
  past the 24th got 503 with `Retry-After: 2` at the edge, never reaching the
  engine. conexus-oqed raised the edge pool to 48 on 2026-12-13 (Validation,
  item 3). Rollback is an engine rollback; nothing in the database needs
  undoing (Failure Modes).
- **IDE compatibility**: N/A. No editor or IDE surface is touched.
- **Incremental adoption**: the panel keeps polling until the engine tag is
  deployed and falls back to polling on a 403 or 404 from the tuple routes
  (reader's loop, step 7). Old clients are covered because the engine posts the
  notices. Notices appear for every `threads` or `asks` write from the deploy
  onward, with no per-reader switch.
- **Secret/credential lifecycle**: no new credential. The existing `board-read`
  token (kp0xx) is widened to two read-only tuple routes held to two named
  subspaces (RDR-265 Step 3 later added `session/state`); its issue, storage and rotation are kp0xx's and are unchanged. A
  `board-read` token still cannot write (no `out`, no `announce`). A `board-read` bearer may hold at most two parked calls at once, and a third gets 429; the count is kept per bearer, keyed on the `credentialHash` of `RequestContext.Principal` (264-research-32). Notices carry
  titles but no content; a title can still be sensitive, and the tenant scoping
  in 264-research-9 keeps another tenant from reading it.
- **Memory management**: N/A for the engine heap; the cost is database rows.
  Notices live 600 s and stay in `nexus.tuples` until the 6-hour sweep, bounded
  by `max_live_rows: 5000` per subspace in any 600 s window. At the cap rate that is about 180,000 physical rows per subspace between two 6-hour sweeps (5000 per 600 s over 36 windows), and about 360,000 across both subspaces, because the cap counts only live rows and only the sweep removes dead ones; a reconcile notice posted past the cap is exempt from the cap and replaces the live one for its project (The cap path), so it adds at most one row per project and subspace, and each notice is under the 4096-byte body limit (264-research-5,
  -8). A reconcile row whose 600 s has passed is not live: it counts neither against the cap nor as the one live reconcile row, and it stays in `nexus.tuples` until the 6-hour sweep. The daily write rate is unmeasured (264-research-10). A reader's batch
  is at most 300 notices per subspace per call.

### Proportionality

The change is one template, two new engine classes (`MemoryNotices` and
`TupleWritesWithin`), two file moves forced by the size cap (`MemoryImports`,
and `drainReplaceWithin` with its writer), one exception class
(`BoardReadParkCap`) with one `/park_stats` counter, a guard extension for two
tuple routes, and the cap path with its per-write limit and reconcile replace,
for a single consumer. The cap path is kept rather than cap-and-log with the
hourly reconcile, because cap-and-log loses the reader's signal during a bulk
write: a 5,000-notice import would leave a board reader waiting for the hour.
The per-bearer park limit is kept rather than counting board-read calls under
the tenant, because `rd` and `wait` have no per-claimant cap (Admission), so
a read-only credential sharing a tenant could hold the pool's 16 global park
slots alone. The document is long for that: about 1,360 lines with 55 research records. The
length is mostly in the write census, the `ts` table and the ordering and
look-back reasoning, each of which a reviewer needs to check the guarantee, so
none is padding. Candidates to trim before locking: the Test Plan repeats rows
of "Which writes post which notices" and Phase 1 Step 4 in a third form; the
Briefly Rejected list repeats three items already argued in Decision Rationale
(announce mode, the sequence number, the tenant import); and the Relationship
to Prior RDRs table carries several lines that restate the Research Findings.

## References

- `docs/rdr/rdr-205-linda-tuple-space-over-postgres.md` :505-541 (Approach and consumer rule), :796-802 and :1049-1052 (`LISTEN/NOTIFY`), :1636-1648 (Proportionality)
- `docs/rdr/rdr-211-board-queue-and-lock-tuple-templates.md` :60-61; `docs/rdr/rdr-220-ci-status-from-github-webhooks-to-the-tuple-space.md`; `docs/rdr/rdr-209-heat-based-graduation-between-memory-tiers.md`
- Engine source at develop `b68827992c`: `service/src/main/java/dev/nexus/service/db/MemoryRepository.java`, `IdentityBoard.java`, `IdentityFenceReads.java`, `IdentityRepository.java`, `IdentityRetention.java`, `TenantImportLoad.java`, `TenantExport.java`, `TupleRepository.java`, `TupleWaitRegistry.java`, `TupleLimits.java`; `http/MemoryHandler.java`, `http/TupleHandler.java`, `http/BoardCiGuard.java`; `tuples/TemplateRegistry.java`, `tuples/TemplateSchema.java`; `board/OwnerStamper.java`; `NexusService.java`; `resources/tuples/templates/board.yaml`, `board-ci.yaml`; `resources/db/changelog/memory-001-baseline.xml`, `tuples-001-baseline.xml`
- `service/src/test/java/dev/nexus/service/TupleAnnounceTest.java:425` (the late-commit skip), `MemoryRepositoryQuarantineReadPathTest.java` (the reflection-derived path test)
- nexus-kp0xx, merged to develop as `1de72d4a2d` (its branch was `origin/feature/nexus-kp0xx-board-read-scope` `189c297b63`): `BoardReadGuard.java`, `AuthFilter.java:348-356` on develop (the branch lines were 337-347), `docs/wire-contract-pending.md` board-read entry
- `scripts/file_size_ratchet.py`, `scripts/file-size-exceptions.txt`
- T2 `nexus_rdr/264-research-1` to `264-research-55`, 55 records (the table in Investigation lists each)
- Beads: nexus-mm7xj (this RDR), nexus-kp0xx (the board-read scope)

## Revision History

- 2026-12-06: Gate round 1 — PASSED (0 Critical, 7 Significant, 0 ship-blocker(s)); blob `ea4ccee4f87e`; critique `nexus_rdr/264-gate-critique-2026-12-06-r1`.
- 2026-12-06: Gate round 2 — PASSED (0 Critical, 3 Significant, 0 ship-blocker(s)); blob `4bbf042f9992`; critique `nexus_rdr/264-gate-critique-2026-12-06-r2`.
- 2026-12-06: Gate round 3 — PASSED (0 Critical, 0 Significant, 0 ship-blocker(s)); blob `eb504f0feac7`; critique `nexus_rdr/264-gate-critique-2026-12-06-r3`.
- 2026-12-09: Post-gate amendments follow, one line each. They were made against the gated blob `eb504f0feac7` while Phase 1 was built (wording list on nexus-mm7xj.6 and .7, T2 `nexus_rdr/264-close-critique-2026-12-16` Significant 1) and landed on develop with the RDR in `f2a714e8a3`. They are not a gate round.
- 2026-12-09: `MemoryNotices.post` catches only `TupleException` and `DataAccessException`, inside its savepoint, so the "never throws" claim is gone and any other exception propagates and rolls the write back. One savepoint covers every notice of one `post` call, and a reconcile notice takes its own (`f2a714e8a3`).
- 2026-12-09: A client `/wait` with `announce` (row-level or per-subscriber) on `notice/memory/<project>` is refused 403 `reserved_template` before the repository stamps a row, as `out` and `ack` are. Round 1 review finding CR-S1; code in `32d4a07726`.
- 2026-12-09: A `board-read` `/rd` or `/wait` admits an empty `keys_pattern` `{}` as equal to an absent or null one (code in `938bebf988`, `BoardReadGuard.admitsTupleBody`). The gated text said the pattern is absent or exactly `{"project": <that project>}`.
- 2026-12-09: The per-write limit is stated per subspace, and the latency bound is 1,002 inserts across the two subspaces (500 notices and one reconcile to each), not 501. The premise that each census path writes one project is dropped: `importBatch`, `expire` and `mergeMemories` can name both (`f2a714e8a3`). The measured bound is under Critical Assumptions.
- 2026-12-09: The park-cap refusal text says that only `BoardReadParkCapException` renders the empty probe shape, and that `ParkCapExceeded` has no such catch and is unchanged. The gated text said the refusal returns the empty probe shape "as `ParkCapExceeded` does" (`f2a714e8a3`).
- 2026-12-09: The client gains a typed error, `BoardReadParkCapError`, for the 429, and the `TupleError` classes move to `nexus.db.t2.tuple_errors`, which `http_tuple_store` re-exports. The gated text said the client changes help text only (`f2a714e8a3`; code in `1b6f1c4fa6` and `12363a27de`).
- 2026-12-09: The 2 s `lock_timeout` covers the whole `post()` call, the main notice inserts included, and stays through the reconcile insert; reconcile locks are taken in sorted project order; `maintainTenant` is a write that serialises a tenant's writers on one row (`f2a714e8a3`; code in `0652fb3e1c`).
- 2026-12-09: The release-hold wording is dropped. `service-tokens-008` and `catalog-054-1` both shipped in `engine-service-v0.1.208`, so the engine tag is the first one after it that carries this work (`f2a714e8a3`).
- 2026-12-09: Built facts added to the design: `DrainWrite` is package-private in `TupleWritesWithin`; two test seams live in production classes (`ExecuteListenerSeam`, `MemoryNotices.Probe`); three signatures change beyond the import move (`MemoryHandler`'s constructor, `TenantDataRoutes.register`, `IdentityRepository`'s constructors) (`f2a714e8a3`).
- 2026-12-09: The reader's loop takes the tail cursor first and reconciles second, so a write between the two is read by the first wait and not left to the look-back. This matches the panel's reviewed reader (labrun PR #262) and gate round 3 observation 6; the "restarted reader reconciles and reads from the tail" sentence changes to match (`e66ab3f5e3`).
- 2026-12-16: Close edits: Critical Assumption 5 and the Prerequisites box ticked from the nexus-mm7xj.4 measurement; Assumption 4 stays open with its evidence stated; the 601- and 1,000-notice reader scenarios marked consumer-owned; the References count corrected to 55; a pointer to RDR-265 Step 3 added where the admission is said to cover exactly the two notice subspaces; the week-one status recorded under Validation item 3.
- 2026-12-16: Second close edits: Gap 1's delivered benefit restated as latency, with call volume stated as unmeasured; the edge's long-poll admission added to Deployment model and Risks; RDR-265 Step 3 pointers added at the remaining admission sites; gate-time text marked as such; Critical Assumption 4's disposition recorded as pending.
