### Fixed

- **A data move no longer takes a background worker that never ran for a successful one.** When a
  worker could not load `pg_background` (for example after the library file was replaced under a
  running server), finalizing a partition-wise run and the cancellation marks now raise, a failed
  error record is warned about, and a chunk whose worker did no work fails the run as a retryable
  error instead of being relaunched without end. A chunk worker that exited FATAL now fails the run
  with its own SQLSTATE. Cancelling a move's statement releases, without ending, its chunk workers,
  and cancels the bookkeeping worker it was waiting for, except a worker recording a chunk error,
  which is left to finish. A `transaction_timeout` (25P04) and a library that cannot be loaded
  (truncated, or built for another PostgreSQL major) are now retried instead of failing the move,
  at every step (nexus-qouqu.1.19).
