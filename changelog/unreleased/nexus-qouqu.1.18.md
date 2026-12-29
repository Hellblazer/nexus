### Fixed

- **A data move no longer waits without limit on a chunk worker its progress deadline left behind.** The
  deadline cancels the CALL, but the pg_background chunk worker kept running until whatever blocked it let
  go, and no further CALL started. Ten minutes after no CALL supervises it (counted again from engine start
  after a restart), a chunk worker waiting on a lock is now terminated, a paused move's included; its chunk
  rolls back and runs again. A chunk that is slow but working is left to finish. Either way the move that
  owns the worker is listed as needing an operator (`step: prior_worker`) until the worker is gone and another
  chunk has committed, `/v1/status` says the moves are waiting for earlier chunk workers, and the engine log
  names them. The engine does this only while it holds its singleton lock: with the lock opted out or behind
  a pooler it neither ends nor pages for a worker (nexus-qouqu.1.18).
- **A data-move worker that exits as it starts is no longer reported as a wait for a worker slot.** Both raise
  SQLSTATE 53000. After a committed chunk the early exit counted no retry and recorded no cause; it now counts
  one, and `/v1/status` says a background worker exited before it started (nexus-qouqu.1.18).
