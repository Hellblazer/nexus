### Fixed

- **`nx doctor` and the engine's status no longer show a permanent "failed" row (`data-move:rdr229-fkvalidate-aspect_extraction_queue`) for the retired aspect queue's validation move.** On a store that still had queued rows in the retired aspect queue when it upgraded, the queue's table is dropped at a later restart under a validation move that was already registered, and that move fails because its table is gone. The engine already counted such a move as done; its status now agrees and leaves out a failed move whose table no longer exists.
