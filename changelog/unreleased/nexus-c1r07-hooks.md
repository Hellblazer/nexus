### Fixed

- **The index git hooks run `nx index repo` on an account that has no `~/.config/nexus` yet.** The log redirect failed, so the indexer never started; the hook now makes the directory first, and indexes without a log when it cannot write one (nexus-c1r07). Run `nx hooks update <repo>` or `nx upgrade` to refresh installed hooks.
- **The index git hooks no longer print `disown: not found` on Linux.** `/bin/sh` is dash on Debian and Ubuntu, which has no `disown`, so every commit printed the error and the hook exited 127 (nexus-c1r07).
