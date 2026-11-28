### Added

- **`nx enrich aspects-duplicates [--collection C] [--json] [--apply]`** lists each document that holds more than one aspect row, the rows, and the one kept (newest `extracted_at`, then `source_path`). `--apply` deletes the others and prints what it deleted. It is never run for you: no boot-time or implicit migration (nexus-bocft).
