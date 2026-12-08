### Fixed

- **`nx doctor` shows the boot floor before the engine's first completion sample (nexus-p2m1x.34).** The RDR-229 check returned "not known" as soon as `rdr229_completion` was absent from the engine status, before it looked at `boot_floor`, so a floor that was closed in the engine's first seconds had no row. The floor row now comes beside the "not known" row, and the wait text for `readiness_unreadable` says the engine's first check after boot has not finished, not that its last check failed.
