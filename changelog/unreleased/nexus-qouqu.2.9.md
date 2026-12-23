### Added

- Read local PostgreSQL repair progress offline with `nx daemon service pg-upgrade --status`. If rollback cannot copy its logs, it retains the failed target for recovery.
