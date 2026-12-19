# Post-Mortem: RDR-268 Native Conexus integration for Codex

## RDR Summary

RDR-268 proposed native Conexus integration for Codex: a prompt hook and an
owner-only mailbox read so a Codex thread shows a Claude peer's message on the
next prompt without a manual inbox poll, then session hooks, generated reviewer
profiles and a hook-response adapter, then desktop acceptance and failure checks.

## Implementation Status

Implemented, with named exceptions, closed 2026-12-19 (Sam's decision in the
colophon session: bead the guard, close with exceptions). Phases 1, 2 and 3 are
closed (nexus-c6t9v.1, .2, .3), and the Open Question bead (.4) is closed. Phase 3
was closed by a cross-walk of the RDR's Approach against the closing beads: every
Step 13 to 18 item and the second part of Step 6 has a closed bead.

Gap 2 of the accepted RDR is only partly met. Its repository-write guard did not
ship: the Codex package has no Git guard, so under a full-access parent nothing
stops primary writes or pushes. That part is carried by nexus-e7rm4, an open
exception. The RDR's Close Record lists every exception.

## What Shipped

The Codex packaging, the native prompt and session hooks, the owner-only
mailbox read, the generated profiles and the hook-response adapter, and the
desktop acceptance and failure checks.

## Divergence and Drift

Divergence notes: none. Drift classification: none beyond the named exceptions
below.

## Named Exceptions (open, carried by their beads)

- nexus-e7rm4: the Codex Git guard. The unmet part of Gap 2.
- nexus-o5x5r: push attribution when the shell has no Nexus session stamp.
  Blocked. The supported route is a design held for a decision.
- nexus-u7020: eval on the Desktop app's own model.
- nexus-6n1kh: eval against the real Java engine.
- nexus-wifcx: a peer-messaging case with relayed consent.
- nexus-5movx: seat recovery across restarts, deferred by Sam until the engine
  supports guarded thread operations.

## Found and Fixed at Close

Codex truncated the selected mailbox skill before its claim, reply and consent
checks. Fixed under nexus-kw1qs (develop d72675c42c), with follow-ups ea8d291017
and 903c029138. The bead is closed, and its evidence is on nexus-c6t9v.3.12.

## Test Gaps

Each of the first three is a kind of test that was not yet run against the
shipped behaviour: an eval on the Desktop app's own model (nexus-u7020), an
eval against the real Java engine (nexus-6n1kh), and the relayed-consent peer
case (nexus-wifcx).

Also not run, with no bead: a live run against an engine older than v0.1.213; the
data-credential rebind against a real engine; a 503 and the shared gateway hold; a
real sleep; a managed credential through the desktop reconnect path; cloud-engine
latency. Sam decides whether these become exceptions or beads.

## Lesson

Each new kind of test (window measurement, real-model eval, affected run,
install/upgrade audit) found real gaps the first time it ran. Run every kind
early, before the phase that depends on it, not at close.
