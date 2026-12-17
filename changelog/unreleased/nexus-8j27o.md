### Changed

- Codex Desktop mailbox wakes show one short automated notice. The installed Conexus session hook supplies the mailbox procedure and asks for a brief confirmation after a reply succeeds (nexus-8j27o).
- After upgrading, stop any running `nx codex wake` watcher, restart Codex Desktop, run one normal turn in the receiving thread, run `nx codex wake --check`, and start the watcher again. A watcher started before the upgrade keeps sending the old notice. A second watcher for a thread is refused with the first one's pid and `nx` version (nexus-8j27o).
- Nexus uses the bundled Codex CLI for plugin updates when available, even if another `codex` is on `PATH`. `nx codex wake --check` reports whether the SessionStart hook ran for the receiving thread from the installed plugin and `nx`; it does not show the model follows the procedure. Exercised on Codex Desktop on macOS (nexus-8j27o).
