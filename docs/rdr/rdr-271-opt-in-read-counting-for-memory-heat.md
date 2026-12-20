---
title: "Opt-in Read Counting for Memory Heat"
id: RDR-271
type: Feature
status: accepted
accepted_date: 2026-12-19
priority: high
author: colophon
reviewed-by: self
created: 2026-12-19
related_issues: ["nexus-1gdv0.4", "nexus-1gdv0.3"]
---

# RDR-271: Opt-in Read Counting for Memory Heat

## Problem Statement

RDR-209 planned to move memory notes (T2 rows) that people and agents keep
using into permanent knowledge (T3), and to shorten the T2 lifetime of a
note once it has moved.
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
- **Wire contract:** the new read parameter `chosen` on `/get` and
  `/resolve` is additive; it gets a wire-contract ledger entry marked
  `[additive]`.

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
  reports below Sam's alarm line; `MemorySchemaLiquibaseTest` is an exact
  column list that must name the change.
  *Source: 271-research-3*
- **✅ Verified** (source search): MCP `memory_get` reads through
  `/resolve` and MCP `memory_search` through the paged search; `nx memory
  get` uses `/get` by id or `/resolve`, and `nx memory search` the unpaged
  search. `memory_put`'s read-back is a counting `resolve_title` of its own
  row (kept, Technical Design 7), and the continuation command asks for an
  empty title, which the CLI refuses, so its block always shows only a
  placeholder.
  The tmux board script reads each live session's entry with captured
  output on every pass; that it is the source of the board rows' counts is
  still inferred, not measured.
  *Source: 271-research-4*
- **✅ Verified** (source search): `/list` returns a summary without
  counters; the board-read guard admits only `project` and `title` on `/get`;
  the import conflict branch overwrites columns from the request, and the
  gate TTL write rewrites rows through import; no memory route reads the
  client-version header; the data-move gate does not cover `ADD COLUMN`.
  *Source: 271-research-7*
- **❓ Assumed** (source search): the CLI terminal rule classes each case
  as intended (captured output and pipes not chosen, a person at a terminal
  chosen, an automation-driven terminal chosen unless it passes
  `--not-chosen`). Untested until the Test Plan pins it.
  *Source: 271-research-5*
- **✅ Verified** (spike): on a Codex host, a tool call runs without a
  terminal by default, but one that asks for a terminal gets both streams
  as terminals; its shell carries `CODEX_TOOL_CALL_ID`, which a person's
  terminal does not.
  *Source: 271-research-8*

### Critical Assumptions

- **A1:** a chosen read is a single note a person or an agent asked for by
  id or title. Agents choose through MCP `memory_get`; a person chooses
  through MCP or `nx memory get` at a terminal. Agent CLI reads run with
  captured output and are not counted unless they pass `--chosen`
  (271-research-6). Search results are not chosen reads. The 8 unclear
  sites are classed in Technical Design (209-research-13, 271-research-1).
- **A2:** undercounting is the safe direction for graduation (a row that
  graduates late costs nothing; a row graduated on automated reads pollutes
  T3). Inferred, not read.

## Proposed Solution

### Approach

Keep `access_count` as it is and add a second counter, `chosen_count` with
`chosen_at`, that counts only single notes a person or agent asked for. A
read is counted as chosen only when the request says so. Graduation
(RDR-209 Phases 1 and 2) reads the new counter. The counter starts at zero
on every row when the engine deploys, but nothing raises it until clients
that send `chosen` are installed, so the baseline is the day the last
client surface is confirmed on the new version; after an interval Sam
names from that day, a re-census of `chosen_count` sets the threshold.

### Technical Design

1. **Schema:** one Liquibase changeset adds `chosen_count INTEGER NOT NULL
   DEFAULT 0` and `chosen_at TIMESTAMPTZ` to `nexus.memory`. On PostgreSQL 11
   and later, adding a column with a constant default writes no rows, so the
   upgrade rewrites no user data at boot (the engine requires 17,
   271-research-3).
