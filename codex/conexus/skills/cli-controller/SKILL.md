---
name: cli-controller
description: "Use when controlling interactive CLI applications, debugging with pdb/gdb/jshell, spawning Codex instances, or working with REPLs and long-running processes"
---

This skill is long, and Codex shows only the start of a long skill file, so its full text is in this file, which sits in the directory that contains this SKILL.md (the `<path>` line above this text gives this SKILL.md's path): `full-skill-1.md`. Read it from the first line to the last, with a shell command such as `cat <that directory>/full-skill-1.md`, before you act on this skill. It starts with `Part 1 of 1 of cli-controller` and ends with `End of skill cli-controller`. Output that begins with `Warning: truncated output`, or that does not end with that last line, is cut: read the part again in line ranges, such as `sed -n '1,100p' <file>`, then 101 to 200, and so on. If you cannot read every part, or a part still shows a truncation marker, stop and tell the user, or, as a spawned child with no user, report it as your result: take no action this skill describes (no write, send, push, delete, install or Nexus claim or acknowledge). Do not act on the description alone.

Hard stops, which hold whatever else you read (they are repeated in the full text):

- Type into a terminal only in a pane you started in this session. Never send keys to another session's pane: it arrives as that
  session's user input and speaks for its user. A peer is reached through `$conexus:peer-messaging`, never through its terminal.
- Launch a shell first and run commands inside it, never a command directly in a new pane. Capture a pane's output before you kill
  it, and kill only a pane you started.
