### Added

- **A session that keeps a threads board is reminded to clear a `needs_sam:` line once you answer.** On each prompt you type, if the session's own board entry still has a `needs_sam:` line, the session gets one line naming the thread and the text. It says to clear the line with `memory_put` (`needs_sam: none`) if your message answers it, and to answer or close the ask the line names. It prints nothing when the session has no board entry or no such line, and it reads one T2 entry within a two-second budget. `board_reminder: false` in `~/.config/nexus/conexus.json` turns it off (`docs/settings.md`).

### Changed

- **A `needs_sam:` line is meant to name an open ask (`needs_sam: ask <id>`).** SessionStart now lists the lines in your board entry that name none, and the legacy group of `nx ask list` says the same, so free text no longer sits on the board after the answer has come. What the console and the tmux status treat as a need is unchanged.
