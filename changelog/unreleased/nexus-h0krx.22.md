### Changed

- When the subagent git guard denies a git command whose working directory is the main checkout and whose text has no `cd` and no `-C`, the deny text now says that a `cd` made in an earlier Bash call does not carry over in a subagent, so the command would run in the main checkout, and to use `git -C <worktree>` or `cd <worktree> && git` in one call. A command that has its own `cd` or `-C` keeps the older text. The guard still denies in both cases (nexus-h0krx.22).
