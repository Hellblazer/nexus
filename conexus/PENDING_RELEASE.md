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
## Awaiting the next release (pinned: v8.6.0)

ONE PATH PER BULLET, on the bullet's FIRST line.

- `conexus/skills/tutorial/SKILL.md`: new `tutorial` skill: the start-order loop, rules, progress note and cleanup guards, team lessons, agent-delegating sections (RDR-262 Phase 1); the `rdr` argument, its note project and guard changes (RDR-263 Phase 1)
- `conexus/skills/tutorial/lessons/01-setup-and-tiers.md`: lesson 1, setup check and the three tiers (RDR-262 Phase 1)
- `conexus/skills/tutorial/lessons/02-memory-in-practice.md`: lesson 2, memory in practice (RDR-262 Phase 1)
- `conexus/skills/tutorial/lessons/03-agents-and-a-shared-brief.md`: lesson 3, agents and a shared brief (RDR-262 Phase 1)
- `conexus/skills/tutorial/lessons/04-a-second-session-and-mail.md`: lesson 4, a second session and mail (RDR-262 Phase 1)
- `conexus/skills/tutorial/lessons/05-the-board-and-asks.md`: lesson 5, the board and asks (RDR-262 Phase 1)
- `conexus/skills/tutorial/lessons/06-guardrails.md`: lesson 6, guardrails: the sandbox, a temporary repository and the strictest-wins settings rule (RDR-262 Phase 1)
- `conexus/skills/tutorial/lessons/07-review-discipline.md`: lesson 7, review discipline: two reviewer agents on an exercise input (RDR-262 Phase 1); a link to `/conexus:tutorial rdr` (RDR-263 Phase 1)
- `conexus/skills/tutorial/lessons/08-team-lessons.md`: lesson 8, team lessons from `.nexus/tutorial/`, and removing the sandbox (RDR-262 Phase 1)
- `conexus/registry.yaml`: `tutorial` under `standalone_skills` (RDR-262 Phase 1); one trigger for learning the RDR loop (RDR-263 Phase 1)
- `conexus/README.md`: skill count 40 to 41 (RDR-262 Phase 1)
- `conexus/skills/rdr-close/SKILL.md`: the Step 4 reindex check resolves the RDR file from `$RDR_DIR` in any of the three file-name styles (one match or stop), stops on an empty diff instead of skipping, drops the diff's file headers, and its key filter accepts hyphenated and empty-valued keys (`reviewed-by`, a blank `accepted_date:`), so a frontmatter-only close prints nothing and skips the reindex; the Abandoned and Superseded flows use the same resolved file
- `conexus/skills/tutorial/rdr/TRACK.md`: the `rdr` track of the tutorial: lesson ids and file names, pick rule, progress-note line, sandbox bounds, paid steps (RDR-263 Phase 1)
- `conexus/skills/tutorial/rdr/fixtures/greet`: the toy program of the `rdr` track, which cuts its greeting at 40 characters (RDR-263 Phase 1)
- `conexus/skills/tutorial/rdr/fixtures/vendor/split_lines`: the vendored helper that lesson 2's spike runs (RDR-263 Phase 1)
- `conexus/skills/tutorial/rdr/fixtures/draft-001.md`: the draft RDR body that lesson 1b writes, with the planted contradiction (RDR-263 Phase 1)
- `conexus/skills/tutorial/rdr/fixtures/lesson2-key-discoveries.md`: the two Key Discoveries entries that lesson 2 appends (RDR-263 Phase 1)
- `conexus/skills/tutorial/rdr/fixtures/critique-001-r1.md`: the labelled round-1 fixture critique, with one Critical (RDR-263 Phase 1)
- `conexus/skills/tutorial/rdr/fixtures/critique-001-r2.md`: the labelled round-2 fixture critique, with no Critical (RDR-263 Phase 1)
- `conexus/skills/tutorial/rdr/fixtures/fixture-002.md`: the fixture copy of the toy RDR for lessons 6 and 7, with `reviewed-by: self` (RDR-263 Phase 1)
- `conexus/skills/tutorial/rdr/fixtures/critique-002-r1.md`: the labelled round-1 fixture critique of the fixture copy, with no Critical (RDR-263 Phase 1)
- `conexus/skills/tutorial/rdr/01a-bootstrap.md`: lesson 1a of the `rdr` track: the practice repository, the by-hand bootstrap, and the restart (RDR-263 Phase 1)
- `conexus/skills/tutorial/rdr/01b-the-practice-repository.md`: lesson 1b: the two-name and empty-project guard, then RDR 001 from the shipped draft (RDR-263 Phase 1)
- `conexus/skills/tutorial/rdr/02-research.md`: lesson 2: a spike and an assumed finding, recorded with `rdr-research` (RDR-263 Phase 1)
- `conexus/skills/tutorial/rdr/03-the-gate.md`: lesson 3: the gate's free layers, the fixture critique or one paid critic run, and the verdict (RDR-263 Phase 1)
- `conexus/skills/tutorial/rdr/04-fix-the-findings.md`: lesson 4: the pre-edit research entry, the one-site fix and its commit (RDR-263 Phase 1)
- `conexus/skills/tutorial/rdr/05-fix-check-and-regate.md`: lesson 5: the fix check and the round-2 re-gate, free or on four named yeses (RDR-263 Phase 1)
- `conexus/skills/tutorial/rdr/06-accept.md`: lesson 6: accept on the fixture copy, with the planning handoff declined and its chain printed (RDR-263 Phase 1)
- `conexus/skills/tutorial/rdr/07-close-and-cleanup.md`: lesson 7: the Abandoned close with its diff check, then cleanup (RDR-263 Phase 1)

## Deferred to the next client release
- `conexus/skills/mailbox/SKILL.md`: the template line says `session` is retired with `instance` (client stopped sending it in v8.6.0, the engine refuses it); deferred because the bead straddles `service/`: it ships with the engine half at the next paired release (RDR-253 Phase 2 step 7, nexus-hczdo.2.1)
