### Fixed

- **A data move no longer waits without limit on a chunk worker its progress deadline left behind.** The
  deadline cancels the CALL, but the pg_background chunk worker kept running until whatever blocked it let
  go, and no further CALL started. Ten minutes after no CALL supervises it (counted again from engine start
  after a restart), a chunk worker that has waited on one lock for a minute is now terminated, a paused, failed
  or superseded move's included; its chunk rolls back, and runs again if the move is still open. A chunk that
  is slow but working is left to finish. Either way an open move that owns such a worker, unless it is paused,
  is listed as needing an operator (`step: prior_worker`, then `prior_worker_gone`) until the worker is gone
  and another chunk has committed. `/v1/status` says the moves are waiting for earlier chunk workers, and the
  engine log names the worker and what held it. `nx upgrade` fails on a worker still running past the bound and
  keeps waiting once the worker is gone. The engine does this only while it holds its singleton lock:
  with the lock opted out or behind a pooler it neither ends nor pages for a worker (nexus-qouqu.1.18).
- **A data-move worker that exits as it starts is no longer reported as a wait for a worker slot.** Both raise
  SQLSTATE 53000. After a committed chunk the early exit counted no retry and recorded no cause; it now counts
  one, and `/v1/status` says a background worker exited before it started (nexus-qouqu.1.18).
