### Added

- Codex can install Conexus, SN and Prose Edit from the Nexus Git marketplace. Both clients use the same release tag. Claude Code keeps its existing hooks and Tool Spill plugin.
- Standalone MCP hosts can opt into an ephemeral session identity for two-way mail and the shared threads board. The Codex launcher enables this automatically.

### Changed

- `nx-mcp` and `nx-mcp-catalog` started with `NX_MCP_HOST=codex` serve a smaller tool profile, so Codex's agent-plugin tool budget (8,000 bytes a spec, 64,000 bytes in all) shows the model every tool: the Claude-only hook tools, `daemon_uninstall` and the deprecated `plan_*` aliases are left out, and descriptions and argument text are shortened. Other hosts are unchanged.
- The local, non-deleting Nexus and catalog tools (scratch, memory_put, store_put, mailbox_send, tuple_out/in/nack/renew/release/subscribe, nx_answer, catalog update and link and the rest) now say `openWorldHint: false`, so Codex runs them without an approval prompt (and `codex exec` no longer cancels them). Deleting tools, `tuple_ack`, `setup` (installs from the network) and catalog `register` (one HEAD request for an https source) still prompt. `tuple_in`, `tuple_nack` and `tuple_unsubscribe` are no longer marked destructive.
