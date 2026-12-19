---
title: "Opt-in Read Counting for Memory Heat"
id: RDR-271
type: Feature
status: draft
priority: high
author: colophon
reviewed-by:
created: 2026-12-19
related_issues: ["nexus-1gdv0.4", "nexus-1gdv0.3"]
---

# RDR-271: Opt-in Read Counting for Memory Heat

## Problem Statement

RDR-209 planned to move memory notes (T2 rows) that people and agents keep
using into permanent knowledge (T3), and to let unused notes expire sooner.
That plan needs a "heat" signal: how often a note is read. Its Phase 0b
shipped a read counter, `access_count` with `last_accessed`, that counts
each time a caller receives a row. The graduation phases (Phases 1 and 2)
were deferred until a re-census showed whether the counter has a usable
tail.

The re-census ran on 2026-12-19 (T2 `nexus_rdr/209-research-12`). Sam
revived Phases 1 and 2 on it, and said the signal is important to get
right. The counter cannot carry that signal as it stands. A census of every
caller (T2 `nexus_rdr/209-research-13`) found 5 call sites where a person or
an agent chooses to read a note, and 39 where automation reads one and
counts it with no way to opt out. The 15 session board entries took about
112,000 of the 220,724 reads counted in 30 days.

### Enumerated gaps to close

#### Gap 1: Automated reads count as heat

Hooks, the compaction checkpoint, the session board scripts, the RDR
preamble scripts, the ask path and the read-back after every `memory_put`
all increment the counter. A threshold set on this counter would graduate
what automation touches, not what anyone chose to use.

#### Gap 2: A read cannot say that it was chosen

Nothing in a request tells the engine whether a person or agent chose the
read: the MCP server, the CLI and the hooks share one client and one data
token. Only `/v1/memory/search` accepts `access=silent`; reads by id, by
title and title resolution always count (except a read by title under the
board-read credential), and neither the CLI nor the MCP tools expose the
flag (271-research-1, 271-research-2).

#### Gap 3: No baseline under a meaning that graduation can use

The research-12 deltas mix readers that chose a row with automated readers,
and mix old clients (which count every search match) with new ones (which
count the page). The classes cannot be separated after the fact, so no
graduation threshold can be chosen from them.

## Relationship to Prior RDRs

