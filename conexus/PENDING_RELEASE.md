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
## Awaiting the next release (pinned: v8.10.10)

ONE PATH PER BULLET, on the bullet's FIRST line.

- `conexus/hooks/scripts/_audience.py`: `subagent_git` has one value, `seatbelt`; `strict` and `target` are a settings problem, and the mode and host-list readers are gone (nexus-h0krx.3)
- `conexus/hooks/scripts/compact_checkpoint.py`: its copy of the settings problem record drops the forced-strict field (nexus-h0krx.3)
- `conexus/hooks/scripts/nx_hook_shim.py`: the git-target comparison at a subagent stop is gone (nexus-h0krx.3)
- `conexus/hooks/scripts/routing/_git_admit.py`: deleted with the `strict` and `target` modes (nexus-h0krx.3)
- `conexus/hooks/scripts/routing/_git_target.py`: deleted with the `strict` and `target` modes (nexus-h0krx.3)
- `conexus/hooks/scripts/routing/_git_target_gate.py`: deleted with the `strict` and `target` modes (nexus-h0krx.3)
- `conexus/hooks/scripts/routing/_git_target_oracle.py`: deleted with the `strict` and `target` modes (nexus-h0krx.3)
- `conexus/hooks/scripts/routing/_git_target_parse.py`: deleted with the `strict` and `target` modes (nexus-h0krx.3)
- `conexus/hooks/scripts/routing/_git_target_resolver.py`: deleted with the `strict` and `target` modes (nexus-h0krx.3)
- `conexus/hooks/scripts/routing/_git_target_tables.py`: deleted with the `strict` and `target` modes (nexus-h0krx.3)
- `conexus/hooks/scripts/routing/_git_target_words.py`: deleted with the `strict` and `target` modes (nexus-h0krx.3)
- `conexus/hooks/scripts/routing/_lib.py`: a comment no longer names a deleted test (nexus-h0krx.3)
- `conexus/hooks/scripts/routing/_user_git_seatbelt.py`: docstring only: the seatbelt is the guard's only rule (nexus-h0krx.3)
- `conexus/hooks/scripts/routing/registry.yaml`: the git guard's entry describes the seatbelt alone and offers no escape (nexus-h0krx.3)
- `conexus/hooks/scripts/routing/subagent_git_write_requires_orchestrator.py`: the subagent git guard runs the seatbelt and reads no settings (nexus-h0krx.3)
- `conexus/resources/agent-shared/CONTEXT_PROTOCOL.md`: the advice on git after a `cd` no longer mentions the removed guard mode (nexus-h0krx.3)
- `codex/conexus/resources/agent-shared/CONTEXT_PROTOCOL.md`: the generated copy of the same (nexus-h0krx.3)
- `conexus/skills/tutorial/lessons/06-guardrails.md`: the lesson teaches the seatbelt and the one `subagent_git` value (nexus-h0krx.3)
- `codex/conexus/skills/tutorial/lessons/06-guardrails.md`: the generated copy of the same (nexus-h0krx.3)

## Deferred to the next client release

