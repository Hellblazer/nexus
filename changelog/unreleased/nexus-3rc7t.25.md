### Added

- On Linux and macOS, `nx upgrade` offers to copy a local PostgreSQL 17 cluster to PostgreSQL 19 with pgvector 1.0.0. Press Enter to postpone. Use `nx daemon service pg-upgrade --check-only` to check compatibility before scheduling downtime. The old cluster stays available for rollback until you explicitly finalize with a verified PostgreSQL 19 backup. [Migration and recovery instructions](docs/runbooks/local-pg17-to-19.md) (nexus-3rc7t.25).
