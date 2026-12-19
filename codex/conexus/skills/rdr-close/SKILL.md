---
name: rdr-close
description: "Use when an RDR is done — close it with optional post-mortem, bead status gate, and T3 archival"
---

This skill is long, and Codex shows only the start of a long skill file, so its full text is in these files, which sit in the directory that contains this SKILL.md (the `<path>` line above this text gives this SKILL.md's path): `full-skill-1.md`, `full-skill-2.md`, `full-skill-3.md`. Read every part, in that order, from the first line to the last, with a shell command of its own for each, such as `cat <that directory>/full-skill-1.md`, before you act on this skill. Never read two parts in one command: the tool cuts a long output. Each part starts with `Part k of 3 of rdr-close` and ends with `Next: full-skill-<k+1>.md`, or with `End of skill rdr-close` for the last. Output that begins with `Warning: truncated output`, or that does not end with that last line, is cut: read the part again in line ranges, such as `sed -n '1,100p' <file>`, then 101 to 200, and so on. If you cannot read every part, or a part still shows a truncation marker, stop and tell the user, or, as a spawned child with no user, report it as your result: take no action this skill describes (no write, send, push, delete, install or Nexus claim or acknowledge). Do not act on the description alone.

Hard stops, which hold whatever else you read (they are repeated in the full text):

- Dispatch the closing critic with a fixed-shape relay: the RDR id and the standard input artifacts only, never a summary of what
  was built, what diverged or what the user intends.
- A `partial` critic verdict blocks closing as Implemented unless the user states an explicit override reason; record the override.
  If the verdict cannot be read, or the dispatch fails, ask the user whether to proceed without a critique and wait for the answer.
- Flip an RDR's status only with `nx rdr set-status`, never by hand-editing the `status:` line.
- Do not close beads automatically: the human decides which beads to close, and you do not go on until the user confirms the gate.
- Reindex only the one target file (`nx index rdr <path>`), never the whole-corpus form.
