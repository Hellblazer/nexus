<!-- hard-stops -->
- Remove no worktree, branch, lock file or temp directory you did not create. Run `git worktree list` first and check what is live.
- Never commit, amend, merge, stash or reset in a checkout another session uses; work in your own worktree with absolute paths.
- When you move work between trees, apply it in the new worktree and verify it there first, then revert the source, never the
  other way round. Do not move a tree a subagent is still writing to.
- Run verification from the worktree that holds the change: a green belongs to the tree the shell's directory names.
<!-- /hard-stops -->
