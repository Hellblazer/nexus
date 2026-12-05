---
title: "Board write notices in the tuple space: the engine announces each write to the threads and asks projects"
id: RDR-264
type: Feature
status: draft
priority: medium
author: Hal Hildebrand
reviewed-by:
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
the open asks on the threads board and the due dates of board threads. It reads
the board with a read-only token (nexus-kp0xx, scope `board-read`) by polling the
engine once a minute: `GET /v1/memory/list?project=threads`, then `GET
/v1/memory/get` for changed titles and for the answer record of each open ask.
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
tuple space.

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
| RDR-213 (closed), channel delivery | Adjacent, finished | Its per-subscriber announce mode (nexus-q82tk) is the engine's answer to the since-cursor late-commit defect (264-research-6). This RDR does not use it for the board-read token, because announce mode writes delivery rows; that choice is an open question for Sam (Prerequisites). |
| RDR-209 (closed), heat-based graduation | Constraint | Every tracked memory read bumps `access_count` (`MemoryRepository.java:1262`, `:1278`). A notice on that write would make a reader's own read post a notice that wakes it again, so access tracking posts nothing (264-research-3). Heat is otherwise untouched: the reader's `/get` calls are the ones it makes today, and the `board-read` `/get` records no access (nexus-kp0xx wire entry). |
| RDR-207 (closed), summarization at the expiry boundary | Constraint | Expiry quarantines a row instead of deleting it, and every read hides a quarantined row. For a board reader a quarantine is a delete and a restore is an upsert; the design maps them so. |
| RDR-245 (closed), structured asks; RDR-253 (accepted), session identity | Origin of the two projects | RDR-245 created the `asks` answer records on the `threads` board. RDR-253 added engine-side writes to `threads`: the retitle on identity promote and rename, and the delete of an identity's entry when it is tombstoned or purged (264-research-2). Those writes have no client, which is Gap 2. |
| nexus-kp0xx (bead, not an RDR; branch `feature/nexus-kp0xx-board-read-scope`, not on develop) | Prerequisite | It adds the `board-read` token scope this RDR widens. This RDR builds on its `BoardReadGuard` and `AuthFilter` branch and cannot land before it (Prerequisites). |

## Context

### Background

The midnite panel (labrun-916r on chas, run by the lab session labrun_79e)
shows Sam what waits on him: open asks and board thread due dates. It reads
with a `board-read` token and polls once a minute (Problem Statement). Its
author sent the consumer constraints on 2026-12-06; they are recorded in T2
`nexus_rdr/264-research-1` and this design honours each of them:

- one subspace per project, `threads` and `asks`, named exactly, so `board-read`
  can admit those two and nothing else;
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
  scopes (`board-ci`, and `board-read` on the kp0xx branch) are checked at the
  filter by method and path, and again in the handler.
- Release: an engine change ships as an `engine-service-v*` tag through the
  `engine-release` skill, separately from the conexus client release. This RDR
  changes no client code.

## Research Findings

### Investigation

