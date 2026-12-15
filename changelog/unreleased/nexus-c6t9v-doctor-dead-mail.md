### Fixed

- **`nx doctor` no longer reads mail waiting for an ended, lapsed or unheld session as a stuck consumer.** `tuples.oldest_unclaimed` now warns, naming the recipient's state, for a stale `mailbox/i<digits>` subspace whose identity has no live session, and keeps the failure for a live recipient that does not drain or one whose state cannot be read (nexus-c6t9v).
