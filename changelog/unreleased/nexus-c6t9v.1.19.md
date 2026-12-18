### Fixed

- **`mailbox_peek` refuses any argument instead of dropping it.** The tool takes none, but FastMCP discarded an unknown argument such as `subspace` and the call went on to read the caller's own mailbox and move its cursor, so the reference was missing at the next prompt. A call that passes any argument now fails with a validation error before the tool body runs, with no engine request and the cursor untouched; a call with no arguments is unchanged, under Claude's `nx-mcp` and Codex's `nx-mcp-codex` alike.
