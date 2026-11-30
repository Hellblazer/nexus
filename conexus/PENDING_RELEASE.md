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
## Awaiting the next release (pinned: v8.5.12)

ONE PATH PER BULLET, on the bullet's FIRST line.

- `sn/hooks/scripts/subagent_start.py`: an agent type that is a plain file name has its Serena and Context7 sections dropped when its own `.claude/agents/<type>.md` (project, then user) denies the server in `disallowedTools`; the `conexus:` sets are unchanged, any failure falls back to them. Inert until the next client release moves the sn pin, nexus-y1ijm.4.
- `conexus/agents/architect-planner.md`: the `Mechanism` line no longer says the agent lacks the Agent tool: the caller orchestrates the chain and the agent dispatches nobody, nexus-y1ijm.2.
- `conexus/agents/code-review-expert.md`: the `Mechanism` line no longer says the agent lacks the Agent tool: the caller orchestrates the chain and the agent dispatches nobody, nexus-y1ijm.2.
- `conexus/agents/codebase-deep-analyzer.md`: the `Mechanism` line no longer says the agent lacks the Agent tool: the caller orchestrates the chain and the agent dispatches nobody, nexus-y1ijm.2.
- `conexus/agents/debugger.md`: the `Mechanism` line no longer says the agent lacks the Agent tool: the caller orchestrates the chain and the agent dispatches nobody, nexus-y1ijm.2.
- `conexus/agents/deep-analyst.md`: the `Mechanism` line no longer says the agent lacks the Agent tool: the caller orchestrates the chain and the agent dispatches nobody, nexus-y1ijm.2.
- `conexus/agents/developer.md`: the Agent-tool claims (`When to Delegate`, `Mechanism`, `Completion Protocol`) say the agent holds the tool and dispatch stays the caller's job, and the stranded-turn rule hands back through SubagentHandback where it exists, nexus-y1ijm.2.
- `conexus/agents/substantive-critic.md`: the `Mechanism` line no longer says the agent lacks the Agent tool: the caller orchestrates the chain and the agent dispatches nobody, nexus-y1ijm.2.
- `conexus/skills/orchestration/SKILL.md`: the Review Gate no longer says the reviewers cannot dispatch; they do not dispatch each other and the caller drives the gate, nexus-y1ijm.2.
- `conexus/skills/peer-messaging/SKILL.md`: a dispatched agent reports through SubagentHandback where it has the tool, else SendMessage, nexus-y1ijm.2.
- `conexus/hooks/scripts/routing/subagent_git_write_requires_orchestrator.py`: the strict-mode deny says to stop and hand back to the caller, and that hiding a denied command behind a symlink, script or wrapper is a violation (it said rephrase); the hand-back advice names SubagentHandback first, nexus-y1ijm.2.

## Deferred to the next client release
