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
## Awaiting the next release (pinned: v8.10.6)

ONE PATH PER BULLET, on the bullet's FIRST line.

- `conexus/hooks/scripts/_audience.py`: the board reminder's audience gate (nexus-xmqr2)
- `conexus/hooks/scripts/_board_reminder.py`: the stale needs_sam reminder the mail hook runs on user prompts (nexus-xmqr2)
- `conexus/hooks/scripts/_interpreter.py`: reexec_if_needed takes needs_nexus for the reminder's guarded import (nexus-xmqr2)
- `conexus/hooks/scripts/mailbox_drain.py`: the mail hook runs the board reminder after it writes mail (nexus-xmqr2)
- `conexus/skills/orchestration/SKILL.md`: Review Gate step 4 dispatches the confirmation pass at the fix commit, beside the fix's tests (nexus-88rql); the brief template says a dispatch hook copies the T1 entries a brief names and the `map` entries, shared brief text goes in one entry, the first agent puts a `map` entry of file:line sites, and a reviewer's hand-back is its record (nexus-k5dzn); a fix round reruns its reds and the tests the diff since the reviewed commit selects, and the full affected run (or the full suite without a selector) comes once on the tree you push or merge, a red there is fixed like any finding (nexus-88rql)
- `codex/conexus-prose-edit/skills/line-editor/SKILL.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus-prose-edit/skills/line-editor/full-skill-1.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus-prose-edit/skills/line-editor/full-skill-2.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus-prose-edit/skills/prose-cut/SKILL.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus-prose-edit/skills/prose-cut/full-skill-1.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus-prose-edit/skills/prose-edit/SKILL.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus-prose-edit/skills/prose-edit/full-skill-1.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus-prose-edit/skills/prose-edit/full-skill-2.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus-prose-edit/skills/prose-edit/full-skill-3.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/hooks/guidance.md`: dispatch names a skill's SKILL.md and every full-skill-N.md it lists (nexus-kw1qs)
- `codex/conexus/skills/analyze-code/SKILL.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/analyze/SKILL.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/analyze/full-skill-1.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/architect-planner/SKILL.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/architect-planner/full-skill-1.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/architect-planner/full-skill-2.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/architecture/SKILL.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/architecture/full-skill-1.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/asks/SKILL.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/asks/full-skill-1.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/brainstorming-gate/SKILL.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/brainstorming-gate/full-skill-1.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/catalog/SKILL.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/catalog/full-skill-1.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/cli-controller/SKILL.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/cli-controller/full-skill-1.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/code-review-expert/full-skill-1.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/code-review-expert/full-skill-2.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/codebase-analysis/SKILL.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/codebase-analysis/full-skill-1.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/codebase-deep-analyzer/SKILL.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/codebase-deep-analyzer/full-skill-1.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/codebase-deep-analyzer/full-skill-2.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/composition-probe/SKILL.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/composition-probe/full-skill-1.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/composition-probe/full-skill-2.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/continuation/SKILL.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/continuation/full-skill-1.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/create-plan/SKILL.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/debug/SKILL.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/debug/full-skill-1.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/debugger/SKILL.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/debugger/full-skill-1.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/decision-drift-review/SKILL.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/decision-drift-review/full-skill-1.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/deep-analysis/SKILL.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/deep-analysis/full-skill-1.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/deep-analyst/SKILL.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/deep-analyst/full-skill-1.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/deep-analyst/full-skill-2.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/deep-research-synthesizer/SKILL.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/deep-research-synthesizer/full-skill-1.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/deep-research-synthesizer/full-skill-2.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/design-to-code-trace/SKILL.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/design-to-code-trace/full-skill-1.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/developer/SKILL.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/developer/full-skill-1.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/developer/full-skill-2.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/devonthink-index/SKILL.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/document/SKILL.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/document/full-skill-1.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/enrich-plan/SKILL.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/finishing-branch/SKILL.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/git-worktrees/SKILL.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/git-worktrees/full-skill-1.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/implement/SKILL.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/implement/full-skill-1.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/knowledge-tidying/SKILL.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/mailbox/SKILL.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/mailbox/full-skill-1.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/nexus/SKILL.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/nexus/full-skill-1.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/nx-preflight/SKILL.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/orchestration/full-skill-1.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/orchestration/full-skill-2.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs); a fix round reruns its reds and the tests the diff since the reviewed commit selects, and the full affected run (or the full suite without a selector) comes once on the tree you push or merge, a red there is fixed like any finding (nexus-88rql)
- `codex/conexus/skills/orchestration/full-skill-3.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/pdf-process/SKILL.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/peer-messaging/SKILL.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/peer-messaging/full-skill-1.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/phase-review-gate/SKILL.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/phase-review-gate/full-skill-1.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/plan-audit/SKILL.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/plan-first/SKILL.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/plan-validation/SKILL.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/rdr-accept-checklist/SKILL.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/rdr-accept-checklist/full-skill-1.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/rdr-accept-checklist/full-skill-2.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/rdr-accept/SKILL.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/rdr-audit-checklist/SKILL.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/rdr-audit-checklist/full-skill-1.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/rdr-audit-checklist/full-skill-2.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/rdr-audit/SKILL.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/rdr-audit/full-skill-1.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/rdr-close/SKILL.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/rdr-close/full-skill-1.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/rdr-close/full-skill-2.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/rdr-close/full-skill-3.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/rdr-create/SKILL.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/rdr-create/full-skill-1.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/rdr-fix-checklist/full-skill-1.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/rdr-fix/SKILL.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/rdr-gate-checklist/full-skill-1.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/rdr-gate-checklist/full-skill-2.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/rdr-gate-checklist/full-skill-3.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/rdr-gate/SKILL.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/rdr-list/SKILL.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/rdr-research/SKILL.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/rdr-research/full-skill-1.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/rdr-show/SKILL.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/rdr-show/full-skill-1.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/receiving-review/SKILL.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/receiving-review/full-skill-1.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/research-synthesis/SKILL.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/research-synthesis/full-skill-1.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/research/SKILL.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/review-code/full-skill-1.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/serena-code-nav/SKILL.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/serena-code-nav/full-skill-1.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/setup/SKILL.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/setup/full-skill-1.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/strategic-planner/SKILL.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/strategic-planner/full-skill-1.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/strategic-planner/full-skill-2.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/strategic-planning/SKILL.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/strategic-planning/full-skill-1.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/substantive-critic/full-skill-1.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/substantive-critic/full-skill-2.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/substantive-critique/full-skill-1.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/test-validate/SKILL.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/test-validate/full-skill-1.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/test-validator/SKILL.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/test-validator/full-skill-1.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/test-validator/full-skill-2.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/tumbler-footnotes/SKILL.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/tumbler-footnotes/full-skill-1.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/tutorial/SKILL.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/tutorial/full-skill-1.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/tutorial/full-skill-2.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/upgrade/full-skill-1.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/upgrade/full-skill-2.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/why-was-this-written/SKILL.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/why-was-this-written/full-skill-1.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/writing-nx-skills/SKILL.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/writing-nx-skills/full-skill-1.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)

