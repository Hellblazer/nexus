### Fixed

- **A local cluster older than PostgreSQL 17 can still get the bundle `pg-upgrade` needs.** With no bundle extracted under the config directory, `nx daemon service install-binary` gives such an install a PostgreSQL 17 bundle beside the old data directory, also once the pinned engine's default bundle is PostgreSQL 19 (then the PostgreSQL 17 bundle of engine-service-v1.0.2). `nx daemon service pg-upgrade` now names that command when it finds no bundle (nexus-lyfv5).
