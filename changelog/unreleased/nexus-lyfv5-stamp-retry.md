### Fixed

- **The engine no longer answers 500 to the first request on a pooled connection whose database backend is gone.** HikariCP does not check a connection that was returned within the last 500 ms, so after a database restart or `pg_terminate_backend` the tenant stamp was the first thing to fail on it. The engine now discards the connection, soft-evicts the rest of the pool and stamps once more on a fresh one. A failure after the request's own statements have started is not retried (nexus-lyfv5).
