---
name: upgrade
description: "Use when a user wants to upgrade nexus, migrate an existing store onto the service stack, asks what upgrade steps their install needs, is blocked on a migration, or is holding an old/dormant install that may carry era debt"
---

This skill is long, and Codex shows only the start of a long skill file, so its full text is in these files, which sit in the directory that contains this SKILL.md (the `<path>` line above this text gives this SKILL.md's path): `full-skill-1.md`, `full-skill-2.md`. Read every part, in that order, from the first line to the last, with a shell command of its own for each, such as `cat <that directory>/full-skill-1.md`, before you act on this skill. Never read two parts in one command: the tool cuts a long output. Each part starts with `Part k of 2 of upgrade` and ends with `Next: full-skill-<k+1>.md`, or with `End of skill upgrade` for the last. Output that begins with `Warning: truncated output`, or that does not end with that last line, is cut: read the part again in line ranges, such as `sed -n '1,100p' <file>`, then 101 to 200, and so on. If you cannot read every part, or a part still shows a truncation marker, stop and tell the user, or, as a spawned child with no user, report it as your result: take no action this skill describes (no write, send, push, delete, install or Nexus claim or acknowledge). Do not act on the description alone.

Hard stops, which hold whatever else you read (they are repeated in the full text):

- The user restarts the engine, never you. Do not set `NX_DATA_MOVE_SLEEP_MS` for the user, and do not run `uv tool upgrade
  conexus` or `uv tool install --force conexus` to upgrade: use `nx upgrade`. Never run the pin's `nx guided-upgrade
  --service-url ...` or aim it at a managed endpoint.
- Never accept a `retire_keys_sweep` residue: a standing one defers the sweep. Give the user the counts (`nx t3 retire-keys
  --tenant T`) and what accepting each loses; the decision is theirs, never a pasted command, and never answer on their behalf.
- Never drop or weaken a chash length CHECK constraint to force an upsert; report it instead.
