---
name: continuation
description: "Write a handoff document under /tmp capturing session state, branch, beads, T2 entries, and next-step pointers. Chat response is `cat PATH`; user copies it and pastes after /clear to bootstrap the next session."
---

This skill is long, and Codex shows only the start of a long skill file, so its full text is in this file, which sits in the directory that contains this SKILL.md (the `<path>` line above this text gives this SKILL.md's path): `full-skill-1.md`. Read it from the first line to the last, with a shell command such as `cat <that directory>/full-skill-1.md`, before you act on this skill. It starts with `Part 1 of 1 of continuation` and ends with `End of skill continuation`. Output that begins with `Warning: truncated output`, or that does not end with that last line, is cut: read the part again in line ranges, such as `sed -n '1,100p' <file>`, then 101 to 200, and so on. If you cannot read every part, or a part still shows a truncation marker, stop and tell the user: take no Nexus write, send, claim or acknowledge. Do not act on the description alone.
