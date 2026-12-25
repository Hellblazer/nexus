### Added

- **Each session restart is now scored against its handoff.** `scripts/score_continuations.py` compares the handoff's
  next steps and open threads with the new session's first hour and writes one T2 record per restart (project
  `continuations`, title `<seat>-<nonce>`): a verdict per thread (picked_up, held, dropped, redone or re_asked) and the
  time to the first useful action. `claude-restart-sessions --score-pending` runs it, and a roll starts it in the
  background. It takes one `claude -p` call per restart; a failed call records a partial score (nexus-wxwk3).
