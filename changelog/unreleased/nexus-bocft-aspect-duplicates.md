### Added

- **`nx enrich aspects-duplicates [--collection C] [--json] [--apply]`** lists each document that holds more than one aspect row, the rows, and the one kept (newest `extracted_at`, then `source_path`), and says how many rows and collections it examined. An unknown `--collection` is refused. `--apply` re-reads each group just before deleting, skips and names a group whose rows changed since the plan, and prints each row it deletes. It is never run for you: no boot-time or implicit migration (nexus-bocft).
