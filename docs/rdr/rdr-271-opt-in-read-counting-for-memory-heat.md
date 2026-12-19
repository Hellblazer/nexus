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

#### Gap 2: Single-row reads have no way to stay silent

Only `/v1/memory/search` accepts `access=silent`. Reads by id
(`/get`), by title (`/get`) and title resolution (`/resolve`) always count,
except title reads under the read-only board credential. Neither the CLI nor
the MCP tools expose the silent flag, so a script that shells out to
`nx memory get` cannot avoid counting.

#### Gap 3: No baseline under a meaning that graduation can use

The research-12 deltas mix readers that chose a row with automated readers,
and mix old clients (which count every search match) with new ones (which
count the page). The classes cannot be separated after the fact, so no
graduation threshold can be chosen from them.

## Relationship to Prior RDRs

- **RDR-209 (closed):** this RDR revives its deferred Phases 1 and 2 and
  changes the meaning of its Phase 0b counter from "received by a caller" to
  "chosen by a person or agent". Phase 1's criterion and mark and Phase 2's
  TTL rule keep their form; their thresholds come from the new baseline.
- **RDR-057:** its access-weighted TTL extension reads the same counter.
  Rows read only by automation lose that extension (at most the 232 rows that
  carry a TTL today; RDR-209 Gap 5 already calls the extension a defect).
- **RDR-253 / wire contract:** changing the default of `/get` and
  `/resolve` is a wire change; it gets a wire-contract ledger entry.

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

### Critical Assumptions

- **A1:** the 5 chosen sites are the complete set of reads a person or agent
  chooses. Verified by source census (209-research-13); the 8 unclear sites
  are classed in Technical Design.
- **A2:** undercounting is the safe direction for graduation (a row that
  graduates late costs nothing; a row graduated on automated reads pollutes
  T3). Inferred, not read.

## Proposed Solution

### Approach

Make counting opt-in. Every read is silent unless the caller says it was a
chosen read. Then take a new baseline at the engine deploy, re-census after
an interval, and choose the graduation threshold from that data.

### Technical Design

1. **Engine:** `/get` (by id and by title) and `/resolve` accept an
   `access` parameter, `silent` by default, `track` to count. `findById` and
   `resolveTitle` take the skip flag `findByTitle` already has. `/search`
   changes its default to silent too, so one rule covers every read route.
2. **Client:** every `HttpMemoryStore` read defaults to silent and takes
   `access="track"`.
3. **Chosen sites opt in:** MCP `memory_get` and `memory_search`
   (`mcp/core.py`), `nx memory get` by id and by title and `nx memory search`
   (`commands/memory.py`).
4. **CLI flag for scripts:** `nx memory get` and `search` count by default,
   because a typed command is a chosen read, and take `--no-track`. Every
   script that shells out passes it: the compaction checkpoint (3 sites),
   `claude-tmux-state`, `stage0_checks`. A lint lists every subprocess call
   to `nx memory get|search` and fails one without `--no-track`.
5. **`nx memory search` pages** before counting, so it counts what it prints.
6. **The read-back after `memory_put`** is silent.
7. **Unclear sites** (Lua `memory.get`, `nx brief me`, `nx ask show`,
   promote, the delete pre-reads, `memory_consolidate`): silent, except
   `nx ask show` typed by a user, which is a chosen read.

### Existing Infrastructure Audit

`access=silent` on `/search` and the board-credential skip on `/get` by
title already exist; this design generalizes them. No schema change.

### Decision Rationale

With 39 automated sites against 5 chosen ones, opt-in fails safe: a
forgotten chosen read undercounts; under opt-out a forgotten automated read
pollutes the signal again, silently.

## Alternatives Considered

### Alternative 1: Opt-out (keep counting by default, silence automation)

**Pros:** wire-compatible; old clients keep today's counts.
**Cons:** 39 sites to find and keep finding; each new hook or script
pollutes the signal until someone notices.
**Rejection reason:** fails open.

### Alternative 2: A second counter (`chosen_count`, `chosen_at`)

**Pros:** keeps today's counter as a liveness signal for idle and cold
reports.
**Cons:** a Liquibase changeset and an engine release; two counters to
explain.
**Rejection reason:** Sam chose one counter (2026-12-19, board ask
`rdr271-second-counter`, option 1). The idle and cold readers follow the new
meaning.

### Briefly Rejected

- Classifying reads by client version or user agent: the hooks send no
  client version and every caller shares one client.

## Trade-offs

### Consequences

- An old client against the new engine undercounts on `/get`; a new client
  against an old engine counts everything, as today.
- Rows only automation reads (threads, asks, RDR records, startup notes)
  stop gaining heat and lose the RDR-057 TTL extension; they show as idle to
  `flag-stale` and the cold report.

### Risks and Mitigations

- **A chosen site is missed:** it undercounts. The census lint lists every
  call to the read methods with its access value.
- **A new script shells out without `--no-track`:** the subprocess lint
  fails it.

### Failure Modes

- Engine refuses an unknown `access` value with 400, so a typo is loud.

## Implementation Plan

### Prerequisites

None. Sam chose one counter for chosen reads only (Alternative 2 rejected,
2026-12-19).

### Minimum Viable Validation

On a local engine: a hook-path read and an MCP `memory_get` of one row; the
row's `access_count` rises by one, for the MCP read only.

### Phase 1: Code Implementation

#### Step 1: Engine access parameter and silent default

`/get`, `/resolve`, `/search`; Java tests for each route and both values.

#### Step 2: Client defaults, chosen-site opt-in, CLI flag

With the subprocess lint and the census lint.

#### Step 3: Wire-contract ledger entry

Not additive: the default changes.

### Phase 2: Operational Activation

#### Activation Step 1: Baseline at the engine deploy

The research-1 queries and a per-row listing, as RDR-209 Step 5 did.

#### Activation Step 2: Re-census and threshold

After the interval Sam names, re-census against the new baseline; Sam picks
the threshold for RDR-209 Phase 1 from the bucket table.

### Day 2 Operations

The census lint runs in the lint bucket.

### New Dependencies

None.

## Test Plan

- Engine: each route counts only with `access=track`; unknown values 400.
- Client: each read method sends silent by default.
- MCP and CLI chosen sites count once per read; `--no-track` counts zero.
- Subprocess lint fails a shell-out without `--no-track`.

## Validation

### Testing Strategy

Real engine for the counter rows; no mocks of the counter.

### Performance Expectations

Fewer counter writes; no new reads.

## Finalization Gate

### Contradiction Check

To be completed at gate.

### Assumption Verification

To be completed at gate.

#### API Verification

To be completed at gate.

### Scope Verification

To be completed at gate.

### Cross-Cutting Concerns

To be completed at gate.

### Proportionality

To be completed at gate.

## References

- T2 `nexus_rdr/209-research-12`, `nexus_rdr/209-research-13`
- RDR-209, Phase 0b and Deferred: Phases 1 and 2

## Revision History

| Date | Change |
|---|---|
| 2026-12-19 | Created from the RDR-209 re-census and the counter census, after Sam revived Phases 1 and 2. |
| 2026-12-19 | Sam chose one counter (ask `rdr271-second-counter`, option 1); Alternative 2 rejected. |