Read the engine at develop `b68827992c` (the worktree's base), the kp0xx branch
at `189c297b63` through `git show`, RDR-205, RDR-209, RDR-211 and RDR-220, and
the tuple templates under `service/src/main/resources/tuples/templates/`. Ran
`nx memory list` against the live tenant for row counts. Records, in T2 project
`nexus_rdr`:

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

#### Dependency Source Verification

| Dependency | Source Searched? | Key Findings |
| --- | --- | --- |
| Engine `MemoryRepository`, `IdentityBoard`, `IdentityFenceReads`, `TenantImportLoad` | Yes | Every runtime write to `nexus.memory` (264-research-2, -3) |
| Engine `TupleRepository`, `TupleWaitRegistry`, `TupleHandler` | Yes | `drainReplaceWithin` writes inside a caller's transaction; `rd` and its cursor; 25 s timeout cap; 1 s re-run timer; 16 global park slots (264-research-4, -6) |
| Engine `TemplateRegistry`, `TemplateSchema`, `TupleLimits` | Yes | Classpath template list; segment-count resolution; pinned key values; 256-byte field and 4096-byte body limits (264-research-5) |
| kp0xx `BoardReadGuard`, `AuthFilter` | Yes, on the branch | Method and URI checks only; the body is never read (264-research-9) |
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
- [x] Every write that changes what a board reader sees is in the census. —
  **Status**: Verified for develop `b68827992c` (264-research-2, -3). A path
  added later is caught by the reflection test in Phase 1 Step 4, which fails
  on any public `MemoryRepository` method it cannot classify. —
  **Method**: Source Search
- [ ] A since-cursor reader that repeats a short look-back read catches the
  notices the cursor skips. — **Status**: Unverified. It holds when the
  look-back window is longer than the longest memory transaction on the two
  projects; how long those transactions run was not measured (inferred, not
  read: they are single-row statements and, for put-or-merge, a scan of one
  project). Phase 1 Step 4 measures it in the engine test, and the hourly
  reconcile covers what the look-back misses. — **Method**: Spike (Phase 1 Step 4)
- [ ] The extra statements on a `threads` or `asks` write cost little. —
  **Status**: Unverified; measured in Phase 1 Step 4, reported, with no target
  set in advance. — **Method**: Spike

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
two subspaces, and nothing else in the tuple space. Readers that miss a notice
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
dimensions:  op (string, required): upsert | delete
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
restarted reader reconciles and reads from the tail, so it never needs a notice
older than its own restart (264-research-1). Ten minutes covers a reader's
network drop or an engine restart (tuples persist in Postgres across it).
The panel's author asked for about 10 minutes with 1 hour as margin; the
template's retention is a ceiling, and raising it later is one YAML value.
Expired rows stop being readable at once and are deleted by the 6-hour sweep
(264-research-8). The claim-log boot check (claim-log TTL greater than
retention plus one sweep interval) holds with the 180-day default.

Why `max_live_rows: 5000`: it bounds a runaway writer. Live rows are the
unexpired ones, so 5000 means 5000 board writes in 10 minutes. A write past
the cap still commits; only its notice is dropped and logged (below).

#### The notice

```text
keys:  {"project": "threads"}
dims:  {"op": "upsert"}
body:  {"project": "threads", "title": "<title>", "op": "upsert",
        "ts": "2026-12-06T14:03:07.123456Z"}
```

- `title` is in the body, not in a key or dim, because a key or dim value is
  limited to 256 bytes and a memory title is unbounded (264-research-5). The
  body limit is the global 4096 bytes. A title too long for the body is
  replaced by `"title": null, "title_omitted": true`; a reader treats that
  notice as "reconcile this project now". Today's titles are under 100
  characters (264-research-10).
- `ts` is ISO-8601 UTC at microsecond precision. For an upsert it is the row's
  stored `timestamp` after the write; for a delete it is the engine's clock at
  the delete. `/list` and `/get` render whole seconds (264-research-10), so `ts`
  lets a reader tell two writes in one second apart. An import keeps the
  source row's timestamp and a restore leaves the timestamp alone, so `ts` can
  be older than an earlier notice: a reader re-reads on every upsert notice
  and never skips one because `ts` is not newer.
- No sequence number. None exists, and a new one would not make a gap mean a
  lost notice (264-research-7). The reader's tuple cursor and the reconcile
  take its place.
- No content, tags, session, agent or identity.

#### Which writes post which notices

Only rows in project `threads` or `asks` post. For any other project the cost
is one set lookup and no SQL. Each path below is from 264-research-2; the
statement that changes the row returns the project and title it changed
(`RETURNING`), so a delete by id or a merge still knows what to announce.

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
| `IdentityBoard.deleteEntries` | delete of each deleted entry's title |

A rename is therefore always a delete of the old title and an upsert of the new
one, as the consumer asked. A write that changes nothing (a delete that found
no row, a retitle refused as `title_taken`) posts nothing.

Writes that post nothing, each for its reason in 264-research-3: access
tracking on a read, the identity stamp after a write, the rollup mark of
`insertSummary`, `reap` (it deletes rows a quarantine already hid, and their
delete notice went out then), the tenant import load (it fills an empty tenant;
a reader reconciles when it starts), and Liquibase changesets.

#### Transaction semantics

The notice is written in the memory write's transaction, after the memory
statement, under a savepoint:

1. The write runs as today.
2. If the change touches `threads` or `asks`, the engine sets a savepoint,
   writes each notice through the tuple repository's in-transaction write
   (the same `writeOut` path `out` uses, with the caller's context), and
   releases the savepoint.
3. If a notice insert fails for any reason (a full `max_live_rows`, a database
   error), the engine rolls back to the savepoint, logs
   `event=memory_notice_failed tenant= project= op= reason=`, and lets the
   memory write commit. A board write is never refused because its notice
   could not be posted.
4. After the transaction commits, the owner of the transaction signals the
   wait registry for each subspace it posted to, as `drainReplaceWithin`'s
   callers do (264-research-4). Where a path does not signal (an identity
   sweep, say), a parked reader still finds the row within one second, on the
   wait registry's re-run timer (264-research-6).

What this gives: a rolled-back write leaves no notice, because the notice
rolls back with it. A committed write has a notice unless step 3 fired, and
step 3 always leaves a log line. Posting after commit in a second transaction
was considered and rejected (Alternative 2).

Cost on the write path, for `threads` and `asks` writes only: a savepoint and
its release, the tuple-tenant read the insert path makes (an upsert at most
once a minute per tenant), the `max_live_rows` count, and the insert itself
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
  implementer's; the rule is that neither file grows.

Interfaces (illustrative; verify signatures during implementation):

```text
// TupleWritesWithin (new), inside the caller's tenant-scoped transaction
byte[] outWithin(DSLContext ctx, String tenant, String subspace,
                 Map<String,String> keys, Map<String,String> dims,
                 String body, String nonce)
  throws TooLargeException, SchemaViolationException,
         MaxLiveRowsExceededException, UnknownSubspaceException

// MemoryNotices (new)
record Change(String project, String title, Op op, OffsetDateTime ts)   // Op: UPSERT | DELETE
Set<String> post(DSLContext ctx, String tenant, List<Change> changes)  // subspaces written; never throws
void signal(String tenant, Set<String> subspaces)                       // call after commit
```

#### Client writes to the template are refused

`TupleHandler` refuses `out` (and an `ack` reply) whose subspace resolves to
`notice/memory/<project>`, with 403 and code `reserved_template`, whatever the
token. The engine writes notices through the repository, never through the
route, as the owner stamper does (264-research-5). A forged notice could only
make a reader re-read, but a template whose doc says "the engine alone"
should hold to it.

#### The board-read admission

On the kp0xx branch the `board-read` scope admits GET on three memory routes
(264-research-9). This RDR adds two tuple routes, judged in two places as the
memory routes are:

- `AuthFilter` (through `BoardReadGuard.admits`) admits `POST /v1/tuples/rd`
  and `POST /v1/tuples/wait`, with no query string. Every other tuple route
  stays refused.
- `TupleHandler`, which reads the body, refuses a `board-read` request unless:
  - for `/rd`: `subspace` is exactly `notice/memory/threads` or
    `notice/memory/asks` (string equality, not template resolution);
    `keys_pattern` is absent or `{"project": <that project>}`;
  - for `/wait`: every spec names one of those two subspaces under the same
    rule, and no spec carries `announce` (announce mode writes delivery rows,
    which a read-only token must not do);
  - `timeout_s` is within the engine's existing cap. There is no separate cap
    for this scope: the engine-wide `NX_TUPLE_TIMEOUT_CAP_SECONDS` (default
    25 s, inside the 10 to 60 s the panel accepts) applies, and a larger value
    is the existing 400 `TimeoutTooLong` (264-research-6).
- Refusals are 403 with a body that names `board-read`, as kp0xx's are.

Why `/wait` as well as `/rd`: a reader of both projects with `/rd` alone parks
two calls and holds two of the engine's 16 global park slots; one `/wait`
over both subspaces holds one (264-research-6). `/rd` stays for the tail read
(`order: desc`, which `/wait` does not take).

Tenancy: the token's tenant scopes every read through row-level security and
an explicit tenant equality (264-research-9), and notices are written in the
writer's tenant, so a `board-read` token sees only its own tenant's notices.

#### The reader's loop (consumer side, for the panel; not built here)

1. On start: reconcile both projects; then for each subspace take the tail
   cursor with `rd {order: "desc", n: 1, timeout_s: 0}` (no row means "from the
   start", which is at most 10 minutes of notices).
2. Wait: `wait {subspaces: [{subspace, since: <cursor>, n: 300}, ...],
   timeout_s: 25}`.
3. For each returned notice: an upsert means `GET /v1/memory/get` for that
   title; a delete means drop it; `title_omitted` means reconcile that project.
   Dedupe titles per wake. Advance each cursor to its last row's
   `(created_at, id)`.
4. After every return, timeouts included, read back a short window with
   `rd {since: {created_at: <cursor - W>, id: "00..00"}, n: 300, timeout_s: 0}`
   and act on notices whose tuple id it has not seen. This catches a notice
   whose transaction started before, and committed after, one the reader
   already read: the cursor skips such a row for good (264-research-6). W is
   longer than the longest memory transaction on these projects; 60 s is the
   suggestion, to be checked against Phase 1 Step 4's measurement.
5. Reconcile every hour, and at once after an error, a 429 `ParkCapExceeded`
   (back off and retry), or a gap longer than 10 minutes since the last
   successful read.
6. Fall back to the one-minute poll on a 403 or 404 from the tuple routes: an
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
surface to admit (Gap 3). The 10-minute life matches what a running reader
needs and keeps the table small.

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
- The notice's `created_at` is taken later, so the late-commit window is the
  short notice transaction instead of the memory transaction.

**Cons**:

- A crash, a restart or a failed connection between the commit and the `out`
  loses the notice with no record.
- A second transaction per board write.
- `IdentityBoard`'s writes run inside `IdentityRepository`'s transaction, so
  each caller would need its own after-commit hook.

**Reason for rejection**: the savepoint gives the same protection to the write
without the silent loss; the late-commit window is handled by the reader's
look-back read either way.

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
  nothing (kp0xx wire entry). Open for Sam (Prerequisites).
- **Coalescing notices per title**: optional for the consumer, who dedupes per
  wake; one notice per write is simpler to test.
- **A notice for the tenant import load**: it fills an empty tenant; a reader
  starts with a reconcile.

## Trade-offs

### Consequences

- A board reader learns of a change within a second of its commit, and a quiet
  board costs a parked read instead of a list call a minute (positive).
- Every writer is covered, old clients and engine-internal paths included,
  because the engine posts (positive).
- Each `threads` or `asks` write does a few more statements in its
  transaction; other projects are unaffected (negative, small, measured in
  Phase 1 Step 4).
- `MemoryRepository` and `TupleRepository` lose some code to new modules
  before they gain any (neutral; required by the file-size rule).
- A reader that parks holds one of the engine's 16 global park slots
  (negative; see Risks).
- `board-read` gains two routes, each held to two named subspaces (neutral;
  the surface is still read-only).

### Risks and Mitigations

- **Risk**: a since cursor skips a notice whose transaction committed late
  (264-research-6).
  **Mitigation**: the reader's look-back read after every return, and the
  hourly reconcile. The skip window is the length of one memory transaction on
  these projects.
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
  answers 429 and the reader backs off; `NX_TUPLE_PARK_CAP_GLOBAL` can be raised.
- **Risk**: a new write path added to `MemoryRepository` later posts nothing.
  **Mitigation**: the reflection test fails on any public method it cannot
  classify (Phase 1 Step 4).
- **Risk**: access tracking posting notices would make every reader's read wake
  it again.
  **Mitigation**: access tracking is on the no-notice list and a test asserts a
  `/get` posts nothing.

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

## Implementation Plan

### Prerequisites

- [ ] All Critical Assumptions verified
- [ ] nexus-kp0xx merged to develop (this RDR extends its `BoardReadGuard`
  and `AuthFilter` branch). Its engine tag is held behind catalog-054-1 by
  `scripts/release-holds.txt` (kp0xx wire entry); this RDR adds no changeset,
  but it ships no earlier than kp0xx's tag.
- [ ] Sam decides two questions. First, whether `board-read` should instead
  read through the per-subscriber announce mode, which closes the late-commit
  skip in the engine but writes delivery rows under a read-only token
  (Briefly Rejected). Second, whether the retention is 600 s or the panel
  author's 3600 s margin (The template and its subspaces).

### Minimum Viable Validation

One engine test against Postgres: a `board-read` token parks
`POST /v1/tuples/wait` on `notice/memory/threads` and `notice/memory/asks`; a
tenant token then does `POST /v1/memory/put` to `threads`, a put with
`replaces` (a rename) in `threads`, and a delete in `asks`; the parked call
returns within one second of the first commit, and the reader, following its
cursor, sees exactly: upsert, delete of the old title, upsert of the new title,
delete, with the right titles and full-precision `ts`. The same token's
`/v1/tuples/out`, its `/rd` on any other subspace, and a `/wait` with
`announce` are refused with 403.

### Phase 1: Code Implementation

#### Step 1: Make room

Move the import methods and `ImportRow` out of `MemoryRepository` into
`MemoryImports`, and `drainReplaceWithin` with its helpers' visibility into a
new class beside `TupleRepository`. Pure moves: the existing tests of import,
the aspect drain and the tuple repository pass unchanged before anything else
lands.

#### Step 2: Template, tests first

Add to `TemplateRegistryTest` a case that loads `notice/memory/<project>`,
resolves both subspaces to it, refuses a third project value, and reports a
600 s retention. Then add the YAML and its name in the registry list.

#### Step 3: Client writes refused, tests first

A `TupleHandler` test: `out` and an `ack` reply to `notice/memory/threads` with
a tenant token answer 403 `reserved_template`; `out` to `board/threads` is
unchanged. Then the guard.

#### Step 4: Notices from every write path, tests first

Tests against Postgres, one per row of the "Which writes post which notices"
table, each driving the path (through the HTTP route where one exists) and
reading the subspace: the expected notices, their order, and their fields.
Then the negative cases: a write to another project posts nothing; a `/get`
(access tracking), the identity stamp, `insertSummary`, `reap` and a tenant
import post nothing; a write rolled back after its notice leaves no notice; a
notice failure (forced by a test hook, and by a full `max_live_rows`) commits
the write, posts nothing and logs `memory_notice_failed`; a long title posts
`title_omitted`. A reflection test, after `MemoryRepositoryQuarantineReadPathTest`,
lists `MemoryRepository`'s public methods and fails on any method that is
neither a read, a notice-posting write with a case above, nor a named exempt
write. The same step measures two numbers and records them in the bead: the
added time of a `threads` put with notices against one without, and the
longest memory transaction on the two projects in the test (for the reader's
look-back window). Then `MemoryNotices`, `outWithin`, and the calls from
`MemoryRepository` and `IdentityBoard`, with the after-commit signal.

#### Step 5: The board-read admission, tests first

`BoardReadGuardTest` cases for the two new paths (POST only, no query string)
and `BoardReadTokenScopeTest` cases end to end: `/rd` and `/wait` on the two
subspaces admitted; another subspace, a mismatched `keys_pattern`, an
`announce` spec, `/rdp`, `/out`, `/in` and `/subspace_list` refused with 403
naming `board-read`; `timeout_s` above the cap gets the existing 400. Then the
guard and the `TupleHandler` body check.

#### Step 6: Records

The wire ledger entry in `docs/wire-contract-pending.md` (additive: a new
template, a new admitted scope on two tuple routes, a new 403 code), and
`changelog/unreleased/nexus-mm7xj.md`.

### Phase 2: Operational Activation

#### Activation Step 1: Engine release

Cut and deploy through the `engine-release` skill, after kp0xx's tag. No
client release is needed.

#### Activation Step 2: The panel switches

Tell labrun_79e the engine tag. The panel adopts the reader's loop, keeps the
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
  old title, then an upsert of the new one.
- **Scenario**: identity rename and promote that retitle a board entry, and a
  promote refused as `title_taken` — **Verify**: delete plus upsert for the
  first two; nothing for the refusal.
- **Scenario**: identity tombstone sweep deletes a board entry — **Verify**: a
  delete notice for its title.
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
- **Scenario**: the notice insert fails (test hook; full `max_live_rows`) —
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
- **Scenario**: the late-commit case for a notice (a memory transaction held
  open while a later one commits and is read) — **Verify**: the cursor read
  skips it and the look-back read with W returns it.
- **Scenario**: a new public write method added to `MemoryRepository` without a
  classification — **Verify**: the reflection test fails naming it.

## Validation

### Testing Strategy

1. **Scenario**: the Minimum Viable Validation.
   **Expected**: passes against Postgres in the engine suite.
2. **Scenario**: every Test Plan case.
   **Expected**: passes; the reflection test classifies every public
   `MemoryRepository` method.
3. **Scenario**: the deployed engine with the panel reading.
   **Expected**: over the first week the panel's hourly reconcile finds no
   change the notices missed, or each one it finds is explained by a
   `memory_notice_failed` line or the late-commit window.

### Performance Expectations

No target is set. Phase 1 Step 4 measures the added time of a `threads` write
with notices and records it with the review. The comparison that motivates the
change is not a throughput claim: a quiet board costs the reader a parked read
instead of a list call a minute.

## Finalization Gate

> Complete each item with a written response before
> marking this RDR as **Accepted**. Written responses
> prevent rubber-stamping and produce a review record.

### Contradiction Check

[State any conflicts between Research Findings and
the Proposed Solution. If none exist, state
"No contradictions found between research findings,
design principles, and proposed solution."]

### Assumption Verification

[Confirm all Critical Assumptions are verified. List
any that remain unverified with a plan to verify
before implementation begins.]

#### API Verification

| API Call | Library | Verification |
| --- | --- | --- |
| [method/endpoint] | [library name] | Source Search / Spike / Docs Only |

### Scope Verification

[Confirm the Minimum Viable Validation is in scope
and will be executed during implementation, not
deferred. State the specific test or proof.]

### Cross-Cutting Concerns

[For each applicable concern, state how it is
addressed in this RDR. Mark the rest N/A.]

- **Versioning**: [How addressed | N/A]
- **Build tool compatibility**: [How addressed | N/A]
- **Licensing**: [How addressed | N/A]
- **Deployment model**: [How addressed | N/A]
- **IDE compatibility**: [How addressed | N/A]
- **Incremental adoption**: [How addressed | N/A]
- **Secret/credential lifecycle**: [Generation,
  storage, rotation, override | N/A]
- **Memory management**: [Peak memory estimation,
  streaming strategy, cleanup | N/A]

### Proportionality

[Is the document right-sized for the change? Flag
any sections that should be trimmed before locking.]

## References

- `docs/rdr/rdr-205-linda-tuple-space-over-postgres.md` :505-541 (Approach and consumer rule), :796-802 and :1049-1052 (`LISTEN/NOTIFY`), :1636-1648 (Proportionality)
- `docs/rdr/rdr-211-board-queue-and-lock-tuple-templates.md` :60-61; `docs/rdr/rdr-220-ci-status-from-github-webhooks-to-the-tuple-space.md`; `docs/rdr/rdr-209-heat-based-graduation-between-memory-tiers.md`
- Engine source at develop `b68827992c`: `service/src/main/java/dev/nexus/service/db/MemoryRepository.java`, `IdentityBoard.java`, `IdentityFenceReads.java`, `IdentityRepository.java`, `IdentityRetention.java`, `TenantImportLoad.java`, `TenantExport.java`, `TupleRepository.java`, `TupleWaitRegistry.java`, `TupleLimits.java`; `http/MemoryHandler.java`, `http/TupleHandler.java`, `http/BoardCiGuard.java`; `tuples/TemplateRegistry.java`, `tuples/TemplateSchema.java`; `board/OwnerStamper.java`; `NexusService.java`; `resources/tuples/templates/board.yaml`, `board-ci.yaml`; `resources/db/changelog/memory-001-baseline.xml`, `tuples-001-baseline.xml`
- `service/src/test/java/dev/nexus/service/TupleAnnounceTest.java:425` (the late-commit skip), `MemoryRepositoryQuarantineReadPathTest.java` (the reflection-derived path test)
- nexus-kp0xx at `origin/feature/nexus-kp0xx-board-read-scope` `189c297b63`: `BoardReadGuard.java`, `AuthFilter.java:337-347`, `docs/wire-contract-pending.md` board-read entry
- `scripts/file_size_ratchet.py`, `scripts/file-size-exceptions.txt`
- T2 `nexus_rdr/264-research-1` to `264-research-12`
- Beads: nexus-mm7xj (this RDR), nexus-kp0xx (the board-read scope)

## Revision History

[One dated line per gate round, as the gate prints it. The findings themselves are
not copied here: they live in the T2 gate records, which keeps the design sections clean.]
