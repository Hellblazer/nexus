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
## Awaiting the next release (pinned: v8.10.5)

ONE PATH PER BULLET, on the bullet's FIRST line.

- `conexus/hooks/scripts/_audience.py`: the board reminder's audience gate (nexus-xmqr2)
- `conexus/hooks/scripts/_board_reminder.py`: the stale needs_sam reminder the mail hook runs on user prompts (nexus-xmqr2)
- `conexus/hooks/scripts/_interpreter.py`: reexec_if_needed takes needs_nexus for the reminder's guarded import (nexus-xmqr2)
- `conexus/hooks/scripts/mailbox_drain.py`: the mail hook runs the board reminder after it writes mail (nexus-xmqr2)
- `conexus/hooks/scripts/_tuple_sender.py`: the sender-lookup time budget is the named constant SENDER_LOOKUP_S, still 0.5 s (nexus-c6t9v.2.10)
- `conexus/skills/orchestration/SKILL.md`: Review Gate step 4 dispatches the confirmation pass at the fix commit, beside the fix's tests (nexus-88rql)

## Deferred to the next client release

- `conexus/skills/upgrade/SKILL.md`: the pre-Postgres section says nothing treats leftover files as a migration signal, and drops the stranded banner and its acknowledge command (nexus-uy54u)
- `codex/conexus/skills/mailbox/SKILL.md` documents idle-only wake delivery and checking for pending mail after a restart (nexus-5pxwk).
- `codex/conexus/skills/peer-messaging/SKILL.md` explains how to rearm with catch-up and verify a reply after an upgrade (nexus-5pxwk).
- `codex/conexus/skills/upgrade/SKILL.md`: the Codex render of the same upgrade skill change (nexus-uy54u)
- `codex/conexus/agents/nexus-code-review-expert.toml`: the reviewer starts its final message with the exact line review-check printed; the reviewer writes no Nexus record and says which of its writes are attributable, and its parent stores the record (nexus-c6t9v.2.10, nexus-c6t9v.2.18)
- `codex/conexus/agents/nexus-substantive-critic.toml`: the reviewer starts its final message with the exact line review-check printed; the reviewer writes no Nexus record and says which of its writes are attributable, and its parent stores the record (nexus-c6t9v.2.10, nexus-c6t9v.2.18)
- `codex/conexus/skills/code-review-expert/SKILL.md`: the reviewer starts its final message with the exact line review-check printed; the reviewer writes no Nexus record and says which of its writes are attributable, and its parent stores the record (nexus-c6t9v.2.10, nexus-c6t9v.2.18)
- `codex/conexus/skills/substantive-critic/SKILL.md`: the reviewer starts its final message with the exact line review-check printed; the reviewer writes no Nexus record and says which of its writes are attributable, and its parent stores the record (nexus-c6t9v.2.10, nexus-c6t9v.2.18)
- `codex/conexus/skills/review-code/SKILL.md`: review-collect takes --revision; HOLD names an unchecked reviewer, and the remedy swaps a new reviewer into the roster; the reviewer writes no Nexus record and says which of its writes are attributable, and its parent stores the record (nexus-c6t9v.2.10, nexus-c6t9v.2.18)
- `codex/conexus/skills/substantive-critique/SKILL.md`: review-collect takes --revision; HOLD names an unchecked reviewer, and the remedy swaps a new reviewer into the roster; the reviewer writes no Nexus record and says which of its writes are attributable, and its parent stores the record (nexus-c6t9v.2.10, nexus-c6t9v.2.18)
- `codex/conexus/skills/rdr-gate-checklist/SKILL.md`: review-collect takes --revision; HOLD names an unchecked reviewer, and the remedy swaps a new reviewer into the roster; the reviewer writes no Nexus record and says which of its writes are attributable, and its parent stores the record (nexus-c6t9v.2.10, nexus-c6t9v.2.18)
- `codex/conexus/skills/orchestration/SKILL.md`: a Codex reviewer writes no Nexus record, so the parent stores it with its role (nexus-c6t9v.2.18)
- `codex/conexus/skills/orchestration/reference.md`: a Codex reviewer writes no Nexus record, so the parent stores it with its role (nexus-c6t9v.2.18)
- `codex/conexus/skills/rdr-fix-checklist/SKILL.md`: a Codex reviewer writes no Nexus record, so the parent stores it with its role (nexus-c6t9v.2.18)
- `conexus/hooks/scripts/routing/_git_target.py`: the subagent git guard denies a command when a word the shell fills in ("$@", an array, $(...), a variable) may supply a flag, and reads sudo -D/--chdir/-R as a directory change (nexus-h0krx.14, .15, .17)
- `conexus/hooks/scripts/routing/_git_target_parse.py`: the guard reads eval, source, . and zsh -c text as commands, skips heredoc bodies only when the opener is real, and treats a glob or expansion command word followed by options as git (nexus-h0krx.16, .18)
- `conexus/hooks/scripts/routing/_git_target_tables.py`: the guard's option tables: sudo's directory options, and -n valued only for log, rev-list, show and whatchanged (nexus-h0krx.14, .17)
- `conexus/hooks/scripts/routing/_git_target_words.py`: new module; decides whether a shell word can supply a flag, and lists the read-only git commands whose substitutions print data (nexus-h0krx.14, .15)
