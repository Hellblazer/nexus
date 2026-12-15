### Fixed

- **The unattended generated-agent refresh leaves a hand-written agent alone, writes atomically, and says what failed.** Under `nx upgrade --auto` a `worktree-developer.md` without the generated marker is reported and not overwritten; the file is replaced through a temp file and `os.replace`; a read-only agents directory now reports "could not write <path>" without a traceback at every session start, instead of "could not check"; and `--auto` sends the step's lines to stderr, where the session-start log keeps them (8.8.0 shakedown).
