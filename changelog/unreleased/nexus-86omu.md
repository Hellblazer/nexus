### Fixed

- Identity recovery after an outage (nexus-86omu). `nx identity claim` on a lapsed seat whose holder is gone now starts
  it, so a data-scoped credential can claim it instead of getting a 403 for `takeover`. `nx identity release` with a data
  credential refuses up front and points at `claim`. A session that started while the engine was down is now bound by its
  MCP server when the engine answers, instead of staying unbound until `/clear` or a restart.
