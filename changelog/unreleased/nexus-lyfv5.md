### Fixed

- **An install on an older PostgreSQL 17 bundle gets the newer bundle again.** A guard added for PostgreSQL 17 repairs refused any pgvector change, so a bundle with pgvector 0.8.2 was never swapped for one with 0.8.7 and never gained pg_background, and data moves parked. A newer patch of the installed pgvector release line now swaps; another line (0.8 to 1.0), an older patch or an unreadable version is still refused (nexus-lyfv5).
