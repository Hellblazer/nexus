### Fixed

- **A data move no longer waits without limit on a chunk worker its progress deadline left behind.** The
  deadline cancels the CALL, but the pg_background chunk worker kept running until whatever blocked it let
  go, and no further CALL started. A chunk worker of an earlier CALL is now terminated once it is 10 minutes
  old (its chunk rolls back and runs again), the move is listed as needing an operator, `/v1/status` says it
  is waiting for earlier chunk workers, and the engine log names them (nexus-qouqu.1.18).
- **A data-move worker that exits as it starts is no longer reported as a wait for a worker slot.** Both raise
  SQLSTATE 53000. After a committed chunk the early exit counted no retry and recorded no cause; it now counts
  one, and `/v1/status` says a background worker exited before it started (nexus-qouqu.1.18).
