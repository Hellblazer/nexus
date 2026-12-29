### Fixed

- **A data move no longer takes a background worker that never ran for a successful one.** When a
  worker could not load `pg_background` (for example after the library file was replaced under a
  running server), error records and cancellation marks now report the failure, and a chunk whose
  worker ran nothing fails the run as a retryable error instead of being relaunched without end
  (nexus-qouqu.1.19).
