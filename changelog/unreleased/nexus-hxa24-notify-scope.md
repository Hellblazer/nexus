### Fixed

- **A Codex thread that comes back while its old identity lease is still shutting down keeps its identity (nexus-hxa24).** A returning thread waits for its evicted lease's release only up to a bound. Past that bound the new lease binds while the old one is still closing, and the old lease's "no identity" notice used to clear the thread's mail subscriptions until the next call. Notices now come only from the thread's current lease.
