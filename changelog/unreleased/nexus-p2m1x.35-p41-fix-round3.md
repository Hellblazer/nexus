### Changed

- **The P4.1 drop move refuses a row registered without its Builds gate, and a refusal of its own text no longer names a lock bound.** `P41DropPass` leaves an existing `rdr229-p41-drop` row whose `on_complete` lacks the item 0 gate unregistered-as-present and logs why. The needs-operator page for the move's own 55P03 refusal reports no `bound_ms` instead of the lock timeout it never waited on. A document move names `deleted_at` in its catalog update, so the owner trigger of a store whose `vectors-078-4` is not yet recorded still fires for the moved document.
