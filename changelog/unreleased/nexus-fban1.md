### Fixed

- **SessionStart no longer times out on a host with many old bindings.** The identity sweep sent one `gone` request for every
  binding on the host whose holder had exited, including the ones the engine had already recorded gone, which it keeps listing.
  On a machine with 945 bindings that was 87 s, so Claude Code cancelled every `/clear` start at its 40 s timeout, and the T1
  handoff markers and the resume line were never written. The sweep now skips a binding already recorded gone, sends its
  verdicts for at most 5 s per start (the next start goes on from there), and runs after the handoff markers. Each start
  writes `session_start_started` and `session_start_finished` (with the time each stage took) to `hook.log`, and the sweep
  writes `identity_sweep_done` with its counts, so a start that was cancelled shows as a start with no finish.
  `nx identity sweep` also skips the recorded-gone bindings and counts them in its summary line. (nexus-fban1)
