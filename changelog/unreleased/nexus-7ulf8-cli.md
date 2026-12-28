### Fixed

- **A slow `nx` at session start is no longer reported as missing.** `nx-hook preflight` gave nx 3 seconds and then said
  every Nexus tool would fail and conexus skills must not be used, which a cold cloud container hit while nx worked. It now
  reports no answer in time as `## nx Preflight: SLOW` and no longer claims that the MCP tools it never tested will fail.
  In a cloud session on macOS or Linux it starts no probe for an `nx` that is the running hook's own install (a link, the
  generated shim, or a wrapper that names it); a local session still probes it (nexus-7ulf8).
- **A handoff written in a cloud session can be read from another one.** In a cloud session whose memory service another
  session can reach, `nx command-context continuation` also prints the `nx memory` commands that store the file in T2 and
  read it back; unread, the copy expires from reads after 7 days. With a service inside the container, or none, it asks
  for the whole handoff in the reply (nexus-7ulf8).
