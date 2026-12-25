### Fixed

- **PostgreSQL 19 upgrades now count both special workers when checking shared lock capacity.** The engine can proceed with partition migrations that previously prompted an unnecessary increase to `max_locks_per_transaction`. The check on earlier PostgreSQL versions is unchanged. Ships with the next engine release (nexus-3rc7t.33).
