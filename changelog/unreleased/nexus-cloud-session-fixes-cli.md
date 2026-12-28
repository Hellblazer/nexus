### Fixed

- **A slow `nx` at session start is no longer reported as missing.** `nx-hook preflight` gave nx 3 seconds and then said
  every Nexus tool would fail and conexus skills must not be used, which a cold cloud container hit while nx worked. It now
  starts no probe for an `nx` that is the running hook's own install, reports no answer in time as `## nx Preflight: SLOW`,
  and no longer claims that the MCP tools it never tested will fail.
- **A handoff written in a cloud session can be read from another one.** In a cloud session `nx command-context continuation`
  also prints the `nx memory` commands that store the file in T2 for 7 days and read it back.
