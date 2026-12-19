### Added

- **The two ways a note is picked on purpose now count as chosen reads (RDR-271).** The MCP `memory_get` tool with a title, and `nx memory get` when standard input and output are both a terminal, raise `chosen_count` and `chosen_at` as well as `access_count`. `nx memory get --chosen` counts a read whatever the terminal and `--not-chosen` never counts one; both together is a usage error. Claude Code's Bash tool reports no terminal, so an agent's `nx memory get` is not chosen unless it passes `--chosen`. `memory_search`, the title list, the hooks and every other read stay unchosen.
