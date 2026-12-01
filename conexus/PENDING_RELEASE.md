# Pending release: plugin changes that are NOT live yet

`.claude-plugin/marketplace.json` pins `plugins[].source.ref` to an immutable
release tag. Claude Code loads this plugin's hooks, commands, skills, and agents
from **that tag**, not from your working tree. So every change below is merged
on `develop` and **inert in every running session** until the next release ships
and users install it.

This file is the acknowledgement ledger for that gap. It exists because the gap
is otherwise invisible: on 2026-07-25 a subagent ran `git stash -u` in a shared
tree and the guard that covers exactly that verb did not fire, because the
coverage had landed hours earlier and the installed plugin was still `v6.18.1`.
Three guards had been merged, closed as "mechanized", and were protecting
nothing.

**Rules, enforced by `tests/test_plugin_release_drift_ledger.py`:**

- Every file under the behavioural surface that differs from the pinned tag MUST
  be listed here. Adding a guard without declaring it fails the suite.
- When a release ships and the pin advances, drift goes to zero and this list
  MUST be emptied. A stale entry also fails the suite, so the ledger cannot
  quietly become fiction.
- Do NOT "fix" a failure by deleting entries. The entry is the honest statement
  that the thing is not yet live.

**Do not use this to justify skipping a release.** If a guard matters enough to
mechanize, it matters enough to ship.

**Deferring a straddling entry (nexus-2x3qy, nexus-rbmja.10).** A plugin-only
release cherry-picks commits from `develop` onto a branch off the last client
tag (`release` skill, "Plugin-only fast lane"). The eligibility gate reads the
bead ids named in those commits and refuses the release when any other commit
on `origin/develop` since the tag that names the same bead touches a path the
lane does not ship (`src/`, `service/`, `scripts/`, `.github/`, `mcpb/`,
`conexus/plans/`, `conexus/daemon/`, release machinery under `tests/`, and so
on). Attribution is by commit message, matched on the whole bead id, so a
commit that does not name its bead is not seen by that check. To keep a
straddling entry out of the release, move it under
`## Deferred to the next client release` below and do not cherry-pick its
commits, so the whole bead ships together at the next normal release. A
deferred entry is exempt from the release-window "ledger must be empty" rule
above -- still declared there is correct, not stale -- and stays exactly where
it is until moved back deliberately.

---
## Awaiting the next release (pinned: v8.5.13)

ONE PATH PER BULLET, on the bullet's FIRST line.

- `conexus/hooks/scripts/routing/_git_target.py`: the row A deny text says the target counts as a main checkout, not a linked worktree, and adds "do not reword or reroute"; message only, no decision changes. Inert until the next client release moves the conexus pin, nexus-h0krx.1.
- `conexus/hooks/scripts/routing/_git_target_oracle.py`: the oracle's routing line carries event, changed, old_scan, a tail-capped primary (120 characters; `oracle.log` keeps it whole) and the long candidate command last (the routing log cuts at 300 characters); a call it could not watch (no resolver, session, primary or account home, a git command that exits non-zero, a failed `oracle.log` append) logs one `target:oracle_error` line and stores no snapshot, so the change is found again; the SubagentStop comparison also writes its candidate line to the routing log. Log lines and snapshot bookkeeping only, no decision changes. Inert until the next client release moves the conexus pin, nexus-h0krx.2.
- `conexus/hooks/scripts/routing/_git_target_gate.py`: under `target` and `strict`, a row A denial's routing-log reason also names the denied checkout (`commit [target: <path>]`, a long path keeps its last 97 characters); log line only, the deny text and decisions are unchanged. Inert until the next client release moves the conexus pin, nexus-h0krx.2.
- `conexus/hooks/scripts/routing/subagent_git_write_requires_orchestrator.py`: a crash of the `target` rule logs one routing line (`<mode>:target_deny_CRASH` when the command has a git word and is denied, `<mode>:target_crash_allow` when it is allowed); log line only, the decision and the deny text are unchanged. Inert until the next client release moves the conexus pin, nexus-h0krx.2.

## Deferred to the next client release
