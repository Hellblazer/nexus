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
consolidation paths, imports and renames (the full list of writers is a research item). A notice posted by any one client
misses the others, so the announcement has to come from the engine's memory
write path.

#### Gap 3: The board-read token cannot wait on the tuple space

`board-read` admits only GET on three memory routes. A reader that waits for
notices needs a blocking read on the notice subspace and nothing else in the
tuple space.

## Relationship to Prior RDRs

*Scan the existing-RDR list BEFORE drafting. For each RDR whose title overlaps
this problem, read it and classify it. If the scan finds nothing, write one line
saying what you searched for — an unrecorded dead end is indistinguishable from
not having looked.*

- **Origin** — it created the thing you now want to change. Quote its stated
  rationale and say whether that rationale still holds. An expired rationale is
  the strongest evidence for the change.
- **Precedent** — it reached your diagnosis for a different scope and shipped.
  Cite it; your claim becomes proven rather than asserted, and this RDR argues
  the remedy generalises.
- **Adjacent draft** — unmerged and overlapping. Give an explicit scope-boundary
  table (which concern belongs to which RDR) and say how the two sequence.
- **Superseded** — this RDR replaces it. Say so and follow the supersede
  convention.

| Prior RDR | Relationship | What it means for this one |
| --- | --- | --- |
| RDR-NNN | Origin / Precedent / Adjacent draft / Superseded | [consequence] |

## Context

### Background

[How was this discovered? Current behavior, impact,
constraints.]

### Technical Environment

[Framework versions, dependencies, architecture,
related components.]

## Research Findings

### Investigation

[What was analyzed? Code, docs, source, experiments,
standards. Cite specific locations.]

#### Dependency Source Verification

| Dependency | Source Searched? | Key Findings |
| --- | --- | --- |
| [library/service name] | Yes / No | [Signatures, constraints, or defaults confirmed or corrected] |

### Key Discoveries

[Label each finding's evidence basis:

- **Verified** — confirmed by spike/POC/experiment
- **Documented** — from official docs or source reading
- **Assumed** — needs validation before implementation]

### Critical Assumptions

[Load-bearing assumptions — if wrong, the approach fails.
Each must be verified before marking this RDR Final.]

- [ ] [Assumption 1] — **Status**: Verified | Unverified
  — **Method**: Source Search | Spike | Docs Only
- [ ] [Assumption 2] — **Status**: Verified | Unverified
  — **Method**: Source Search | Spike | Docs Only

**Method definitions**:

- **Source Search**: API verified against dependency
  source code (standard method for libraries)
- **Spike**: Behavior verified by running code
  against a live service (for opaque services only)
- **Docs Only**: Based on documentation reading alone
  (insufficient for load-bearing assumptions)

## Proposed Solution

### Approach

[Detailed description of the recommended solution.]

### Technical Design

[Architecture, component relationships, data flow,
extension points.]

**Code guidance**:

- Specify interfaces (function signatures, input/output
  types, error contracts) — not class implementations
- Mark every external API call as Verified (source
  search) or Assumed (needs validation before
  implementation)
- Do NOT include full class implementations,
  config/schema definitions, or code for deferred
  features
- Limit illustrative code to patterns that cannot be
  expressed as prose (e.g., callback signatures,
  serialization formats)
- State each measured value ONCE, in Research Findings,
  and cite it here and in the plan ("the census count")
  rather than restating the number; a fix then has one
  site. Two blocked gates in an earlier RDR were numbers that
  had been fixed in one section and not the others.
- A set the implementation can derive (tables with a
  foreign key into X, call sites of Y) is derived by the
  implementation at run time and pinned by a test; never
  typed into the RDR as the condition. Hand lists miss.

```text
// Illustrative — verify API signatures during implementation
```

### Existing Infrastructure Audit

[List existing modules that overlap with proposed
components. For each, state whether to reuse, extend,
or replace — with justification.]

| Proposed Component | Existing Module | Decision |
| --- | --- | --- |
| [New component] | [Existing module path] | Reuse / Extend / Replace: [reason] |

### Decision Rationale

[Why this approach over alternatives. Key factors,
how it addresses the problem, why alternatives were
ruled out.]

## Alternatives Considered

[Full analysis for seriously evaluated alternatives.
One-sentence rejection for trivially eliminated options.]

### Alternative 1: [Name]

**Description**: [Brief description]

**Pros**:

- [Advantage 1]

**Cons**:

- [Disadvantage 1]

**Reason for rejection**: [Why this wasn't chosen]

### Briefly Rejected

- **[Alternative N]**: [One-sentence rejection]

## Trade-offs

### Consequences

[Positive and negative consequences of the chosen
approach.]

- [Consequence 1 — positive or negative]
- [Consequence 2 — positive or negative]

### Risks and Mitigations

- **Risk**: [Description]
  **Mitigation**: [How to address]

### Failure Modes

[What breaks visibly? What fails silently? Recovery
path? How does a developer diagnose the problem?]

## Implementation Plan

### Prerequisites

- [ ] All Critical Assumptions verified
- [ ] [Other prerequisites]

### Minimum Viable Validation

[The single end-to-end proof that the approach works.
Must be in scope — not deferred.]

### Phase 1: Code Implementation

#### Step 1: [Title]

[Instructions]

#### Step 2: [Title]

[Instructions]

### Phase 2: Operational Activation

[Deployment, CI/CD, credentials, shared infrastructure.
Omit if not applicable.]

#### Activation Step 1: [Title]

[Instructions]

### Day 2 Operations

[For every persistent resource this RDR creates
(collection, index, data store, config entry),
address management operations:]

| Resource | List | Info | Delete | Verify | Backup |
| --- | --- | --- | --- | --- | --- |
| [Resource] | In scope / Deferred / N/A | ... | ... | ... | ... |

[If any operation is marked "Deferred," justify why
it is not needed for initial usability.]

### New Dependencies

[Dependencies to add/update. For third-party: note
license and whether legal review is required.]

## Test Plan

[How will you verify the design works? List specific test
scenarios that cover the design's edge cases and failure
modes. The gate (Layer 3) will evaluate whether this plan
covers the design adequately.]

- **Scenario**: [Description] — **Verify**: [Expected result]
- **Scenario**: [Description] — **Verify**: [Expected result]

## Validation

### Testing Strategy

[Test scenarios and coverage goals — what to test and
what constitutes "done." For non-functional concerns
(performance, security): state measurement strategy,
not estimates.]

1. **Scenario**: [Description]
   **Expected**: [Result]

### Performance Expectations

[Do not include effort estimates or speculative
throughput targets. Rough performance metrics are
appropriate only when comparing alternatives — note
empirical data or obvious gains that support the
chosen approach over a rejected one.]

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

- [Requirements/standards with section numbers]
- [Dependency docs, source paths reviewed]
- [Dependency repos searched (clone + code search)]
- [Related issues, articles, discussions]

## Revision History

[One dated line per gate round, as the gate prints it. The findings themselves are
not copied here: they live in the T2 gate records, which keeps the design sections clean.]
