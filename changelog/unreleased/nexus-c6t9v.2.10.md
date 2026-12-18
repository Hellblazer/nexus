### Fixed

- **`nx codex review-collect` holds a review whose target check never finished instead of reporting DONE.** A reviewer's final message with a `## Verdict` block but neither a `TARGET_OK` nor a `TARGET_MISMATCH` line at the start of a line is now `HOLD`, and a second line names the child and the missing check so the parent can rerun `nx codex review-check`. A slow `git` under the macOS sandbox could make the check outlast its yield while the verdict still read as clean. The brief now asks the child to start its final message with the line the check printed (nexus-c6t9v.2.10).
