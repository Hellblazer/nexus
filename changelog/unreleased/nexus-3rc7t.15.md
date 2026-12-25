### Added

- **The local PostgreSQL 17 to 19 upgrade job.** `nexus.db.pg_upgrade.job` checks, runs, resumes, rolls back and finalizes the migration of a local install: `pg_upgrade --check` then `--copy` into a new data directory beside the old one, validation and an engine check against the copy, then the swap. PostgreSQL 17 is kept until finalize, which needs a restore-checked `nx backup` taken after the upgrade (nexus-3rc7t.15).
