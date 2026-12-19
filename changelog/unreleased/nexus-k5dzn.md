### Changed

- **A multi-word T1 scratch search matches an entry holding any of its words, best match first.** The engine ANDed the words, so a query of three words came back empty unless one entry held all three (most agent searches did). `/v1/t1/search` now ORs them and ranks by `ts_rank`, so an entry holding more of the words comes first.

### Added

- **`tags` filter on T1 scratch search.** `/v1/t1/search` takes an optional `tags` list; an entry must carry every listed tag as a whole tag (`alpha` does not match `alphabet`), and an empty query with tags lists the tagged entries, newest first. `HttpScratchStore.search(..., tags=)` sends it and filters again client-side, so an engine from before the field still answers with the right entries. The MCP `scratch` tool's `search` takes `tags`, and `nx scratch search --tags a,b` does the same, with the query optional.
- **Several scratch ids in one call.** The MCP `scratch` tool's `get` takes comma-separated `entry_id` values and returns every entry in one result (a missing one is named, the rest still return); `nx scratch get ID...` does the same.
