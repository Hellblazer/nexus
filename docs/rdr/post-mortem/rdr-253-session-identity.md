# RDR-253 post-mortem: session identity

## RDR Summary

Nothing in the stack said, durably, who a session was. Twenty-five identifiers
answered "which session is this", none survived every event a session goes
through (`/clear`, resume, restart, rename), and the engine trusted only two.
State hung off whichever identifier was handy, so it stranded, merged or landed
on the wrong session: 46 incidents in five months, three of them P0, including
a child's session end deleting its parent's whole scratch scope. The RDR added a
**seat** (a named identity that many sessions occupy one after another, with an
id that is never reused), a **binding log** (an engine record of every session
that took, kept or lost a seat), one resolver that every surface asks, and a
**fence** (the engine refuses a write to identity-owned state from a process
that no longer holds the seat). State moved onto the identity: the board entry,
the mailbox, scratch, per-identity notes, memberships and background work.
Phase 2 retired the old addresses and the machine-wide `current_session` file.

## Implementation Status

Implemented. Phase 1 closed 2026-11-19 and Phase 2 closed 2026-12-10. The work
shipped in conexus 8.5.x to 8.7.1 (the client retirement in 8.6.0) and engine
releases up to engine-service-v0.1.209 (the engine template retirement in
v0.1.208 and v0.1.209). The shipping commits and the five-check Phase 2 proof
are in the RDR's Phase 2 section. Closing bead: nexus-hczdo.2.1.

## What Diverged

**The Minimum Viable Validation never ran as one live run.** Checks 1 to 4, 9
and 12 passed in a local sandbox. Checks 8 and 10 were simulated (a stopped
lease process, a kill and `--revive`). Check 5 passed on the cloud only through
the dispatcher's own delegation call. Check 6 was observed on one real restart.
Checks 7 and 11 count real-engine journey rows as their evidence, by Sam's
ruling of 2026-11-19 (T2 `nexus/sam-ruling-rdr253-phase1-gate-journey-evidence-2026-11-19`),
and the sandbox restart checks were skipped by his option-3 ruling the same day
(T2 `nexus/sam-ruling-rdr253-cloud-resume-option3-2026-11-19`). The gate bead
closed on that evidence.

**Gap 4's consumers were built smaller than designed.** The RDR moved three
consumers onto `nx identity alive`. Only the restart script's readiness check is
enforced by code. The worktree check is a step in the `finishing-branch` skill
and in `docs/agents/worktrees.md`, backed by the `nx identity may-stop` verb;
a session that skips it removes the worktree anyway. The tmux consumer was never
built because none was needed: every tmux server the repository stops is a
test's own, and `claude-tmux-state` creates and stops none.

**Critical Assumption 1 is confirmed for `/clear` only.** Whether the registry
already holds the resumed session id when the hook runs at an in-process
`/resume` was never observed, and the Desktop pending bind has run against
stand-ins only. The fallback (no bind, a pending file, the MCP server binds
later) is graceful, so no write is lost.

**Five residuals are accepted permanently**, no owner bead, by Sam on
2026-12-10 (T2 `nexus/sam-ruling-rdr253-close-residuals-2026-12-10`): a
data-credential `start`, `resume` or `end` can take or evict a held identity;
the seat cap is bypassed through promoted ephemerals and delegated children;
the engine has no scratch cap per identity; the engine does not fence
`identity/<id>` writes; and the worktree check above is not code. Gap 5 is
closed against a confused session only. Items 1 and 2 were accepted "for now"
on 2026-11-19, items 3 and 4 came out of the Step 6 reviews on 2026-11-20, and
item 5 out of the close review.

**The RDR text was not reconciled with Phase 2 until the close.** After the
2026-11-19 Phase 1 close, Phase 2 retired the resolver, the directory lease, the
session mailbox and the `session:` line, but the body kept describing them in
the present tense, and the Phase 2 section carried no shipping record. The close
rewrote them in the past tense.

## Drift Classification

- MVV substitution (journey rows, simulations, skipped sandbox checks): scope
  underestimation. A live multi-host run, with a reboot and a laptop sleep, cost
  more than the plan allowed for.
- Gap 4 consumers: over-specified code (the design named consumers the
  repository did not need), plus an enforcement gap that no one had accepted
  until the close.
- Critical Assumption 1: unvalidated assumption.
- Residuals 1 to 4 (data-credential takeover, seat-cap bypass, no engine scratch
  cap, no engine fence on `identity/<id>`): deferred critical constraint.
- Text not reconciled with Phase 2: missing cross-cutting concern. Nothing
  checks an RDR's prose against the code it describes once the code ships.

## Lessons

- Mark an assumption "confirmed for X only" the day the spike runs, and name
  the case no one observed. This RDR kept an `[x]` through three weeks of
  amendments over a case it said in the same paragraph was not confirmed.
- A design that names consumers should say which are code and which are
  instructions to a session, and take Sam's acceptance of the instruction-only
  ones at the gate, not at the close.
- When a phase ships, amend the RDR's present-tense description of what it
  retired in the same change, with the commits and tags. Waiting for the close
  leaves the accepted record describing a system that no longer exists.