2. **Engine:** `/get` (by id and by title) and `/resolve` accept the query
   parameter `chosen=true`. Default `false`. `trackAccess` takes a `chosen`
   argument, threaded through `findById`, `findByTitle` and `resolveTitle`;
   when it is true the one UPDATE it already runs also increments
   `chosen_count` and sets `chosen_at`. A read the board credential keeps
   from counting (`/get` by title only) is never counted as chosen.
   `/search` takes no `chosen`: a search hit reflects a chosen query, not a
   chosen note. Import reads and writes both new columns as it does
   `access_count`, and rows returned by `/all` carry them (`/list` returns a
   summary without counters and stays so). A board-read credential that
   sends `chosen` is refused 403 by its parameter allowlist
   (`BoardReadGuard`), which stays as it is: the board reads it serves are
   automation.
3. **Client:** `HttpMemoryStore.get` and `resolve_title`, and the facade's
   two passthroughs, take `chosen: bool = False` and send it only when true.
   No capability check: an engine older than the parameter reads only `id`,
   `project` and `title` and ignores it, the convention the memory client
   already follows for `limit` and `title_kinds` (271-research-6). The
   client import parameters and `_normalize` carry the two new columns
   beside `access_count` and `last_accessed`, and the gate TTL write
   (`memory_curate/gate_ttl.py` `write_ttl`, which rewrites rows through
   import) does not send them: the engine keeps the stored pair when an
   import omits `chosen_count`, so a TTL write leaves `chosen_count` and
   `chosen_at` as they were and does not undo a chosen read that lands
   between its read and its import. `KEPT_FIELDS` lists the pair, and the
   read-back accepts a pair that rose and reports one that fell
   (271-research-7).
4. **Chosen sites:** MCP `memory_get` (`mcp/core.py`) passes `chosen=True`.
5. **CLI:** `nx memory get` passes `chosen=True` when standard input and
   standard output are both a terminal, which is a person typing, and
   `CODEX_TOOL_CALL_ID` is unset. A stream that is missing or closed is
   not a terminal. `--chosen` and `--not-chosen` override, and giving both
   is a usage error. An agent or hook runs the CLI
   with captured output, so its reads are not chosen without `--chosen`;
   skills keep their CLI reads uncounted. A Codex tool call can ask for a
   terminal, and then both streams are one; its shell carries
   `CODEX_TOOL_CALL_ID`, which a person's terminal does not
   (271-research-8). `nx memory search` is unchanged.
6. **Unclear sites** (Lua `memory.get`, `nx brief me`, `nx ask show`,
   promote, the delete pre-reads, `memory_consolidate`): not chosen.
7. **Small fix found by the census:** the continuation command's
   project-memory block, documented as listing the `<repo>_active` titles,
   lists them with `nx memory list --project <repo>_active`
   (`commands/command_context.py:891` asks `nx memory get --title ""`, which
   the CLI refuses, so the block always shows only its placeholder). The
   `memory_put` read-back stays as it is: it sends no `chosen`, and
   silencing it would shorten RDR-057 expiry for every MCP-written row that
   has a TTL (271-research-7).

### Existing Infrastructure Audit

`access_count`, `trackAccess`, the board-credential suppression and the
import column copy exist; this design adds two columns and one query
parameter beside them, and no new route or capability flag.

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
  undercounts heat until it is upgraded. A new client against an old engine
  sends `chosen`, which the old engine ignores.
- Two counters to explain: `access_count` means received by any caller,
  `chosen_count` means a single note a person or agent asked for.
- Search results never count as chosen; agent CLI reads count only with
  `--chosen`.
- An engine release with a schema changeset, then a client release.

### Risks and Mitigations

- **A chosen site is missed:** it undercounts, which only delays a
  graduation. Behaviour tests cover each chosen site.
- **A script run from a terminal that does not capture output** inherits
  the terminal and counts as chosen. Every in-repo caller captures output
  (271-research-6); such a script passes `--not-chosen`.
- **A terminal driven by automation** (a tmux pane fed keys) looks like a
  person and counts. Accepted as rare; it passes `--not-chosen`.
- **A person who pipes output** (`nx memory get ... | less`) is not counted
  as chosen. This undercounts, the safe direction; `--chosen` covers it.

### Failure Modes

