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
## Awaiting the next release (pinned: v8.5.14)

ONE PATH PER BULLET, on the bullet's FIRST line.

- `conexus/agents/architect-planner.md`: the body opens with one line telling the agent to run the Agent protocol's start-of-work reads (T3 search, T2 memory_search, T1 scratch search) before substantive work. It pairs with the SubagentStart hook's T1 wording (src/nexus/hooks/subagent_start.py) and ships with the client release that carries it, nexus-y1ijm.4.

- `conexus/agents/code-review-expert.md`: the body opens with one line telling the agent to run the Agent protocol's start-of-work reads (T3 search, T2 memory_search, T1 scratch search) before substantive work. Its RECOVER line also exempts an independent reviewer from the T1 search and says what an exempt reviewer does with an incomplete brief. It pairs with the SubagentStart hook's T1 wording (src/nexus/hooks/subagent_start.py) and ships with the client release that carries it, nexus-y1ijm.4.

- `conexus/agents/codebase-deep-analyzer.md`: the body opens with one line telling the agent to run the Agent protocol's start-of-work reads (T3 search, T2 memory_search, T1 scratch search) before substantive work. It pairs with the SubagentStart hook's T1 wording (src/nexus/hooks/subagent_start.py) and ships with the client release that carries it, nexus-y1ijm.4.

- `conexus/agents/debugger.md`: the body opens with one line telling the agent to run the Agent protocol's start-of-work reads (T3 search, T2 memory_search, T1 scratch search) before substantive work. It pairs with the SubagentStart hook's T1 wording (src/nexus/hooks/subagent_start.py) and ships with the client release that carries it, nexus-y1ijm.4.

- `conexus/agents/deep-analyst.md`: the body opens with one line telling the agent to run the Agent protocol's start-of-work reads (T3 search, T2 memory_search, T1 scratch search) before substantive work. It pairs with the SubagentStart hook's T1 wording (src/nexus/hooks/subagent_start.py) and ships with the client release that carries it, nexus-y1ijm.4.

- `conexus/agents/deep-research-synthesizer.md`: the body opens with one line telling the agent to run the Agent protocol's start-of-work reads (T3 search, T2 memory_search, T1 scratch search) before substantive work. It pairs with the SubagentStart hook's T1 wording (src/nexus/hooks/subagent_start.py) and ships with the client release that carries it, nexus-y1ijm.4.

- `conexus/agents/developer.md`: the body opens with one line telling the agent to run the Agent protocol's start-of-work reads (T3 search, T2 memory_search, T1 scratch search) before substantive work. It pairs with the SubagentStart hook's T1 wording (src/nexus/hooks/subagent_start.py) and ships with the client release that carries it, nexus-y1ijm.4.

- `conexus/agents/strategic-planner.md`: the body opens with one line telling the agent to run the Agent protocol's start-of-work reads (T3 search, T2 memory_search, T1 scratch search) before substantive work. It pairs with the SubagentStart hook's T1 wording (src/nexus/hooks/subagent_start.py) and ships with the client release that carries it, nexus-y1ijm.4.

- `conexus/agents/substantive-critic.md`: the body opens with one line telling the agent to run the Agent protocol's start-of-work reads (T3 search, T2 memory_search, T1 scratch search) before substantive work. Its RECOVER line also exempts an independent reviewer from the T1 search and says what an exempt reviewer does with an incomplete brief. It pairs with the SubagentStart hook's T1 wording (src/nexus/hooks/subagent_start.py) and ships with the client release that carries it, nexus-y1ijm.4.

- `conexus/agents/test-validator.md`: the body opens with one line telling the agent to run the Agent protocol's start-of-work reads (T3 search, T2 memory_search, T1 scratch search) before substantive work. Its RECOVER line also exempts an independent reviewer from the T1 search and says what an exempt reviewer does with an incomplete brief, and a new acceptance-bar section gives it the NO ACCEPTANCE BAR rule. It pairs with the SubagentStart hook's T1 wording (src/nexus/hooks/subagent_start.py) and ships with the client release that carries it, nexus-y1ijm.4.

- `conexus/resources/agent-shared/CONTEXT_PROTOCOL.md`: the T1 search steps (search order, sibling context, RECOVER) now exempt an independent reviewer whose brief says so, say what an exempt reviewer does with an incomplete brief, and state that the exception covers T1 only. It pairs with the SubagentStart hook's RECOVER sentence (src/nexus/hooks/subagent_start.py) and ships with the client release that carries it, nexus-y1ijm.4.

## Deferred to the next client release
