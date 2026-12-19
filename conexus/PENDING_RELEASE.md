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
## Awaiting the next release (pinned: v8.10.8)

ONE PATH PER BULLET, on the bullet's FIRST line.

- `conexus/skills/orchestration/SKILL.md`: Review Gate step 4 dispatches the confirmation pass at the fix commit, beside the fix's tests (nexus-88rql); the brief template says a dispatch hook copies the T1 entries a brief names and the `map` entries, shared brief text goes in one entry, the first agent puts a `map` entry of file:line sites, and a reviewer's hand-back is its record (nexus-k5dzn); a fix round reruns its reds and the tests the diff since the reviewed commit selects, and the full affected run (or the full suite without a selector) comes once on the tree you push or merge, a red there is fixed like any finding (nexus-88rql); the Review Gate says `ship_blockers` answers the bar and `outcome` is severity, and that some reviewer overlap is normal (nexus-5otj0, nexus-ky2je)
- `codex/conexus/skills/orchestration/full-skill-2.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs); a fix round reruns its reds and the tests the diff since the reviewed commit selects, and the full affected run (or the full suite without a selector) comes once on the tree you push or merge, a red there is fixed like any finding (nexus-88rql); the Review Gate says `ship_blockers` answers the bar and `outcome` is severity, and that some reviewer overlap is normal (nexus-5otj0, nexus-ky2je)
- `conexus/agents/code-review-expert.md`: the review agents never change or build in a tree they did not create, and run or break code in their own copy of the commit (nexus-0eqo9, nexus-vg31n)
- `conexus/agents/substantive-critic.md`: the review agents never change or build in a tree they did not create, and run or break code in their own copy of the commit (nexus-0eqo9, nexus-vg31n)
- `conexus/hooks/scripts/_resume_pointer.py`: bead ids whose prefix has a capital letter (`Luciferase-rfxk9`) are read (nexus-kekjy)
- `conexus/hooks/scripts/_session_facts.py`: bead ids whose prefix has a capital letter (`Luciferase-rfxk9`) are read (nexus-kekjy)
- `conexus/hooks/scripts/compact_checkpoint.py`: bead ids whose prefix has a capital letter (`Luciferase-rfxk9`) are read (nexus-kekjy); the board check names refs it could not read as written
- `codex/conexus/agents/nexus-code-review-expert.toml`: the review agents never change or build in a tree they did not create, and run or break code in their own copy of the commit (nexus-0eqo9, nexus-vg31n)
- `codex/conexus/agents/nexus-substantive-critic.toml`: the review agents never change or build in a tree they did not create, and run or break code in their own copy of the commit (nexus-0eqo9, nexus-vg31n)
- `codex/conexus/skills/code-review-expert/full-skill-2.md`: the review agents never change or build in a tree they did not create, and run or break code in their own copy of the commit (nexus-0eqo9, nexus-vg31n)
- `codex/conexus/skills/substantive-critic/full-skill-1.md`: the review agents never change or build in a tree they did not create, and run or break code in their own copy of the commit (nexus-0eqo9, nexus-vg31n)
- `codex/conexus/skills/substantive-critic/full-skill-2.md`: the parts split at a new place (the review agents never change or build in a tree they did not create, and run or break code in their own copy of the commit (nexus-0eqo9, nexus-vg31n))
- `conexus/agents/test-validator.md`: the review agents never change or build in a tree they did not create, and run or break code in their own copy of the commit (nexus-0eqo9, nexus-vg31n)
- `conexus/resources/agent-shared/CONTEXT_PROTOCOL.md`: the review agents never change or build in a tree they did not create, and run or break code in their own copy of the commit (nexus-0eqo9, nexus-vg31n)
- `codex/conexus/agents/nexus-test-validator.toml`: the review agents never change or build in a tree they did not create, and run or break code in their own copy of the commit (nexus-0eqo9, nexus-vg31n)
- `codex/conexus/resources/agent-shared/CONTEXT_PROTOCOL.md`: the review agents never change or build in a tree they did not create, and run or break code in their own copy of the commit (nexus-0eqo9, nexus-vg31n)
- `codex/conexus/skills/test-validator/full-skill-1.md`: the review agents never change or build in a tree they did not create, and run or break code in their own copy of the commit (nexus-0eqo9, nexus-vg31n)
- `codex/conexus/skills/test-validator/full-skill-2.md`: the review agents never change or build in a tree they did not create, and run or break code in their own copy of the commit (nexus-0eqo9, nexus-vg31n)
- `codex/conexus/skills/orchestration/full-skill-3.md`: the Codex copy of the orchestration skill's text on reading a reviewer's Verdict block (nexus-5otj0)
- `codex/conexus/skill-files.json`: checksums of the Codex skill parts changed above (nexus-0eqo9)


## Deferred to the next client release

