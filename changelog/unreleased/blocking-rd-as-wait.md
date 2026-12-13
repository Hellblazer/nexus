### Changed

- **A blocking ascending tuple read is sent to the engine as a wait, so its park counts against the edge's long-poll pool instead of the pool ordinary requests use.** `HttpTupleStore.rd` with `timeout_s` above 0 now posts `/v1/tuples/wait` with one spec and no `announce`, which returns the same rows as `/v1/tuples/rd`. `nx ci wait`, the MCP `tuple_rd` tool with a timeout and `nx tuple rd --timeout-s` take the new path with no change of their own. Reads with no timeout and every descending read (`rd_newest`, `nx tuple rd --newest --timeout-s`) stay on `/v1/tuples/rd`.
