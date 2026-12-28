### Added

- Windows x64 users can [migrate a local PostgreSQL 17 cluster to 19](docs/runbooks/local-pg17-to-19.md) with `nx upgrade` or `nx daemon service pg-upgrade`. The copy requires downtime and explicit consent. PostgreSQL 17 stays on disk until you finalize with a restore-verified PostgreSQL 19 backup.
