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

- `codex/conexus/agents/nexus-code-review-expert.toml` — nexus-5movx, refresh reviewer write restrictions and skill hashes for identity_promote.
- `codex/conexus/agents/nexus-substantive-critic.toml` — nexus-5movx, refresh reviewer write restrictions and skill hashes for identity_promote.
- `codex/conexus/skill-files.json` — nexus-5movx, refresh reviewer write restrictions and skill hashes for identity_promote.
- `codex/conexus/skills/code-review-expert/SKILL.md` — nexus-5movx, refresh reviewer write restrictions and skill hashes for identity_promote.
- `codex/conexus/skills/code-review-expert/full-skill-1.md` — nexus-5movx, refresh reviewer write restrictions and skill hashes for identity_promote.
- `codex/conexus/skills/mailbox/full-skill-1.md` — nexus-5movx, document guarded self-promotion.
- `codex/conexus/skills/peer-messaging/full-skill-1.md` — nexus-5movx, document guarded self-promotion.
- `codex/conexus/skills/substantive-critic/SKILL.md` — nexus-5movx, refresh reviewer write restrictions and skill hashes for identity_promote.
- `codex/conexus/skills/substantive-critic/full-skill-1.md` — nexus-5movx, refresh reviewer write restrictions and skill hashes for identity_promote.
- `conexus/hooks/scripts/_session_facts.py` — nexus-lyfv5, the board fact check reads an engine version of any major and "engine tag vX.Y.Z" as the engine's tag, and calls a wait on one possibly over only when its GitHub release is out.
- `conexus/hooks/scripts/compact_checkpoint.py` — nexus-lyfv5, the checkpoint looks up that release with `gh`; nexus-7t5q1, it leaves the continuation command's new file-format block out.
- `conexus/launch/nx_setup.py` — nexus-lyfv5, on Linux the plugin's setup script counts a run or build that has exited but was never collected (a zombie) as gone, so `status` reads it as interrupted and the lock is reclaimed.
- `conexus/hooks/hooks.json` — nexus-7t5q1, a startup hook of its own, `continuation-check`, that puts a verified restart continuation into the new session's context.
- `conexus/README.md` — nexus-7t5q1, where continuations are written and the new user-only setting.
- `conexus/commands/continuation.md` — nexus-7t5q1, the handoff goes to `<nexus config>/continuations/<identity>/<nonce>.md` with its header and completion lines.
- `conexus/registry.yaml` — nexus-7t5q1, the continuation command's description names the new directory.
- `conexus/hooks/scripts/_audience.py` — nexus-7t5q1, the user setting restart_continuation_check, off by default.
- `codex/conexus/hooks/scripts-manifest.json` — nexus-7t5q1, regenerated for that helper.
- `codex/conexus/hooks/scripts/_audience.py` — nexus-7t5q1, the generated Codex mirror of that helper.
- `codex/conexus/registry.yaml` — nexus-7t5q1, the generated Codex mirror of the registry.
- `codex/conexus/skill-files.json` — nexus-7t5q1, skill hashes for the continuation skill.
- `codex/conexus/skills/continuation/SKILL.md` — nexus-7t5q1, the generated Codex mirror of the continuation command.
- `codex/conexus/skills/continuation/full-skill-1.md` — nexus-7t5q1, the generated Codex mirror of the continuation command; nexus-fban1, regenerated Codex text.
- `codex/conexus-prose-edit/skill-files.json` — nexus-fban1, regenerated Codex text.
- `codex/conexus-prose-edit/skills/line-editor/full-skill-1.md` — nexus-fban1, regenerated Codex text.
- `codex/conexus-prose-edit/skills/prose-cut/full-skill-1.md` — nexus-fban1, regenerated Codex text.
- `codex/conexus-prose-edit/skills/prose-edit/full-skill-1.md` — nexus-fban1, regenerated Codex text.
- `codex/conexus/hooks/guidance.md` — nexus-fban1, a thread has no mailbox before its first Nexus tool call (every Codex skill repeats this guidance).
- `codex/conexus/skills/analyze-code/SKILL.md` — nexus-fban1, regenerated Codex text.
- `codex/conexus/skills/analyze/full-skill-1.md` — nexus-fban1, regenerated Codex text.
- `codex/conexus/skills/architect-planner/full-skill-1.md` — nexus-fban1, regenerated Codex text.
- `codex/conexus/skills/architecture/full-skill-1.md` — nexus-fban1, regenerated Codex text.
- `codex/conexus/skills/asks/full-skill-1.md` — nexus-fban1, regenerated Codex text.
- `codex/conexus/skills/brainstorming-gate/full-skill-1.md` — nexus-fban1, regenerated Codex text.
- `codex/conexus/skills/catalog/full-skill-1.md` — nexus-fban1, regenerated Codex text.
- `codex/conexus/skills/cli-controller/full-skill-1.md` — nexus-fban1, regenerated Codex text.
- `codex/conexus/skills/codebase-analysis/full-skill-1.md` — nexus-fban1, regenerated Codex text.
- `codex/conexus/skills/codebase-deep-analyzer/full-skill-1.md` — nexus-fban1, regenerated Codex text.
- `codex/conexus/skills/composition-probe/full-skill-1.md` — nexus-fban1, regenerated Codex text.
- `codex/conexus/skills/create-plan/SKILL.md` — nexus-fban1, regenerated Codex text.
- `codex/conexus/skills/debug/full-skill-1.md` — nexus-fban1, regenerated Codex text.
- `codex/conexus/skills/debugger/full-skill-1.md` — nexus-fban1, regenerated Codex text.
- `codex/conexus/skills/decision-drift-review/full-skill-1.md` — nexus-fban1, regenerated Codex text.
- `codex/conexus/skills/deep-analysis/full-skill-1.md` — nexus-fban1, regenerated Codex text.
- `codex/conexus/skills/deep-analyst/full-skill-1.md` — nexus-fban1, regenerated Codex text.
- `codex/conexus/skills/deep-research-synthesizer/full-skill-1.md` — nexus-fban1, regenerated Codex text.
- `codex/conexus/skills/design-to-code-trace/full-skill-1.md` — nexus-fban1, regenerated Codex text.
- `codex/conexus/skills/developer/full-skill-1.md` — nexus-fban1, regenerated Codex text.
- `codex/conexus/skills/devonthink-index/full-skill-1.md` — nexus-fban1, the skill is now long enough to be split, with this part.
- `codex/conexus/skills/document/full-skill-1.md` — nexus-fban1, regenerated Codex text.
- `codex/conexus/skills/enrich-plan/SKILL.md` — nexus-fban1, regenerated Codex text.
- `codex/conexus/skills/finishing-branch/SKILL.md` — nexus-fban1, regenerated Codex text.
- `codex/conexus/skills/git-worktrees/full-skill-1.md` — nexus-fban1, regenerated Codex text.
- `codex/conexus/skills/implement/full-skill-1.md` — nexus-fban1, regenerated Codex text.
- `codex/conexus/skills/knowledge-tidying/SKILL.md` — nexus-fban1, regenerated Codex text.
- `codex/conexus/skills/nexus/full-skill-1.md` — nexus-fban1, regenerated Codex text.
- `codex/conexus/skills/nx-preflight/SKILL.md` — nexus-fban1, regenerated Codex text.
- `codex/conexus/skills/orchestration/full-skill-1.md` — nexus-fban1, regenerated Codex text.
- `codex/conexus/skills/pdf-process/SKILL.md` — nexus-fban1, regenerated Codex text.
- `codex/conexus/skills/phase-review-gate/full-skill-1.md` — nexus-fban1, regenerated Codex text.
- `codex/conexus/skills/plan-audit/SKILL.md` — nexus-fban1, regenerated Codex text.
- `codex/conexus/skills/plan-first/full-skill-1.md` — nexus-fban1, the skill is now long enough to be split, with this part.
- `codex/conexus/skills/plan-first/SKILL.md` — nexus-fban1, regenerated Codex text.
- `codex/conexus/skills/plan-validation/SKILL.md` — nexus-fban1, regenerated Codex text.
- `codex/conexus/skills/rdr-accept-checklist/full-skill-1.md` — nexus-fban1, regenerated Codex text.
- `codex/conexus/skills/rdr-accept/SKILL.md` — nexus-fban1, regenerated Codex text.
- `codex/conexus/skills/rdr-audit-checklist/full-skill-1.md` — nexus-fban1, regenerated Codex text.
- `codex/conexus/skills/rdr-audit/full-skill-1.md` — nexus-fban1, regenerated Codex text.
- `codex/conexus/skills/rdr-close/full-skill-1.md` — nexus-fban1, regenerated Codex text.
- `codex/conexus/skills/rdr-create/full-skill-1.md` — nexus-fban1, regenerated Codex text.
- `codex/conexus/skills/rdr-fix-checklist/full-skill-1.md` — nexus-fban1, regenerated Codex text.
- `codex/conexus/skills/rdr-fix/SKILL.md` — nexus-fban1, regenerated Codex text.
- `codex/conexus/skills/rdr-gate-checklist/full-skill-1.md` — nexus-fban1, regenerated Codex text.
- `codex/conexus/skills/rdr-gate/SKILL.md` — nexus-fban1, regenerated Codex text.
- `codex/conexus/skills/rdr-list/SKILL.md` — nexus-fban1, regenerated Codex text.
- `codex/conexus/skills/rdr-research/full-skill-1.md` — nexus-fban1, regenerated Codex text.
- `codex/conexus/skills/rdr-show/full-skill-1.md` — nexus-fban1, regenerated Codex text.
- `codex/conexus/skills/receiving-review/full-skill-1.md` — nexus-fban1, regenerated Codex text.
- `codex/conexus/skills/research-synthesis/full-skill-1.md` — nexus-fban1, regenerated Codex text.
- `codex/conexus/skills/research/SKILL.md` — nexus-fban1, regenerated Codex text.
- `codex/conexus/skills/review-code/full-skill-1.md` — nexus-fban1, regenerated Codex text.
- `codex/conexus/skills/serena-code-nav/full-skill-1.md` — nexus-fban1, regenerated Codex text.
- `codex/conexus/skills/setup/full-skill-1.md` — nexus-fban1, regenerated Codex text.
- `codex/conexus/skills/strategic-planner/full-skill-1.md` — nexus-fban1, regenerated Codex text.
- `codex/conexus/skills/strategic-planning/full-skill-1.md` — nexus-fban1, regenerated Codex text.
- `codex/conexus/skills/substantive-critique/full-skill-1.md` — nexus-fban1, regenerated Codex text.
- `codex/conexus/skills/test-validate/full-skill-1.md` — nexus-fban1, regenerated Codex text.
- `codex/conexus/skills/test-validator/full-skill-1.md` — nexus-fban1, regenerated Codex text.
- `codex/conexus/skills/test-validator/full-skill-2.md` — nexus-fban1, regenerated Codex text.
- `codex/conexus/skills/tumbler-footnotes/full-skill-1.md` — nexus-fban1, regenerated Codex text.
- `codex/conexus/skills/tutorial/full-skill-1.md` — nexus-fban1, regenerated Codex text.
- `codex/conexus/skills/upgrade/full-skill-1.md` — nexus-fban1, regenerated Codex text.
- `codex/conexus/skills/why-was-this-written/full-skill-1.md` — nexus-fban1, regenerated Codex text.
- `codex/conexus/skills/writing-nx-skills/full-skill-1.md` — nexus-fban1, regenerated Codex text.


## Deferred to the next client release

- `conexus/commands/devonthink-index.md` — nexus-1gmnm, names `nx dt path` for viewing pages of an indexed PDF; the verb ships with the next client release.
- `codex/conexus/skills/devonthink-index/SKILL.md` — nexus-1gmnm, the generated Codex mirror of that command.
