<!-- hard-stops -->
- Do not commit unless your brief tells you to, and then only in the worktree it assigns you, by explicit path, with no AI
  attribution. Never push, and never `git add -A` or `git add .`. Leave the changes in the working tree for the caller.
- Do not close the bead: the caller closes it behind the review gate. Do not dispatch the reviewers either: say in your hand-back
  that they are due.
- After two consecutive failing test runs, stop and write the escalation report as your only output. A run that passes resets the
  count.
- Never idle on a background command or a monitor waiting for your own verification: run it in the foreground and re-run the named
  verify command yourself before you report its count.
<!-- /hard-stops -->