- The engine refuses a `chosen` value other than `true` or `false` with 400.
- The chosen increment shares `trackAccess`'s UPDATE, which is best effort
  today: a failed stamp is logged and the read still answers, so a lost
  chosen increment undercounts.
- Redeploying an older engine binary does not drop the two columns; the
  older engine ignores them and ignores `chosen`, so clients keep working
  and chosen counting pauses until the newer engine returns.

## Implementation Plan

### Prerequisites

None. Sam chose two counters (2026-12-19).

### Minimum Viable Validation

On a local engine: a hook-path read and an MCP `memory_get` of one row; the
row's `access_count` rises by two and its `chosen_count` by one.

### Phase 1: Code Implementation

#### Step 1: Schema changeset and engine parameter

The changeset, `chosen=true` on `/get` and `/resolve`, the import and
`/all` columns; Java tests for each route.

#### Step 2: Client parameter, chosen sites, CLI terminal rule, continuation fix

The client parameter, import columns and gate TTL write; behaviour tests
for MCP `memory_get`, the CLI terminal rule and its overrides, and the
continuation block.

#### Step 3: Wire-contract ledger entry

`[additive]`.

### Phase 2: Operational Activation

#### Activation Step 1: Client install as the baseline

Record on the bead the engine deploy date and the date the last client
surface (the installed `nx`, the MCP servers of live sessions, the plugin)
is confirmed on the new client version, by inventory of those surfaces;
the second date is the baseline. On that date take a snapshot of
`chosen_count` per row, so the re-census reads the change since the
baseline and not reads by early clients. `min(chosen_at)` shows counting
has started. Both reads of the hosted store need a window from Sam.

#### Activation Step 2: Re-census and threshold

After the interval Sam names, read the per-row change in `chosen_count`
since the baseline snapshot in buckets (p50, p90,
p99 and the share held by the top 1% of rows, the shape of
209-research-12) with queries over `chosen_count` and `chosen_at`; Sam picks
the threshold for RDR-209 Phase 1. A cloud read needs a window from Sam.

### Day 2 Operations

None beyond the behaviour tests in the unit suite. No new lint, census or
ratchet.

### New Dependencies

None.

## Test Plan

- Engine: `/get` by id, `/get` by title and `/resolve` count chosen only with
  `chosen=true`; `access_count` counts as today; a board-credential read
  counts neither, and one that sends `chosen` is refused 403; a bad
  `chosen` value is 400; `/search` ignores `chosen`; import round-trips
  both columns and `/all` returns them.
