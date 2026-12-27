---
title: "Code Symbol Graph on the Existing Engine: Store Per-File Facts, Resolve Edges at Query Time"
id: RDR-273
type: Architecture
status: abandoned
abandoned_date: 2026-12-27
abandon_reason: >-
  Decided by Sam on the Step 2 comparison. Nothing shipped. On 15 questions about this repository, agents with grep, with Serena and with the spike graph were equally correct. The graph cost about 28% less than Serena and 24% less than plain grep, under two cents a question, which does not justify building and maintaining it. Serena covers code that is changing, because it reads the live checkout. The design was not shown to be wrong: accuracy and maintenance both held up in the spikes.
priority: medium
author:
reviewed-by:
created: 2026-12-27
accepted_date:
related_issues: [RDR-018, RDR-108, RDR-121, RDR-193, RDR-199]
---

# RDR-273: Code Symbol Graph on the Existing Engine

> Revise during planning; lock at implementation.
> If wrong, abandon code and iterate RDR.

## Outcome

**Abandoned on 2026-12-27. Serena stays the tool for symbol questions,
including on code that is being edited.** Nothing was built.

We ran both Phase 1 steps before acceptance. The graph worked, and it did not
help enough to be worth owning.

| Ten harder questions, two runs each | Exactly right | Cost each | Tokens |
| --- | --- | --- | --- |
| grep | 18 of 20 | $0.073 | 61k |
| Serena | 18 of 20 | $0.077 | 111k |
| Graph | 18 of 20 | $0.055 | 43k |

- All three were equally correct, so the graph adds no accuracy.
- It was cheaper, by about two cents a question. Against that stand new tables,
  engine routes, an extractor per language and an audit to keep it honest.
- Serena reads the live checkout, so the maintenance problem in Gaps 2 and 3
  does not arise. It serves one checkout at a time.
- The comparison used committed code only. Serena on edited code is a judgement
  from how it works and was not measured here.

The questions were easy enough that every tool scored near 100%. Reopen the idea
in a new RDR if agents are seen failing questions that grep and Serena cannot
answer, or if a graph joined to our design records gets a real consumer. Per-file
facts with a query-time overlay is the design to start from. Full results and
limits are in the [evidence record](evidence/rdr-273/README.md).

The rest of this record is the design as it stood.

## Problem Statement

A coding agent spends much of its budget finding code: search, open a file,
search again. Questions such as "what calls this?" and "what breaks if I change
it?" need several rounds, because the answer is a chain of relationships and
text search returns only lines.

A *symbol graph* answers them directly. Its nodes are *symbols* (functions,
classes, methods) and its edges are relationships such as "calls" and
"inherits from". Google's [SpannerCG](https://cloud.google.com/blog/products/databases/cut-ai-coding-agent-token-costs-with-code-graphs-on-spanner)
prompted this record. It claims up to 50% fewer tokens, from internal tests
whose per-repository figures it does not publish.

The hard part is keeping such a graph right while the code changes under it. A
wrong graph is worse than none, because an agent trusts it and stops looking.

**Scope.** One developer, possibly with several agent sessions and worktrees
(extra checkouts of one repository), on the engine (the Java service that owns
our PostgreSQL database) and parsers nexus already ships. No CodeGraph, no
Spanner, no new service and no new dependency.

### Enumerated gaps to close

#### Gap 1: Nexus holds no relationships between symbols

Code indexing uses tree-sitter (a parser library that covers many languages) to
cut files into chunks and label each with its class and method. The calls and
imports it passes over are discarded. Catalog links connect whole documents.
Serena (the language-server tool our `sn` plugin ships) finds references live,
within one checkout, and stores nothing that can be joined to our design records.

#### Gap 2: A stored graph goes stale in files nobody touched

If `a.py` calls `f` in `b.py`, moving `f` changes an edge that belongs to
`a.py`, and `a.py` is not in the commit. An index that updates only the changed
files keeps the old edge and reports no error.

