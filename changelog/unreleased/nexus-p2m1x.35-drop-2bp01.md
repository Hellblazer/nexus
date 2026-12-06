### Changed

- **An operator's view or index that names a column the P4.1 drop removes holds the move for an operator instead of failing it.** When the drop's `DROP COLUMN ... RESTRICT` stops on such an object (SQLSTATE 2BP01), the move stays open, is flagged as needing an operator on the first occurrence, and is retried with backoff; it completes on the tick after the object is removed, with no manual reset. Only this move's completion step is treated so; every other move keeps 2BP01 final, and a post-condition defect in the drop (P0001) still fails the move.