- **RDR-209 (closed):** this RDR revives its deferred Phases 1 and 2. Its
  Phase 0b counter, `access_count`, keeps its meaning ("received by a
  caller"). Heat for graduation moves to a new counter of chosen reads.
  Phase 1's criterion and mark and Phase 2's TTL rule keep their form and
  read the new counter; their thresholds come from it.
- **RDR-057:** its access-weighted TTL extension, `flag-stale` and the cold
  report keep reading `access_count`, unchanged.
- **Wire contract:** the new read parameter `chosen`, `access=silent` on
  `/resolve` and the `memory_chosen_supported` `/version` flag are additive;
  they get a wire-contract ledger entry marked `[additive]`.

## Context

### Background

Memory notes (T2) are per-project records: session board entries, RDR
records, research findings, plans. RDR-209 found that people re-read a small
set of them often, and that those notes belong in T3 where search and the
catalog reach them. Graduation was deferred because the counter's meaning
was unknown.

### Technical Environment

- Engine: `MemoryRepository.trackAccess` and `batchTrackAccess`, called from
  `findByTitle`, `findById`, `resolveTitle` (twice), `search` and
  `MemorySearchPage.run` (209-research-13, file:line in the record).
- Routes: `/v1/memory/get` (id or title), `/v1/memory/resolve`,
  `/v1/memory/search` (the only one with `access=silent`).
- Client: `HttpMemoryStore.get`, `resolve_title`, `search`, `search_page`;
  the `T2Database` facade; three raw HTTP calls in
  `conexus/hooks/scripts/mailbox_drain.py`.

## Research Findings

### Investigation

- 209-research-12: re-census of the hosted store, read-only, 2026-12-19
  10:53Z, against the 2026-11-19 baseline. Delta p50/p90/p99 2/13/55; without
  the 15 board rows 2/13/51, with the top 1% of rows holding 27.8% of reads.
  1,553 gate records carry no `rdr:` tag.
- 209-research-13: census of every code path that writes the counter and
  every caller, classed as chosen (5), automated with no opt-out (39),
  automated and already silent (7), unclear (8).

### Key Discoveries

- The prompt hook already reads the board silently, and the console and the
  aura threads block use `get_all`, which never counts. The board's counts
  most likely come from `scripts/claude-tmux-state:818`, which runs
  `nx memory get` for every live session on each board pass (inferred from
  source, not measured).
- Nothing in a request tells the engine whether a read was chosen: the MCP
  server, the CLI and the hooks share one client and one data token.
- `nx memory search` is not paged, so it counts every match, not the rows it
  prints.
- **✅ Verified** (source search): the counter is written by its own UPDATE
  after each read (`MemoryRepository.trackAccess` :1283-1293,
  `batchTrackAccess` :1299), from exactly five engine reads reached by five
  route branches; only `/search` reads an access field, and any value but
  `silent` counts. The 8 unclear sites all count today.
  *Source: 271-research-1*
- **✅ Verified** (source search): the board-read credential stops counting
  only on `/get` by title, the one route it may reach. No memory route has a
  `/version` capability flag today; the existing memory precedent
  (`title_kinds`) sends a parameter and retries without it on a 400. The
  engine's capability list is the `/version` `*_supported` flags, read through
  `require_flag`.
  *Source: 271-research-2*
- **✅ Verified** (source search): the engine requires PostgreSQL 17, so two
  `ADD COLUMN` statements with constant defaults write no rows; the data-move
  gate does not cover `ADD COLUMN`; the DDL count rises by two and only
  reports below Sam's alarm line; `MemorySchemaLiquibaseTest` and
  `MemoryWriterCensusTest` are exact lists that must name the change.
  *Source: 271-research-3*
- **✅ Verified** (source search): MCP `memory_get` reads through
  `/resolve` and MCP `memory_search` through the paged search; `nx memory
  get` uses `/get` by id or `/resolve`, and `nx memory search` the unpaged
  search. The two census bugs are real: `memory_put`'s read-back is a
  counting `resolve_title` of its own row, and the continuation command asks
  for an empty title, which the CLI refuses, so its block is always empty.
  The tmux board script reads each live session's entry with captured
  output on every pass; that it is the source of the board rows' counts is
  still inferred, not measured.
  *Source: 271-research-4*
- **❓ Assumed** (source search): the CLI terminal rule classes each case
  as intended (captured output and pipes not chosen, a person at a terminal
  chosen, an automation-driven terminal chosen unless it passes
  `--not-chosen`). Untested until the Test Plan pins it.
  *Source: 271-research-5*

### Critical Assumptions

- **A1:** the 5 chosen sites are the complete set of reads a person or agent
  chooses. Verified by source census (209-research-13); the 8 unclear sites
  are classed in Technical Design.
- **A2:** undercounting is the safe direction for graduation (a row that
  graduates late costs nothing; a row graduated on automated reads pollutes
  T3). Inferred, not read.

## Proposed Solution

### Approach

Keep `access_count` as it is and add a second counter, `chosen_count` with
`chosen_at`, that counts only reads a person or agent chose. A read is
counted as chosen only when the request says so. Graduation (RDR-209
Phases 1 and 2) reads the new counter. The new counter starts at zero on
every row when the engine deploys, so that moment is the baseline; after an
interval Sam names, a re-census of `chosen_count` sets the threshold.

### Technical Design

1. **Schema:** one Liquibase changeset adds `chosen_count INTEGER NOT NULL
   DEFAULT 0` and `chosen_at TIMESTAMPTZ` to `nexus.memory`. On PostgreSQL 11
   and later, adding a column with a constant default writes no rows, so the
   upgrade rewrites no user data at boot.
2. **Engine:** `/get` (by id and by title), `/resolve` and `/search` accept
   `chosen=true`. Default `false`. `trackAccess` and `batchTrackAccess` take
   a `chosen` argument, threaded through `findById`, `findByTitle`,
   `resolveTitle`, `search` and `MemorySearchPage.run`; when it is true the
   one UPDATE they already run also increments `chosen_count` and sets
   `chosen_at`. A read the board credential (`/get` by title only) or
   `access=silent` keeps from counting is never counted as chosen. Paged
   `/search` counts as chosen only the rows on the page; unpaged `/search`
   with `chosen=true` is refused with 400, because it would mark every match.
   Import reads and writes both new columns as it does `access_count`, and
   rows returned by `/all` and `/list` carry them.
3. **Client:** every `HttpMemoryStore` read takes `chosen: bool = False`.
   The engine lists a new `/version` flag, `memory_chosen_supported`, and the
   memory client sends `chosen` only when the flag is present, so a new
   client against an old engine never sends it. This is the first memory
   route behind a `/version` flag; the mechanism is the one the catalog
   by-author read uses (271-research-2).
4. **Chosen sites:** MCP `memory_get` and `memory_search` (`mcp/core.py`)
   pass `chosen=True`.
5. **CLI:** `nx memory get` and `nx memory search` pass `chosen=True` when
   standard input and standard output are both a terminal, which is a person
   typing. `--chosen` and `--not-chosen` override. A script that shells out
   captures output, so it is not chosen without any flag. A lint lists every
   subprocess call to `nx memory get|search` and fails one that passes
   `--chosen`.
6. **`nx memory search` pages** before counting chosen rows, so it counts
   what it prints.
7. **Unclear sites** (Lua `memory.get`, `nx brief me`, `nx ask show`,
   promote, the delete pre-reads, `memory_consolidate`): not chosen.
8. **Small fixes found by the census:** `/resolve` accepts `access=silent`
   as `/search` does (behind the same `/version` flag), and the read-back
   after `memory_put` uses it, so the read-back counts neither (it counts its
   own row today, `mcp/core.py:7944`); and the continuation command's project-memory
   block reads with a real title (`commands/command_context.py:891` passes an
   empty one, the CLI refuses it, and the block always prints nothing).

### Existing Infrastructure Audit

`access_count`, `trackAccess` and `batchTrackAccess`, the capability check
pattern and the export/import column copy exist; this design adds two
columns and one parameter beside them.

### Decision Rationale

Chosen counting is opt-in, so it fails safe: a missed chosen site
undercounts, which only delays a graduation. Today's counter keeps every
current reader's meaning, so nothing that reads it changes behaviour (Sam,
2026-12-19, board ask `rdr271-second-counter`, option 2).