#### Gap 3: The index does not describe the code the agent is editing

Our post-commit hook indexes the primary checkout and deliberately skips linked
worktrees, yet `AGENTS.md` requires every session to work in its own worktree.
So the one shared index is always some other version of the code than the one
being edited. Nothing in an answer says so.

#### Gap 4: Name matching alone gives wrong callers

For `x.close()`, a parser sees the name `close` but not what `x` is. Listing
every `close` in the repository as a possible target buries the real answer.

## Relationship to Prior RDRs

Searched `docs/rdr/` for call graph, code graph, symbol, Serena, tree-sitter,
incremental, stale and worktree. No earlier record proposes a symbol graph.

| Prior RDR | Relationship | What it means for this one |
| --- | --- | --- |
| [RDR-199](rdr-199-indexing-lifecycle-ref-identity.md) (deferred) | Adjacent | It found that the corpus cannot name the source revision it came from. It was deferred because provenance had no consumer. This graph is one, for symbols only. RDR-199 stays deferred and the search corpus is unchanged. |
| [RDR-018](rdr-018-replace-serve-with-git-hooks.md) (closed) | Precedent | It deleted a polling daemon in favour of git hooks. That rationale still holds, so this design adds no file watcher. |
| [RDR-108](rdr-108-graph-identity-normalization.md) (closed) | Precedent | Content-addressed chunks plus a manifest (a list of which chunks make up a document). This design applies the same split to symbols. |
| [RDR-193](rdr-193-server-side-catalog-reconciliation-and-taxonomy-compute.md) (closed) | Precedent | It moved index-time comparison to the engine and recorded the `--since-head` rules reused here. |
| [RDR-121](rdr-121-hook-enforced-tool-routing.md) (closed) | Adjacent | It steers symbol searches to Serena. Any change to that routing waits for the usefulness result below. |
| [RDR-073](rdr-073-temporal-entity-knowledge-graph.md) (deferred) | Adjacent | Facts about systems and decisions, entered by people and agents. No overlap in data. |

## Context

### Background

`nx index repo --since-head` already asks git which files differ from the last
indexed commit, uncommitted edits included, and handles renames, deletions and
an unusable base (`_git_changed_since`, `src/nexus/indexer.py`). A hook run that
finds an indexer already running exits, and a later run covers the gap. Between
those two runs the index is behind.

`scripts/select_affected_tests.py` already builds an import graph of this
repository, cached per file, to choose which tests to run. It is evidence that
the need is real and that per-file extraction works here.

### Technical Environment

Python client, Java engine, PostgreSQL 17 moving to 19 (RDR-272). New tables go
through Liquibase, the engine's schema migration tool. The pinned
`tree-sitter-language-pack` parses both of our main languages.

## Research Findings

### Investigation

We wrote a small extractor and tested it on this repository's own `src/` tree
and recent commits. Scripts, full tables and limits are in the
[evidence record](evidence/rdr-273/README.md). We read the SpannerCG source for
its schema and tool shape and did not run it or CodeGraph, from which it derives.

#### Dependency Source Verification

| Dependency | Source Searched? | Key Findings |
| --- | --- | --- |
| `tree-sitter-language-pack` (pinned) | Spike | Parsed every Python file in `src/` and Java file in `service/src/main` without error |
| PostgreSQL | Spike on 16 | Recursive queries over plain tables were enough. No graph extension or property-graph syntax needed |
| SpannerCG | Yes | Tables for nodes, edges and unresolved references. It stores resolved edges, and carries code to rebind and clean up edges that arrive from other files |

### Key Discoveries

- **Verified.** Facts read from one file at a time are enough to find the
  target of most calls that stay inside the repository and can be resolved at
  all. An unrelated resolver agreed with 149 of 150 sampled results and gave no
  answer on the other.
