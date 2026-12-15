### Added

- Codex can install Conexus, SN and Prose Edit from the Nexus Git marketplace. Both clients use the same release tag. Claude Code keeps its existing hooks and Tool Spill plugin.
- Standalone MCP hosts can opt into an ephemeral session identity for two-way mail and the shared threads board. The Codex server enables this itself.
- `nx-mcp-codex`, a console script of the conexus wheel, is the command the Codex plugin starts for the nexus server: `nx-mcp` with `NX_MCP_HOST=codex`, no uv run, no download at start, no version comparison (a wheel without it cannot start the server). Codex starts the server with no `NX_SESSION_ID`.
- `nx codex install-servers` writes `nexus`, `nexus-catalog`, `sequential-thinking` and, with the sn plugin enabled, `serena` into a marked block of `$CODEX_HOME/config.toml` with absolute paths and a 600 s tool timeout for `nexus`. Those tables replace the plugin's servers and escape Codex's plugin tool budget. It backs the file up, checks it with `tomllib` after writing and restores it on a failed check, and `nx upgrade` refreshes an existing block.
