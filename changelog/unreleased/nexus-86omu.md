### Fixed

- Identity recovery after an outage (nexus-86omu). A session that starts while the engine cannot be used (no answer, a
  data token that cannot be minted, a 5xx, 408 or 429) is bound by its MCP server once the engine answers, instead of
  staying unbound until `/clear` or a restart; so is one whose bind the engine took and whose answer was lost.
  `nx identity claim` starts, rather than takes over, a seat whose holder is gone, one lapsed on another host past its
  reservation and one the session already holds, which a data-scoped credential may do. `nx identity release` with a
  data-scoped credential is refused before any call and says how to free the seat.