- **Verified.** Same-name guesses are mostly wrong. Of 100 sampled calls whose
  receiver was unknown but whose name exists in `src/`, the other resolver
  placed 69 outside the repository and only 6 inside. The other 25 had no answer.
- **Verified.** Gap 2 is real and rare. Of 104 commits, 3 changed a resolved
  edge in an untouched file. If same-name guesses were stored too, it would be
  19 commits and as many as 100 files. A fault that shows in 3% of commits is
  the kind that ships unnoticed.
- **Verified.** Finding edges at query time is cheap at our size: a few
  milliseconds for direct or three-hop callers.
- **Verified.** One indexed version plus a list of differing files gave exactly
  the edges a full rebuild gave: 994 queries, 20 commits, no edge missing and
  none extra. The rebuild uses the same extractor, so this proves the
  maintenance and says nothing about extraction.
- **Documented.** Third-party tests of CodeGraph report mixed savings. We saw
  only search summaries of them. No saving is assumed here.

The commits cover two and a half days, because the clone was shallow. The
accuracy samples are small and Python only.

### Critical Assumptions

- [x] A1: Snapshot plus overlay equals a rebuild — **Status**: Verified for
  Python call edges — **Method**: Spike
- [x] A2: Query-time resolution is fast enough at single-developer size —
  **Status**: Verified for `src/` without HTTP or tenant checks —
  **Method**: Spike
- [x] A3: Java resolves well enough from per-file facts. Java has overloads
  (several methods with one name), same-package names with no import, and
  chained calls — **Status**: Verified on `service/src/main`: none of 25,380
  checked edges wrong, 94.8% of in-repository calls found — **Method**: Spike
- [ ] A4: An agent answers real questions better or cheaper with this than with
  Serena and grep — **Status**: Not better. Equally correct and somewhat
  cheaper, which was judged not enough — **Method**: Spike
- [ ] A5: A tree-sitter extractor matches the `ast` one used in the spike and
  still gives useful facts for a half-edited file — **Status**: Unverified
  (definition counts match) — **Method**: Spike
- [ ] A6: Size and speed hold with `tests/` included, which is several times
  larger than `src/` — **Status**: Unverified — **Method**: Spike

## Proposed Solution

### Approach

**Store only what one file can tell us. Work out the edges when asked.**

A *fact* is something read from a single file: "this file defines `Store.put`",
"it imports `f` from `b`", "line 40 calls `b.f`". A fact depends on nothing
outside its file, so a change elsewhere cannot make it false. An edge is the
match between one file's call and another file's definition. We compute that
match in the query and never store it, so there is no stored edge to go stale.
This closes Gap 2 by construction, without an invalidation step that must be
correct.

Three layers follow:

1. **Facts**, stored once per version of a file and never edited.
2. **A snapshot**: for one repository, the list of file versions that make up
   the indexed commit, with that commit's id.
3. **An overlay**: for one query, the files in the caller's checkout that
   differ from the snapshot.

```text
visible files = snapshot - (changed or deleted paths) + caller's versions
answer        = match calls to definitions among the visible files
```

A worktree, a branch, an uncommitted edit and a late hook run are now the same
case: a longer or shorter overlay. No session can disturb another's answers.

### Technical Design

**Fact identity.** Tenant, repository owner, path, SHA-256 of the content, and
extractor version. The path is included because a Python module's name comes
from it, so a renamed file is extracted again.

**Facts kept per file**

| Kind | Content |
| --- | --- |
| Symbol | Qualified name, kind, start and end line, signature |
| Import | Local name, source module, source name |
| Base | Class, and the base class as written |
| Reference | Enclosing symbol, name, line, kind, and a target key when the file determines one |

The *target key* is the module and qualified name a call points at, worked out
inside the file from its imports, its own scopes, `self`, and declared or
constructed types. It may name something that does not exist. The query decides.

**Query.** Start from the symbol asked about. Collect its other names: re-exports
through a package, and subclasses that inherit the method. Return the visible
references whose target key matches any of them. Repeat for further hops, within
a fixed depth and row limit. If a limit is hit, the answer says so.

