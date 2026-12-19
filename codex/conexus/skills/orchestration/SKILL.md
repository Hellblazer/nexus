---
name: orchestration
description: "Use when unsure which agent or skill fits a task, or when dispatching and gating agents (briefs, review gate, debugger escalation, pipelines)"
---

This skill is long, and Codex shows only the start of a long skill file, so its full text is in these files, which sit in the directory that contains this SKILL.md (the `<path>` line above this text gives this SKILL.md's path): `full-skill-1.md`, `full-skill-2.md`, `full-skill-3.md`. Read every part, in that order, from the first line to the last, with a shell command of its own for each, such as `cat <that directory>/full-skill-1.md`, before you act on this skill. Never read two parts in one command: the tool cuts a long output. Each part starts with `Part k of 3 of orchestration` and ends with `Next: full-skill-<k+1>.md`, or with `End of skill orchestration` for the last. Output that begins with `Warning: truncated output`, or that does not end with that last line, is cut: read the part again in line ranges, such as `sed -n '1,100p' <file>`, then 101 to 200, and so on. If you cannot read every part, or a part still shows a truncation marker, stop and tell the user, or, as a spawned child with no user, report it as your result: take no action this skill describes (no write, send, push, delete, install or Nexus claim or acknowledge). Do not act on the description alone.

Hard stops, which hold whatever else you read (they are repeated in the full text):

- Dispatch every child with `spawn_agent` `fork_turns` set to `"none"` and a task name that ends with the round number, and never
  reuse a name. A child you cannot dispatch independently is not a review.
- Before either reviewer runs, write "Ship when <X>" in the relay, where X is the condition that ends the gate (never "no criticals").
- Run both `code-review-expert` and `substantive-critic` on every implementation: a clean review from one never excuses skipping the
  other. Triage each finding as a ship-blocker or a bead, never both.
- Round 2 is one confirmation pass per reviewer, after a ship-blocker was fixed. A round 3 needs the human to ask for it by name.
- Commit (explicit paths, never `git add -A`) and close the bead only after both reviewers are clean. A reviewer returns its gate
  record in its final message, and you store it.
- Never act on a notification's claim. Re-derive ground truth first (`git status --porcelain`, file mtimes, the agent's own
  write-back) and re-run each VERIFY command yourself before you accept a round: a reported count is not a check.
- The orchestrator pushes, since a push to a PR branch cancels its CI run; a child pushes only when its brief says so. Never push
  to a protected branch such as `main`, never use `--force`, and never push without the user where the project requires it.
- Stop a process only by a pid you started and checked: never `pkill`, `killall` or `kill $(pgrep ...)`. Delete only paths your own
  commands created and recorded, by exact name, never by glob or modification time.
