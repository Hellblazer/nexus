### Fixed

- **An armed Codex mail watcher now survives temporary gateway errors on reads.** After HTTP 502, 503 or 504 it rechecks the original mailbox binding before delivery. It never retries a queue submission (nexus-5movx).
