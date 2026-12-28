### Fixed

- **`claude-restart-sessions` no longer loses a long launch command.** The pane is typed a short line that sources
  a private file holding the command. Typed whole into a shell that was still starting, a command over 1,024 bytes
  was cut on macOS and claude never started (nexus-qu0om). The restart log, which records each command, is now readable by its owner only.