**Three outcomes, never blended (Gap 4)**

| Outcome | Shown as |
| --- | --- |
| Target key matches a definition | An edge |
| Receiver unknown, name matches | A count: "14 calls to `close` could not be resolved", with a way to list them |
| Target outside the repository | Omitted |

An empty result therefore reads "no resolved callers, 14 unresolved", never
"nothing calls this".

#### Dynamic maintenance

| Event | What happens |
| --- | --- |
| Edit, not committed | The client sees the file differs from the snapshot, extracts it and adds it to the overlay |
| Commit, merge or rebase in the primary checkout | The existing hook extracts the changed files and moves the snapshot |
| Work in a linked worktree, or a branch switch | Overlay only. The snapshot does not move |
| File deleted | Listed as deleted in the overlay, then absent from the next snapshot |
| File renamed | One deletion and one addition |
| Snapshot commit missing after a history rewrite | Compare content hashes for the whole tree. Slower, and still correct |
| Extractor upgraded | A new version means new facts. The old snapshot serves until a full pass finishes |
| File cannot be parsed | The answer names the file as missing or partial |
| Two index runs at once | The existing repository lock. The snapshot update also states which generation it replaces and is refused if that has moved |

- **Moving the snapshot.** Facts are written first and are invisible. The path
  list, commit id and generation then change in one transaction. A crash before
  that leaves unused facts and a correct old snapshot.
- **Building the overlay.** `_git_changed_since` gives the delta against the
  snapshot commit and `git status` adds untracked files. Content hashes confirm
  it. The client sends facts only for versions the engine lacks, then the query
  carries paths and hashes.
- **Provenance.** Every answer states the snapshot commit and how many overlay
  files it used. If the client cannot build the overlay, the answer says it
  describes the snapshot only.
- **No watcher.** Freshness is checked when a question is asked, which is the
  only time it matters. This keeps RDR-018's decision.
- **Cleanup.** A fact version in no snapshot, and unused for a grace period, is
  deleted. Extraction can always recreate it.
- **Audit.** `nx doctor` extracts a sample of files and compares the result with
  the stored facts, and compares the snapshot with git. This catches extractor
  and storage faults, which the design does not rule out.

**Interfaces**

One MCP tool, so agents carry one more description and no more. The name is
provisional.

```text
code_graph(symbol, direction = "callers" | "callees", depth = 1, repo = "")
  -> edges with file and line, unresolved count, linked RDRs,
     snapshot commit, overlay size, truncated flag
```

An unknown symbol returns close matches. An ambiguous one lists its candidates
and picks none. Linked RDRs come from existing `implements` links on the files.
This is the part Serena and SpannerCG do not offer: the callers of a function
together with the decisions behind it.

### Existing Infrastructure Audit

| Proposed Component | Existing Module | Decision |
| --- | --- | --- |
| Extractor | `src/nexus/code_indexer.py`, `languages.py` | Extend: same parser and file. New logic goes in its own module, since the indexer files are near or over the size cap |
| Change detection | `_git_changed_since` in `src/nexus/indexer.py` | Reuse |
| Trigger and lock | `nx hooks`, the repository lock | Reuse unchanged |
| Repository identity | `src/nexus/repo_identity.py` | Reuse: worktrees already share one identity |
| Edge storage | `nexus.catalog_links` | Not used: it links documents, and per-call rows would swamp it |
| File selection and sensitivity rules | `nx index repo` | Reuse: a file that is not indexed yields no facts, in the overlay too |
| Live navigation and edits | Serena | Keep |
| Test selection | `scripts/select_affected_tests.py` | Leave alone. It must run without an engine |

### Decision Rationale

Storing resolved edges is the usual design, and it makes correctness depend on
finding every edge a change affects. Our replay shows how seldom that matters
and so how easily a mistake would hide. At this size the query does the matching
in milliseconds, so stored edges would buy nothing we need. The same choice
makes worktrees and dirty files work without a second mechanism.

