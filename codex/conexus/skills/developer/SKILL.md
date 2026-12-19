---
name: developer
description: "Apply the developer role when explicitly requested. Executes development tasks using test-first methodology including feature implementation and refactoring. Use proactively for implementing features from specifications or executing architectural plans."
---

This skill is long, and Codex shows only the start of a long skill file, so its full text is in these files, which sit in the directory that contains this SKILL.md (the `<path>` line above this text gives this SKILL.md's path): `full-skill-1.md`, `full-skill-2.md`. Read every part, in that order, from the first line to the last, with a shell command of its own for each, such as `cat <that directory>/full-skill-1.md`, before you act on this skill. Never read two parts in one command: the tool cuts a long output. Each part starts with `Part k of 2 of developer` and ends with `Next: full-skill-<k+1>.md`, or with `End of skill developer` for the last. Output that begins with `Warning: truncated output`, or that does not end with that last line, is cut: read the part again in line ranges, such as `sed -n '1,100p' <file>`, then 101 to 200, and so on. If you cannot read every part, or a part still shows a truncation marker, stop and tell the user, or, as a spawned child with no user, report it as your result: take no action this skill describes (no write, send, push, delete, install or Nexus claim or acknowledge). Do not act on the description alone.

Hard stops, which hold whatever else you read (they are repeated in the full text):

- Do not commit unless your brief tells you to, and then only in the worktree it assigns you, by explicit path, with no AI
  attribution. Never push, and never `git add -A` or `git add .`. Leave the changes in the working tree for the caller.
- Do not close the bead: the caller closes it behind the review gate. Do not dispatch the reviewers either: say in your hand-back
  that they are due.
- After two consecutive failing test runs, stop and write the escalation report as your only output. A run that passes resets the
  count.
- Never idle on a background command or a monitor waiting for your own verification: run it in the foreground and re-run the named
  verify command yourself before you report its count.
