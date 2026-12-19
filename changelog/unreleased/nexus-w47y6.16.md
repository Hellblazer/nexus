### Changed

- **The engine's partitioned search is now off by default.** `NX_SEARCH_PARTITION` unset or blank used to enable it; it now leaves every search as the single statement over the union. Set `NX_SEARCH_PARTITION=on` to enable it. `off` still works, any other value still refuses to start. Sam's decision of 2026-12-18 after RDR-270's D4 check failed at the shipped defaults (5 arm permits, warm p50); it goes back on only after a passing D4 at `NX_SEARCH_FANOUT_ARM_PERMITS=10` and `NX_POOL_SIZE` of at least 12 (nexus-w47y6.16).
