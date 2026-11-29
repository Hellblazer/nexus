### Fixed

- **The Windows engine smoke says why PostgreSQL failed to start.** A failed `pg_ctl start` now reports the port, the tail of `postgres.log` and the `pg_ctl` output in the error, instead of the path to a work directory that is already removed (run 46231411150 had only the path).
