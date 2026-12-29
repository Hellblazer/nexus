### Added

- After rolling back to PostgreSQL 17, you can [reclaim the kept PostgreSQL 19 files](docs/runbooks/local-pg17-to-19.md#reclaim-space-on-postgresql-17) with `nx daemon service pg-upgrade --discard-kept`. Stop the service and both clusters first. The command lists the paths and sizes and asks before permanently removing the copy, bundle and download.
