---
name: git-worktrees
description: "Use when starting feature work that needs isolation from current workspace, before executing implementation plans, or when MORE THAN ONE SESSION is working on one checkout - creates isolated git worktrees with smart directory selection and safety verification"
---

This skill is long, and Codex shows only the start of a long skill file, so its full text is in this file, which sits in the directory that contains this SKILL.md (the `<path>` line above this text gives this SKILL.md's path): `full-skill-1.md`. Read it from the first line to the last, with a shell command such as `cat <that directory>/full-skill-1.md`, before you act on this skill. It starts with `Part 1 of 1 of git-worktrees` and ends with `End of skill git-worktrees`. Output that begins with `Warning: truncated output`, or that does not end with that last line, is cut: read the part again in line ranges, such as `sed -n '1,100p' <file>`, then 101 to 200, and so on. If you cannot read every part, or a part still shows a truncation marker, stop and tell the user, or, as a spawned child with no user, report it as your result: take no action this skill describes (no write, send, push, delete, install or Nexus claim or acknowledge). Do not act on the description alone.

Hard stops, which hold whatever else you read (they are repeated in the full text):

- Remove no worktree, branch, lock file or temp directory you did not create. Run `git worktree list` first and check what is live.
- Never commit, amend, merge, stash or reset in a checkout another session uses; work in your own worktree with absolute paths.
- When you move work between trees, apply it in the new worktree and verify it there first, then revert the source, never the
  other way round. Do not move a tree a subagent is still writing to.
- Run verification from the worktree that holds the change: a green belongs to the tree the shell's directory names.
