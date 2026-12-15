### Fixed

- **The session-start `nx upgrade --auto` regenerates the opt-in worktree-developer agent when the installed plugins have moved.** Only an interactive `nx upgrade` did, so a plugin Claude Code updated by itself left `~/.claude/agents/worktree-developer.md` one release behind until `nx doctor` flagged it (8.8.0 shakedown). An agent never installed stays absent.
