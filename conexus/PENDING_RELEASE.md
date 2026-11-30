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
## Awaiting the next release (pinned: v8.5.11)

ONE PATH PER BULLET, on the bullet's FIRST line.

- `conexus/hooks/hooks.json`: registers the SubagentStart hook `hook_subagent_rules` (RDR-261 Phase 1 Step 4, nexus-y1ijm.2); inert until the next client release ships.

- `conexus/hooks/scripts/_audience.py`: the settings reader gains the subagent-rules keys (`subagent_rules`, `subagent_rules_agents`) and their protocol block (RDR-261 Phase 1 Step 1, nexus-y1ijm.2); inert until the next client release ships.

- `conexus/agents/architect-planner.md`: the body is cut to its keep-list: the shared Pre-flight, Post-flight and Tool Reference text is gone, because the SubagentStart hook's agent protocol block sends it once. It ships only with the client release that carries that block (src/nexus/hooks/subagent_start.py), never in a plugin-only cut, nexus-y1ijm.3.

- `conexus/agents/code-review-expert.md`: the body is cut to its keep-list: the shared Pre-flight, Post-flight and Tool Reference text is gone, because the SubagentStart hook's agent protocol block sends it once. It ships only with the client release that carries that block (src/nexus/hooks/subagent_start.py), never in a plugin-only cut, nexus-y1ijm.3.

- `conexus/agents/codebase-deep-analyzer.md`: the body is cut to its keep-list: the shared Pre-flight, Post-flight and Tool Reference text is gone, because the SubagentStart hook's agent protocol block sends it once. It ships only with the client release that carries that block (src/nexus/hooks/subagent_start.py), never in a plugin-only cut, nexus-y1ijm.3.

- `conexus/agents/debugger.md`: the body is cut to its keep-list: the shared Pre-flight, Post-flight and Tool Reference text is gone, because the SubagentStart hook's agent protocol block sends it once. It ships only with the client release that carries that block (src/nexus/hooks/subagent_start.py), never in a plugin-only cut, nexus-y1ijm.3.

- `conexus/agents/deep-analyst.md`: the body is cut to its keep-list: the shared Pre-flight, Post-flight and Tool Reference text is gone, because the SubagentStart hook's agent protocol block sends it once. It ships only with the client release that carries that block (src/nexus/hooks/subagent_start.py), never in a plugin-only cut, nexus-y1ijm.3.

- `conexus/agents/deep-research-synthesizer.md`: the body is cut to its keep-list: the shared Pre-flight, Post-flight and Tool Reference text is gone, because the SubagentStart hook's agent protocol block sends it once. It ships only with the client release that carries that block (src/nexus/hooks/subagent_start.py), never in a plugin-only cut, nexus-y1ijm.3.

- `conexus/agents/developer.md`: the body is cut to its keep-list: the shared Pre-flight, Post-flight and Tool Reference text is gone, because the SubagentStart hook's agent protocol block sends it once. It ships only with the client release that carries that block (src/nexus/hooks/subagent_start.py), never in a plugin-only cut, nexus-y1ijm.3.

- `conexus/agents/strategic-planner.md`: the body is cut to its keep-list: the shared Pre-flight, Post-flight and Tool Reference text is gone, because the SubagentStart hook's agent protocol block sends it once. It ships only with the client release that carries that block (src/nexus/hooks/subagent_start.py), never in a plugin-only cut, nexus-y1ijm.3.

- `conexus/agents/substantive-critic.md`: the body is cut to its keep-list: the shared Pre-flight, Post-flight and Tool Reference text is gone, because the SubagentStart hook's agent protocol block sends it once. It ships only with the client release that carries that block (src/nexus/hooks/subagent_start.py), never in a plugin-only cut, nexus-y1ijm.3.

- `conexus/agents/test-validator.md`: the body is cut to its keep-list: the shared Pre-flight, Post-flight and Tool Reference text is gone, because the SubagentStart hook's agent protocol block sends it once. It ships only with the client release that carries that block (src/nexus/hooks/subagent_start.py), never in a plugin-only cut, nexus-y1ijm.3.
- `conexus/skills/asks/SKILL.md`: a reply that changes any answer sends nothing, not even the asks it left unchanged and even when it also says to send; the skill echoes the whole revised set again and waits for confirmation. Text only, nexus-y1ijm.3.
- `conexus/hooks/scripts/_append_atomic.py`: the Windows append-only open goes through stdlib `_winapi.CreateFile` instead of ctypes `CreateFileW` (falling back to ctypes if `_winapi` is absent), about 14 ms less per hook process that appends a log on Windows (measured on qwent, py3.13, n=200), with the same FILE_APPEND_DATA handle and errors; the kernel32 prototypes are built once per process, and a failed CloseHandle no longer masks the open_osfhandle error. No bead (burn-down); wren, develop 7553bdded2, 85d4a63419 and c7cd233adc.

## Deferred to the next client release