## Alternatives Considered

### Alternative 1: One counter, made opt-in

Make `access_count` itself count only chosen reads.
**Pros:** no schema change; one counter.
**Cons:** rows only automation reads (board entries, asks, RDR records)
would look idle to `flag-stale` and the cold report and lose the RDR-057 TTL
extension; `/get` and `/resolve` change their default, which is not
additive.
**Rejection reason:** Sam chose two counters (2026-12-19) because of these
trade-offs.

### Alternative 2: Silence automation in today's counter (opt-out)

**Pros:** no schema change.
**Cons:** 39 automated sites to find and keep finding; each new hook or
script pollutes the signal until someone notices.
**Rejection reason:** fails open.

### Briefly Rejected

- Classifying reads by client version or user agent: the hooks send no
  client version and every caller shares one client.

## Trade-offs

### Consequences

- An old client against the new engine never marks a read chosen, so it
  undercounts heat. A new client against an old engine does not send the
  parameter.
- Two counters to explain: `access_count` means received by any caller,
  `chosen_count` means chosen by a person or agent.
- An engine release with a schema changeset.

### Risks and Mitigations

- **A chosen site is missed:** it undercounts. A census test lists every
  call to the read methods with its `chosen` value.
- **A script marks its reads chosen:** the subprocess lint fails it.
- **A terminal session run by automation** (for example a tmux pane driven
  by a script) looks like a person: it passes `--not-chosen`; the lint lists
  the known callers.
- **A person who pipes output** (`nx memory get ... | less`) is not counted
  as chosen. This undercounts, the safe direction; `--chosen` covers it.

### Failure Modes

- The engine refuses a `chosen` value other than `true` or `false` with 400.

## Implementation Plan

### Prerequisites

None. Sam chose two counters (2026-12-19).

### Minimum Viable Validation

On a local engine: a hook-path read and an MCP `memory_get` of one row; the
row's `access_count` rises by two and its `chosen_count` by one.

### Phase 1: Code Implementation

#### Step 1: Schema changeset and engine parameter

The changeset, `chosen=true` on `/get`, `/resolve` and `/search`, the
export/import columns, the capability flag; Java tests for each route.

#### Step 2: Client parameter, chosen sites, CLI terminal rule

With the census test and the subprocess lint; the two small fixes.

#### Step 3: Wire-contract ledger entry

`[additive]`.

### Phase 2: Operational Activation

#### Activation Step 1: Engine deploy as the baseline

Record the deploy time on the bead; `chosen_count` is zero on every row at
that moment, so no listing is needed.

#### Activation Step 2: Re-census and threshold

After the interval Sam names, read the `chosen_count` buckets with the
research-1 queries; Sam picks the threshold for RDR-209 Phase 1.

### Day 2 Operations

The census test and the subprocess lint run in the lint bucket.

### New Dependencies

None.

## Test Plan

