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
## Awaiting the next release (pinned: v8.7.0)

ONE PATH PER BULLET, on the bullet's FIRST line.

- `conexus/skills/tutorial/rdr/01a-bootstrap.md`: a new first step checks the storage service with `nx daemon service status` before anything needs it; the later steps are renumbered (nexus-c3y18.15.13)
- `conexus/skills/tutorial/rdr/01b-the-practice-repository.md`: the opening guard and the rdr-create step are reworded, the bootstrap commit uses its message exactly with no trailer, and the pass check allows the other docs/rdr files (nexus-c3y18.15.13)
- `conexus/skills/tutorial/rdr/02-research.md`: the two research records are added one at a time, never both `research_add` calls in one message (nexus-c3y18.15.13)
- `conexus/skills/tutorial/rdr/03-the-gate.md`: the draft commit before the gate uses its message exactly, with no trailer (nexus-c3y18.15.13)
- `conexus/skills/tutorial/rdr/04-fix-the-findings.md`: the fix commit uses its message exactly, with no trailer (nexus-c3y18.15.13)
- `conexus/skills/tutorial/rdr/06-accept.md`: the fixture commit uses its message exactly, with no trailer (nexus-c3y18.15.13)
- `conexus/skills/tutorial/rdr/07-close-and-cleanup.md`: cleanup runs without asking the learner for a yes, since every delete is guarded by the note's `created:` lines (nexus-c3y18.15.13)
- `conexus/skills/tutorial/rdr/TRACK.md`: the paid-steps sentence now says that lesson 3 asks the yes for the gate critic, that lesson 5 asks the opt-in for the fix check and then the re-gate, that a no takes the free path, and that no paid step runs without a yes (nexus-c3y18.15.13)

## Deferred to the next client release