## Deferred to the next client release

- `conexus/skills/upgrade/SKILL.md`: the pre-Postgres section says nothing treats leftover files as a migration signal, and drops the stranded banner and its acknowledge command (nexus-uy54u)
- `codex/conexus/skills/upgrade/SKILL.md`: the Codex render of the same upgrade skill change (nexus-uy54u)
- `codex/conexus/agents/nexus-code-review-expert.toml`: the reviewer starts its final message with the exact line review-check printed; the reviewer writes no Nexus record and says which of its writes are attributable, and its parent stores the record (nexus-c6t9v.2.10, nexus-c6t9v.2.18)
- `codex/conexus/agents/nexus-substantive-critic.toml`: the reviewer starts its final message with the exact line review-check printed; the reviewer writes no Nexus record and says which of its writes are attributable, and its parent stores the record (nexus-c6t9v.2.10, nexus-c6t9v.2.18)
- `codex/conexus/skills/code-review-expert/SKILL.md`: the reviewer starts its final message with the exact line review-check printed; the reviewer writes no Nexus record and says which of its writes are attributable, and its parent stores the record (nexus-c6t9v.2.10, nexus-c6t9v.2.18)
- `codex/conexus/skills/substantive-critic/SKILL.md`: the reviewer starts its final message with the exact line review-check printed; the reviewer writes no Nexus record and says which of its writes are attributable, and its parent stores the record (nexus-c6t9v.2.10, nexus-c6t9v.2.18)
- `codex/conexus/skills/review-code/SKILL.md`: review-collect takes --revision; HOLD names an unchecked reviewer, and the remedy swaps a new reviewer into the roster; the reviewer writes no Nexus record and says which of its writes are attributable, and its parent stores the record (nexus-c6t9v.2.10, nexus-c6t9v.2.18)
- `codex/conexus/skills/substantive-critique/SKILL.md`: review-collect takes --revision; HOLD names an unchecked reviewer, and the remedy swaps a new reviewer into the roster; the reviewer writes no Nexus record and says which of its writes are attributable, and its parent stores the record (nexus-c6t9v.2.10, nexus-c6t9v.2.18)
- `codex/conexus/skills/rdr-gate-checklist/SKILL.md`: review-collect takes --revision; HOLD names an unchecked reviewer, and the remedy swaps a new reviewer into the roster; the reviewer writes no Nexus record and says which of its writes are attributable, and its parent stores the record (nexus-c6t9v.2.10, nexus-c6t9v.2.18)
- `codex/conexus/skills/orchestration/SKILL.md`: a Codex reviewer writes no Nexus record, so the parent stores it with its role (nexus-c6t9v.2.18); the brief template says a dispatch hook copies the T1 entries a brief names and the `map` entries, shared brief text goes in one entry, the first agent puts a `map` entry of file:line sites, and a reviewer's hand-back is its record (nexus-k5dzn)
- `codex/conexus/skills/orchestration/reference.md`: a Codex reviewer writes no Nexus record, so the parent stores it with its role (nexus-c6t9v.2.18)
- `codex/conexus/skills/rdr-fix-checklist/SKILL.md`: a Codex reviewer writes no Nexus record, so the parent stores it with its role (nexus-c6t9v.2.18)
- `conexus/hooks/scripts/routing/_git_target.py`: the subagent git guard denies a command when a word the shell fills in ("$@", an array, $(...), a variable) may supply a flag, and reads sudo -D/--chdir/-R as a directory change (nexus-h0krx.14, .15, .17)
- `conexus/hooks/scripts/routing/_git_target_parse.py`: the guard reads eval, source, . and zsh -c text as commands, skips heredoc bodies only when the opener is real, and treats a glob or expansion command word followed by options as git (nexus-h0krx.16, .18)
- `conexus/hooks/scripts/routing/_git_target_tables.py`: the guard's option tables: sudo's directory options, and -n valued only for log, rev-list, show and whatchanged (nexus-h0krx.14, .17)
- `conexus/hooks/scripts/routing/_git_target_words.py`: new module; decides whether a shell word can supply a flag, and lists the read-only git commands whose substitutions print data (nexus-h0krx.14, .15)
- `codex/conexus/skill-files.json` records checksums for the installed Conexus skills and their numbered parts (nexus-kw1qs).
- `codex/conexus-prose-edit/skill-files.json` lets doctor and upgrade verify the prose skills even without plugin hooks (nexus-kw1qs).
- `codex/sn/skill-files.json` lets doctor and upgrade verify the symbol-and-docs skill (nexus-kw1qs).
