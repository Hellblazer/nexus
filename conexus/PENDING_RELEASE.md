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
## Awaiting the next release (pinned: v8.10.3)

ONE PATH PER BULLET, on the bullet's FIRST line.

- `conexus/hooks/scripts/_audience.py`: the board reminder's audience gate (nexus-xmqr2)
- `conexus/hooks/scripts/_board_reminder.py`: the stale needs_sam reminder the mail hook runs on user prompts (nexus-xmqr2)
- `conexus/hooks/scripts/_interpreter.py`: reexec_if_needed takes needs_nexus for the reminder's guarded import (nexus-xmqr2)
- `conexus/hooks/scripts/mailbox_drain.py`: the mail hook runs the board reminder after it writes mail (nexus-xmqr2)
- `conexus/hooks/scripts/routing/_git_target.py`: the RDR-260 subagent git guard's rows: object writers pass from the primary, program-running variables and hidden settings deny there, a subagent's cd-less deny text (nexus-h0krx.19, nexus-h0krx.21, nexus-h0krx.22)
- `conexus/hooks/scripts/routing/_git_target_gate.py`: the forced-strict clause keeps its whole head inside the 400-byte deny cap (nexus-h0krx.22)
- `conexus/hooks/scripts/routing/_git_target_parse.py`: the reader re-reads the command word after a splice and marks an env -S naming GIT_DIR unresolved (nexus-h0krx.21)
- `conexus/hooks/scripts/routing/_git_target_tables.py`: the program-running variable table and the hash-object/stash create rows (nexus-h0krx.19, nexus-h0krx.21)
- `conexus/resources/agent-shared/CONTEXT_PROTOCOL.md`: the cd-and-git habit line for subagents (nexus-h0krx.7)
- `codex/conexus/resources/agent-shared/CONTEXT_PROTOCOL.md`: the codex render of the same line (nexus-h0krx.7)
- `codex/conexus/hooks/mail-wake.md`: the Codex Desktop wake procedure the SessionStart hook injects: claim, ack, release a backlog row, the authority list (nexus-8j27o)
- `codex/conexus/skills/mailbox/SKILL.md`: the Codex mailbox skill says the session start hook, not the wake notice, supplies the handling procedure (nexus-8j27o)
- `codex/conexus/skills/peer-messaging/SKILL.md`: the Codex peer-messaging skill, the same wording (nexus-8j27o)

## Deferred to the next client release