- Exact list updated with the change: `MemorySchemaLiquibaseTest`
  `EXPECTED_COLUMNS` (`MemoryWriterCensusTest` already lists `trackAccess`);
  the DDL fan-in reports
  the two new statements (no ceiling edit below Sam's alarm line).
- Client: `get` and `resolve_title` omit the parameter by default; against
  an engine that ignores it the read answers as today.
- MCP `memory_get` counts chosen once per read; MCP `memory_search` does not.
- CLI: `nx memory get` counts chosen with both standard streams on a
  terminal (`isatty` patched, so the test runs on Windows too) and not when
  output is captured; `--chosen` and `--not-chosen` override.
- The continuation command's project-memory block lists the project's
  titles.
- A gate TTL write leaves `chosen_count` and `chosen_at` unchanged.
- `nx memory get --chosen --not-chosen` is a usage error.
- Upgrade: the changeset writes no rows, measured by the boot-write
  harness (`scripts/upgrade_boot_writes.py`); the data-move changeset gate
  does not cover `ADD COLUMN`.

## Validation

### Testing Strategy

Real engine for the counter rows; no mocks of the counter.

### Performance Expectations

One more column write on chosen reads only; no new reads.

## Finalization Gate

### Contradiction Check

Gate round 1 (critique `nexus_rdr/271-gate-critique-2026-12-19-r1`) and
its fix check (`nexus_rdr/271-fix-check-e36813ed6ecb`) changed four
mechanisms: chosen on `/get` and `/resolve` only, no capability flag, the
`memory_put` read-back unchanged, and the baseline at client install with
a snapshot. The first three are stated in Technical Design and the
baseline in Approach and Activation Step 1; the Implementation Plan and
Test Plan follow them. Research summaries keep what was found at the
time.

### Assumption Verification

A1 defines a chosen read as a single note asked for by id or title; the
census in 209-research-13, re-read in 271-research-1 and 271-research-4,
shows which reads that covers, the 8 unclear ones included. That agent
CLI reads run with captured output is shown for every in-repo caller
(271-research-6) but not for the agent host's shell, which the repo does
not contain. A2 (undercounting is safe) is inferred, not read. The CLI
terminal rule is assumed (271-research-5); the Test Plan pins each case
before the rule ships.

#### API Verification

Every route, method and line named in Technical Design was read on
origin/develop 3dece3666d (271-research-1 to 271-research-4 and
271-research-6), including the old engine's parameter reads that make the
capability check unnecessary. The PostgreSQL 17 floor makes
`ADD COLUMN ... DEFAULT 0` a catalog-only change (271-research-3).

### Scope Verification

In scope: the two columns, the `chosen` parameter on `/get` and
`/resolve`, the client parameter, the MCP and CLI chosen sites, and the
continuation block fix. Out of scope: RDR-209 Phases 1 and 2 themselves
(graduation and the TTL rule), which wait for the re-census this RDR makes
possible; any change to `access_count` or its readers; and any further
cloud read, which needs a window from Sam.

### Cross-Cutting Concerns

- Upgrade: the changeset writes no rows, so Sam's no-boot-time-data-move
  rule holds; the DDL count rises by two and only reports.
- Version skew: old clients never send `chosen` (undercount); old engines
  ignore it.
- Wire contract: additive ledger entry.
- Release: an engine release with a schema changeset, cut by Sam under the
  engine-release skill, then a client release.
- Privacy and tenancy: the counters sit on the tenant's own rows; no new
  read crosses tenants.

### Proportionality

Two columns, one boolean query parameter on two routes, and three
caller changes, against a signal Sam called important that the current counter
cannot give. The alternatives were cheaper in schema but either changed
the meaning every current reader depends on or failed open.

## References

- T2 `nexus_rdr/209-research-12`, `nexus_rdr/209-research-13`
- RDR-209, Phase 0b and Deferred: Phases 1 and 2

## Revision History

| Date | Change |
|---|---|
| 2026-12-19 | Created from the RDR-209 re-census and the counter census, after Sam revived Phases 1 and 2. |
| 2026-12-19 | Sam chose one counter (ask `rdr271-second-counter`, option 1), then changed to two counters the same day after reading the trade-offs; design rewritten around `chosen_count`. |
| 2026-12-19 | Gate round 1 fixes, Sam's choice to fix all seven findings (2026-12-19, in session; research 271-6 and 271-7): no capability flag; chosen only on `/get` and `/resolve`; `memory_put` read-back and `/search` unchanged; baseline at client install; behaviour tests in place of the lint and census; continuation block lists titles. |
| 2026-12-19 | Research 271-1..5 (tamsin): capability gating moved to a `/version` flag; `trackAccess` widened in place; unpaged chosen search refused; `/resolve` gains `access=silent` for the `memory_put` read-back; board credential scoped to `/get` by title; exact-list tests added to the Test Plan. |

- 2026-12-19: Gate round 1 — PASSED (0 Critical, 7 Significant, 0 ship-blocker(s)); blob `f9188a3c06f1`; critique `nexus_rdr/271-gate-critique-2026-12-19-r1`.
- 2026-12-19: Gate round 2 — PASSED (0 Critical, 2 Significant, 0 ship-blocker(s)); blob `c9523c40df17`; critique `nexus_rdr/271-gate-critique-2026-12-19-r2`.
- 2026-12-19: Accepted by Sam (ask `rdr271-accept`, option 1); the two round-2 findings are required items of the implementation beads.
- 2026-12-19: Technical Design 3 and 5 amended to match the reviewed code (grant 3): the gate TTL write does not send the chosen pair and relies on the engine keeping it; the CLI rule also requires `CODEX_TOOL_CALL_ID` unset (271-research-8).
