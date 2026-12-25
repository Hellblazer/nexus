### Changed

- **Local PostgreSQL 19 clusters get `max_locks_per_transaction = 256`.** New and migrated ones alike, about 6 MB more shared
  memory; PostgreSQL 17 clusters keep 128, and a higher value set by hand is kept. An existing 19 cluster takes it at its next
  PostgreSQL start (`nx daemon service stop --with-pg`, then `nx daemon service start`). (nexus-3rc7t.4)
