### Removed

- **The stale 6.x migration-state banner, the aspect-worker suspension it caused, and the hidden `nx migration` command.** Nothing has written `~/.config/nexus/migration.state` since the 6.x migration tooling went, but a file left there by a 6.x run still put a "knowledge migrating" banner on `nx search` and the MCP `search`, `store_get`, `store_get_many` and `nx_answer` tools, refused `nx index`, and paused the aspect workers. Those readers, the `nexus.migration` package and `nx migration` are deleted; a leftover `migration.state` file is now ignored and can be deleted by hand.