- Engine: each route counts chosen only with `chosen=true`; `access_count`
  counts as today; a silent or board-credential read counts neither; bad
  values 400; unpaged `/search` with `chosen=true` is 400; a paged search
  marks only the page's rows chosen; `/resolve` with `access=silent` counts
  neither; import round-trips both columns and `/all` returns them;
  `/version` lists `memory_chosen_supported`.
- Exact lists updated with the change: `MemorySchemaLiquibaseTest`
  `EXPECTED_COLUMNS` and `MemoryWriterCensusTest`; the DDL fan-in reports
  the two new statements (no ceiling edit below Sam's alarm line).
- Client: each read method omits the parameter by default and against an
  engine whose `/version` lacks the flag.
- The two census fixes: the `memory_put` read-back leaves both counters
  unchanged; the continuation command's project-memory block prints the
  row it names.
- MCP chosen sites count once per read; the CLI counts chosen at a terminal
  and not when its output is captured; the overrides work.
- Subprocess lint fails a shell-out that passes `--chosen`.
- Upgrade: the changeset writes no rows (the RDR-209-era boot-write gate).

## Validation

### Testing Strategy

Real engine for the counter rows; no mocks of the counter.

### Performance Expectations

One more column write on chosen reads only; no new reads.

## Finalization Gate

### Contradiction Check

The draft's first version said the chosen count rides "the same update"
as `access_count`, cited 209-research-5 for capability gating, and called
the `memory_put` read-back "silent" while leaving it a counting read.
Research 271-1, 271-2 and 271-4 refuted each; Technical Design 2, 3 and 8
now say the widened `trackAccess`, the `/version` flag and `/resolve`
`access=silent`. No other section restates those mechanisms.

### Assumption Verification

A1 (the chosen sites are complete) rests on the census in
209-research-13, re-read in 271-research-1 and 271-research-4: five engine
reads, five route branches, and every client and caller site, the 8
unclear ones included. A2 (undercounting is safe) is inferred, not read.
The CLI terminal rule is the one open assumption (271-research-5,
assumed); the Test Plan pins each case before the rule ships.

#### API Verification

Every route, method and line named in Technical Design was read on
origin/develop 3dece3666d (271-research-1 to 271-research-4). The
`/version` flag mechanism is the one `catalog/engine_reads/by_author.py`
uses. The PostgreSQL 17 floor makes `ADD COLUMN ... DEFAULT 0` a catalog-only
change (271-research-3).

### Scope Verification

In scope: the two columns, the `chosen` parameter on `/get`, `/resolve`
and `/search`, `access=silent` on `/resolve`, the `/version` flag, the
client parameter, the two MCP and two CLI chosen sites, paging
`nx memory search`, and the two census bugs. Out of scope: RDR-209
Phases 1 and 2 themselves (graduation and the TTL rule), which wait for
the re-census this RDR makes possible, and any further cloud read, which
needs a window from Sam.

### Cross-Cutting Concerns

- Upgrade: the changeset writes no rows, so Sam's no-boot-time-data-move
  rule holds; the DDL count rises by two and only reports.
- Version skew: old clients never send `chosen` (undercount); new clients
  send it only to an engine with the flag.
- Wire contract: additive ledger entry.
- Release: an engine release with a schema changeset, cut by Sam under the
  engine-release skill, then a client release.
- Privacy and tenancy: the counters sit on the tenant's own rows; no new
  read crosses tenants.

### Proportionality

Two columns, one boolean parameter on three routes, one flag, and four
caller changes, against a signal Sam called important that the current
counter cannot give. The alternatives were cheaper in schema but either
changed the meaning every current reader depends on or failed open.

## References

- T2 `nexus_rdr/209-research-12`, `nexus_rdr/209-research-13`
- RDR-209, Phase 0b and Deferred: Phases 1 and 2

## Revision History

| Date | Change |
|---|---|
| 2026-12-19 | Created from the RDR-209 re-census and the counter census, after Sam revived Phases 1 and 2. |
| 2026-12-19 | Sam chose one counter (ask `rdr271-second-counter`, option 1), then changed to two counters the same day after reading the trade-offs; design rewritten around `chosen_count`. |
| 2026-12-19 | Research 271-1..5 (tamsin): capability gating moved to a `/version` flag; `trackAccess` widened in place; unpaged chosen search refused; `/resolve` gains `access=silent` for the `memory_put` read-back; board credential scoped to `/get` by title; exact-list tests added to the Test Plan. |

- 2026-12-19: Gate round 1 — PASSED (0 Critical, 7 Significant, 0 ship-blocker(s)); blob `f9188a3c06f1`; critique `nexus_rdr/271-gate-critique-2026-12-19-r1`.
