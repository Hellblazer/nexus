### Fixed

- **Use `nx codex wake --idle-only` to avoid stacking mail notices behind a busy Desktop turn.** The foreground watcher checks local turn events for the target thread and rechecks the mailbox before submitting a notice. Mail already drained during the turn needs no follow-up (nexus-5pxwk).
