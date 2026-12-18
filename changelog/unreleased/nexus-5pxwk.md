### Fixed

- **Continuous Desktop watchers now require `nx codex wake --idle-only`.** Add the flag to existing start commands to avoid stacking notices behind a busy turn. Use `--once` for a single signal without local session log access. The foreground watcher checks local turn events for the target thread and rechecks the mailbox before submitting a notice. Mail already drained during the turn needs no follow-up (nexus-5pxwk).