## Alternatives Considered

### Alternative 1: Store resolved edges and invalidate them

**Description**: Keep an edge table. On each change, find and rebuild the
affected edges, including those in untouched files.

**Pros**:

- Faster reads on very large repositories.
- Simple queries.

**Cons**:

- A missed invalidation is silent.
- Each worktree and dirty checkout needs its own edge set.

**Reason for rejection**: It solves a scale problem we do not have and creates
the maintenance problem we do. It can return later as a cache over the facts,
tested against them.

### Alternative 2: Improve use of Serena and store nothing

**Description**: Rely on language servers, which resolve types properly.

**Pros**:

- Already shipped and always current.
- Better at types than any per-file extractor.

**Cons**:

- One checkout per server, and a running language server per language.
- Multi-hop questions take one call per hop.
- No join to our design records.

**Outcome**: Chosen. It was the baseline this design had to beat in Step 2.

### Alternative 3: Rebuild everything on each change

**Description**: Extract the whole tree on every commit.

**Pros**:

- Nothing to invalidate.

**Cons**:

- Still wrong for worktrees and uncommitted edits.

**Reason for rejection**: It fixes Gap 2 and leaves Gap 3.

### Briefly Rejected

- **CodeGraph or SpannerCG**: adds a second store and runtime beside our engine.
- **SCIP** (index files written by compilers): exact, but needs a successful
  build for every version, so it cannot describe a half-finished edit. Could
  later add facts at the snapshot.
- **A file watcher**: an always-on process, removed once already in RDR-018.
- **Embedding or model-inferred edges**: guesses, which Gap 4 rules out.

## Trade-offs

### Consequences

- Worktrees and uncommitted edits are answered correctly with no extra indexing.
- Each query does more work than a lookup in an edge table.
- Every query needs a client that can see the checkout. Without one, the answer
  covers the snapshot only.
- Calls through `getattr`, registries, decorators that register handlers, and
  HTTP from the Python client to the Java engine are not edges. The last matters
  here and is left for later work.
- In cloud mode, symbol names and signatures from uncommitted files reach the
  managed engine when a query is made.

### Risks and Mitigations

- **Risk**: Agents read "no callers" as "safe to delete".
  **Mitigation**: The unresolved count is part of the answer and cannot be
  switched off. The tool description says dynamic calls are not covered.
- **Risk**: Java resolution is poor.
  **Mitigation**: Step 1 measures it before any schema is written. A language
  that misses the bar is not offered.
- **Risk**: The graph is correct and nobody uses it.
  **Mitigation**: Step 2 comes before engine work and can end the RDR.
- **Risk**: A long-lived branch makes a large overlay.
  **Mitigation**: Unchanged versions are already stored, so only the path list
  grows. Step 3 sets a limit, above which the tool says to index.

### Failure Modes

| Failure | Visible? | Recovery |
| --- | --- | --- |
| Hook did not run | Yes: older snapshot commit, larger overlay, correct answer | Next index run |
| Engine unreachable | Yes: error | Use Serena or grep |
| Overlay could not be built | Yes: answer marked snapshot only | Fix the git error it names |
| Extractor records a wrong target | No | `nx doctor` finds stored facts that differ from a new extraction, but not a rule that is itself wrong. The accuracy test in the Test Plan covers that |

## Implementation Plan

### Prerequisites

- [ ] A3 to A6 verified by Steps 1 and 2
- [ ] Sam accepts the usefulness result

### Minimum Viable Validation

In a linked worktree with one uncommitted edit that moves a function, ask for
its callers. The answer must match a from-scratch extraction of that worktree,
name the snapshot commit, and leave the primary checkout's answers unchanged.

### Phase 1: Decide

#### Step 1: Accuracy on Java and with tree-sitter

