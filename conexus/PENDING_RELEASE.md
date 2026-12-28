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
## Awaiting the next release (pinned: v8.12.0)

ONE PATH PER BULLET, on the bullet's FIRST line.

- `conexus/hooks/hooks.json` — nexus-tkk8s.3, `continuation-check` runs on a resume as well as a startup, in its own group.
- `conexus/commands/continuation.md` — nexus-tkk8s.3, says resuming the writing session checks the file; nexus-7ulf8, uses the topic given by the user, and in a cloud session stores the handoff in T2 and answers with the command that reads it, or prints it in full when no other session can reach the service.
- `conexus/README.md` — nexus-tkk8s.3, the hook table row for the resume check; nexus-7ulf8, the preflight row names the SLOW state.
- `conexus/hooks/scripts/compact_checkpoint.py` — nexus-od6ju.3, the PreCompact checkpoint keeps the sections that arrived, names the missing ones, passes the continuation command a budget and deadline, and logs per-child timings.
- `conexus/hooks/scripts/_continuation_state.py` — nexus-od6ju.3, new: reads the continuation command's partial output, timings and present/missing sections for the checkpoint.
- `conexus/hooks/scripts/_run_tree.py` — nexus-od6ju.3, new: runs nx and ends its whole process tree at the limit (taskkill /T on Windows), keeping output that arrived.
- `conexus/hooks/scripts/settings_notice.py` — nexus-od6ju.3, its `nx settings --help` probe runs through _run_tree so it ends at its limit on Windows.
- `conexus/hooks/scripts/version_lockstep_hook.py` — nexus-od6ju.3, its `nx --version` probe runs through _run_tree.
- `conexus/hooks/scripts/version_lockstep_action.py` — nexus-od6ju.3, its `nx --version` probe runs through _run_tree.
- `codex/conexus/skill-files.json` — nexus-7ulf8, rendered from the continuation command above.
- `codex/conexus/skills/continuation/SKILL.md` — nexus-7ulf8, rendered from the continuation command above.
- `codex/conexus/skills/continuation/full-skill-1.md` — nexus-7ulf8, rendered from the continuation command above.

## Deferred to the next client release

