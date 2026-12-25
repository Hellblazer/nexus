### Added

- **Each session restart is now scored against its handoff.** `scripts/score_continuations.py` compares the handoff's
  next steps and open work with the new session's first hour and writes one T2 record per restart (project
  `continuations`, title `<seat>-<nonce>`). Each item is classed from the handoff alone as startup, work, wait or
  constraint, then given a verdict, and the summary counts work apart from the rest, with the time to the first useful
  work. `claude-restart-sessions --score-pending` runs it, `--rescore` redoes records of an older scorer version, and
  a roll starts it in the background. It takes two `claude -p` calls per restart; a failed call records a partial
  score that a later run retries (nexus-wxwk3).
