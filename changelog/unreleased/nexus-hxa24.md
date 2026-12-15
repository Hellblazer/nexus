### Added

- Codex can install Conexus, SN and Prose Edit from the Nexus Git marketplace. Both clients use the same release tag. Claude Code keeps its existing hooks and Tool Spill plugin.
- Standalone MCP hosts can opt into an ephemeral session identity for two-way mail and the shared threads board. The Codex launcher enables this automatically.

### Changed

- `nx-mcp` and `nx-mcp-catalog` started with `NX_MCP_HOST=codex` serve a smaller tool profile, so Codex's agent-plugin tool budget (8,000 bytes a spec, 64,000 bytes in all) shows the model every tool: the Claude-only hook tools, `daemon_uninstall` and the deprecated `plan_*` aliases are left out, and descriptions and argument text are shortened. Other hosts are unchanged.
- The local, non-deleting Nexus and catalog tools (scratch, memory_put, store_put, mailbox_send, tuple_out/in/nack/renew/release/subscribe, nx_answer, catalog update and link and the rest) now say `openWorldHint: false`, so Codex runs them without an approval prompt (and `codex exec` no longer cancels them). Deleting tools, `setup` (installs from the network) and catalog `register` (one HEAD request for an https source) still prompt. `tuple_ack` (the normal end of reading mail), `tuple_in`, `tuple_nack` and `tuple_unsubscribe` are no longer marked destructive.

- Under `NX_MCP_HOST=codex` each tool call is served under the identity of its Codex thread. Codex sends the thread id as `_meta.threadId` on every call and never in the server's environment, so the server binds from the request: one identity per thread, the same identity and mailbox after the app restarts (the exit leaves the identity open and the next process resumes it), and a server that several threads share keeps each thread's identity apart. A call with no `_meta.threadId` runs under the launcher's `NX_SESSION_ID` lease as before.
- A standalone MCP server's identity no longer lapses for good after a sleep longer than the token's one-hour life: the next heartbeat or call starts the same identity again from the same process, and binds a new one if the engine refuses.
- Under `NX_MCP_HOST=codex` the project that `nx_answer` files and filters saved plans under is the Codex thread's git repository, not the directory the server was started in. Codex starts a plugin server in the plugin's directory and advertises no MCP roots, so the server reads `_meta["x-codex-turn-metadata"].workspaces` (keyed by the repository root) from each call and remembers the last root of each thread; a thread outside a git repository keeps the working directory as before.
- The catalog server's 0-match note names the nexus server's `search` and `query` tools as the host calls them: `mcp__nexus__search` and `mcp__nexus__query` under `NX_MCP_HOST=codex`, the Claude Code names otherwise.
