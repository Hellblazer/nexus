### Added

- **`nx daemon service pg-upgrade` and `nx upgrade` drive the PostgreSQL 17 to 19 upgrade.** On Linux and macOS the command takes `--check-only`, `--apply`, `--status`, `--rollback` and `--finalize`, and an attended `nx upgrade` shows the plan and asks before it starts. `nx doctor` reports the pending, interrupted and unfinalized states. The dry run, `--status`, `--rollback` and doctor say how much disk a kept PostgreSQL 19 copy holds and that the next `--apply` removes it (nexus-3rc7t.20, nexus-3rc7t.21).
