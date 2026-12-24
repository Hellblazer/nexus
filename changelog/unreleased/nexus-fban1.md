### Fixed

- **SessionStart no longer times out on a host with many old bindings.** The identity sweep sent one `gone` request for every
  binding on the host whose holder had exited, including the ones the engine had already recorded gone, which it keeps listing.
  On a machine with 945 bindings that was 87 s, so Claude Code cancelled every `/clear` start at its 40 s timeout, and the T1
  handoff markers and the resume line were never written. SessionStart now writes its markers and starts the sweep as a
  detached process, so the hook waits for none of it. The sweep skips a binding already recorded gone and one still inside
  its reservation, sends its verdicts for at most 120 s, starts at a random row (so rows the engine keeps refusing do not
  come first every time), and stops sending when the engine stops answering. One sweep runs at a time, and a compaction
  start sweeps with the session's own token file. `NX_IDENTITY_SWEEP_DISABLED=1` starts no sweep. `hook.log` gets
  `session_start_started` and `session_start_finished` (with the time each stage took) from the hook, and
  `identity_sweep_started` and `identity_sweep_done` (with its counts) from the sweep. `nx identity sweep` sends nothing
  for a recorded-gone binding, counts them in its summary line and still deletes their token files. (nexus-fban1)
- **SessionStart removes old T1 handoff markers.** The marker of an MCP server that exited before reading it stayed in the
  config directory for good. When SessionStart writes new markers it now deletes those older than 24 hours whose process is
  not running. (nexus-fban1)
- **The two processes SessionStart leaves running are no longer silent.** The identity sweep and the work reap write
  their output to `logs/identity_sweep.crash.log` and `logs/work_reap.crash.log`, and a start that fails is logged.
  (nexus-fban1)
- **`nx identity show --all` and the Phase 2 gate still list holders already recorded gone,** marked "recorded gone", on
  an engine that leaves them out of the listing by default. (nexus-fban1)
