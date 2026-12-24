### Fixed

- **SessionStart no longer times out on a host with many old bindings.** The identity sweep sent one `gone` request for every
  binding on the host whose holder had exited, including the ones the engine had already recorded gone, which it keeps listing.
  On a machine with 945 bindings that was 87 s, so Claude Code cancelled every `/clear` start at its 40 s timeout, and the T1
  handoff markers and the resume line were never written. SessionStart now writes its markers and starts the sweep as a
  detached process, so the hook waits for none of it. The sweep skips a binding already recorded gone and one still inside its
  reservation, sends its verdicts for at most 120 s, and starts at a random row, so rows the engine keeps refusing do not come
  first every time. `NX_IDENTITY_SWEEP_DISABLED=1` starts no sweep. `hook.log` gets `session_start_started` and
  `session_start_finished` (with the time each stage took) from the hook, and `identity_sweep_started` and
  `identity_sweep_done` (with its counts) from the sweep. `nx identity sweep` sends nothing for a recorded-gone binding, counts
  them in its summary line and still deletes their token files. (nexus-fban1)
- **SessionStart removes old T1 handoff markers.** The marker of an MCP server that exited before reading it stayed in the
  config directory for good. When SessionStart writes new markers it now deletes those older than 24 hours whose process is
  not running. (nexus-fban1)