Extend the spike to Java and to tree-sitter for both languages, with `tests/`
included. Compare samples with an independent resolver for each language. Proposed
bar: at least 95% agreement where that resolver has an answer.

#### Step 2: Usefulness against what we have

Write 15 real questions about nexus with known answers, fixed before any run: 5
single-hop, 5 multi-hop, 5 "what would this change affect". Run each with grep,
with Serena, and with the spike database behind a thin tool. Record correctness,
tokens, cost and tool calls.

**Stop rule.** Abandon the RDR if the graph does not beat Serena on correctness,
or match it at clearly lower cost, on the ten questions that need more than one
hop. Sam reads the table and decides.

### Phase 2: Build

#### Step 3: Facts and snapshot

Liquibase tables with the tenant isolation other tables have, engine routes to
write facts and move the snapshot, and extraction inside `nx index repo`. Pick
the overlay limit from the Step 1 measurements.

#### Step 4: Query and overlay

The engine query, the client's overlay and the MCP tool, for callers and callees.

#### Step 5: Upkeep

Cleanup, the `nx doctor` audit, and an extractor upgrade under load. If Step 2
supports it, revisit RDR-121's routing.

### Day 2 Operations

| Resource | List | Info | Delete | Verify | Backup |
| --- | --- | --- | --- | --- | --- |
| Facts | N/A: internal | `nx doctor` | Cleanup, and with the repository | `nx doctor` audit | N/A: rebuilt from source |
| Snapshot | `nx doctor` | Commit and generation | With the repository | Compared with git | N/A: rebuilt from source |

### New Dependencies

None. `jedi` was used once to check the spike and is not proposed.

## Test Plan

- **Scenario**: Replay real commits, comparing overlay answers with a fresh
  rebuild — **Verify**: identical edges, and the test fails if it compared none
- **Scenario**: Move, rename and delete a function whose callers are in
  untouched files — **Verify**: no old edge remains and the new ones appear
- **Scenario**: Two worktrees with conflicting edits query together —
  **Verify**: each sees its own version
- **Scenario**: Stop the index run after facts are written and before the
  snapshot moves — **Verify**: old answers stay correct and a second run finishes
- **Scenario**: Two runs try to move the snapshot from the same generation —
  **Verify**: one is refused and changes nothing
- **Scenario**: Rewrite history so the snapshot commit is gone — **Verify**: the
  fallback gives the same answer as a rebuild
- **Scenario**: Query with a file that has a syntax error — **Verify**: the
  answer names the file
- **Scenario**: Call a common method on an unknown receiver — **Verify**: it is
  counted as unresolved and never shown as an edge
- **Scenario**: Query as another tenant — **Verify**: no facts returned
- **Scenario**: Compare a fixed sample of edges with recorded answers from an
  independent resolver — **Verify**: agreement stays above the Step 1 bar

## Validation

### Testing Strategy

1. **Scenario**: The Minimum Viable Validation, against a real engine and real
   git worktrees.
   **Expected**: As stated there.
2. **Scenario**: The commit replay, in Python and Java.
   **Expected**: No missing and no extra edges.

### Performance Expectations

The spike's query times justify query-time resolution over stored edges. They
exclude HTTP and tenant checks. Step 4 measures the whole call, and no target is
set before that.

## Finalization Gate

Not run. The RDR was abandoned on the Step 2 result. A5 and A6 stay open.

## References

- [Evidence record](evidence/rdr-273/README.md)
- [Google Cloud post on SpannerCG](https://cloud.google.com/blog/products/databases/cut-ai-coding-agent-token-costs-with-code-graphs-on-spanner)
  and [its source](https://github.com/cloudspannerecosystem/spannercg)
- [Repository indexing](../repo-indexing.md) and [worktree rules](../agents/worktrees.md)

## Revision History

- 2026-12-27: Draft.
- 2026-12-27: Steps 1 and 2 run. Abandoned in favour of Serena.
