<!-- hard-stops -->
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
<!-- /hard-stops -->
