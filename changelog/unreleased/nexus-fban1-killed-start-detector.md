### Added

- **A session start that Claude Code killed is now reported.** When the `session-start` hook ran past its timeout, the
  session started without its guidance, resume line or T1 handoff and nothing said so. Each run now leaves a marker under
  `<config>/hook-runs/` until it finishes. The next start that finishes in an attended session says which source and session
  were killed and when, and `nx doctor` has a "Killed session starts" row for the last 7 days. (nexus-fban1)
