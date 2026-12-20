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

- `conexus/hooks/scripts/compact_checkpoint.py`: the module text points to `bd ready` and `memory_search` where it pointed to the removed `nx brief beads` and `nx brief memory` (nexus-hczdo)
- `conexus/resources/agent-shared/CONTEXT_PROTOCOL.md`: the Project Infrastructure line names `memory_get`, `memory_search` and `bd ready` where it named `nx brief <topic>` (nexus-hczdo)
- `codex/conexus/resources/agent-shared/CONTEXT_PROTOCOL.md`: the generated copy of the same (nexus-hczdo)
- `conexus/README.md`: the session-hook, SessionStart and `brief` tool rows name only the `me` topic (nexus-hczdo)
- `conexus/skills/mailbox/SKILL.md`: a `tuple_ack` reply to an identity the engine has no record of, or to a session id, is refused before the ack; the raw `tuple_out` recipe sends from the identity id (nexus-6n1kh); it also says a newer engine refuses mail to an unknown identity for every writer, and that a new session does not bind an ended ephemeral identity (nexus-7zu1h)
- `codex/conexus-prose-edit/skill-files.json`: the skill hashes follow the guidance text that every rendered Codex skill embeds (nexus-e7rm4)
- `codex/conexus-prose-edit/skills/line-editor/full-skill-1.md`: the embedded Codex guidance names the sixth hook, the Git check before a shell command (nexus-e7rm4)
- `codex/conexus-prose-edit/skills/prose-cut/full-skill-1.md`: the embedded Codex guidance names the sixth hook, the Git check before a shell command (nexus-e7rm4)
- `codex/conexus-prose-edit/skills/prose-edit/full-skill-1.md`: the embedded Codex guidance names the sixth hook, the Git check before a shell command (nexus-e7rm4)
- `codex/conexus/hooks/guidance.md`: the Codex guidance names the sixth hook, the Git check before a shell command (nexus-e7rm4)
- `codex/conexus/hooks/hooks.json`: the Codex package registers a sixth hook, a PreToolUse Git guard for a delegated agent's shell commands (nexus-e7rm4)
- `codex/conexus/hooks/scripts/_append_atomic.py`: the Codex package carries the Git guard's script, copied from the plugin's own file; the client's wheel no longer does (nexus-e7rm4)
- `codex/conexus/hooks/scripts/_audience.py`: the Codex package carries the Git guard's script, copied from the plugin's own file; the client's wheel no longer does (nexus-e7rm4)
- `codex/conexus/hooks/scripts/_audience_profile.py`: the Codex package carries the Git guard's script, copied from the plugin's own file; the client's wheel no longer does (nexus-e7rm4)
- `codex/conexus/hooks/scripts/_endpoint_resolve.py`: the Codex package carries the Git guard's script, copied from the plugin's own file; the client's wheel no longer does (nexus-e7rm4)
- `codex/conexus/hooks/scripts/_exec_path.py`: the Codex package carries the Git guard's script, copied from the plugin's own file; the client's wheel no longer does (nexus-e7rm4)
- `codex/conexus/hooks/scripts/_interpreter.py`: the Codex package carries the Git guard's script, copied from the plugin's own file; the client's wheel no longer does (nexus-e7rm4)
- `codex/conexus/hooks/scripts/routing/_lib.py`: the Codex package carries the Git guard's script, copied from the plugin's own file; the client's wheel no longer does (nexus-e7rm4)
- `codex/conexus/hooks/scripts/routing/_user_git_seatbelt.py`: the Codex package carries the Git guard's script, copied from the plugin's own file; the client's wheel no longer does (nexus-e7rm4)
- `codex/conexus/hooks/scripts/routing/subagent_git_write_requires_orchestrator.py`: the Codex package carries the Git guard's script, copied from the plugin's own file; the client's wheel no longer does (nexus-e7rm4)
- `codex/conexus/hooks/scripts-manifest.json`: the sha256 of each Git guard script in the package, which `nx doctor` compares with the installed copies (nexus-e7rm4)
- `codex/conexus/skill-files.json`: the skill hashes follow the guidance text that every rendered Codex skill embeds (nexus-e7rm4)
- `codex/conexus/skills/analyze-code/SKILL.md`: the embedded Codex guidance names the sixth hook, the Git check before a shell command (nexus-e7rm4)
- `codex/conexus/skills/analyze/full-skill-1.md`: the embedded Codex guidance names the sixth hook, the Git check before a shell command (nexus-e7rm4)
- `codex/conexus/skills/architect-planner/full-skill-1.md`: the embedded Codex guidance names the sixth hook, the Git check before a shell command (nexus-e7rm4)
- `codex/conexus/skills/architecture/full-skill-1.md`: the embedded Codex guidance names the sixth hook, the Git check before a shell command (nexus-e7rm4)
- `codex/conexus/skills/asks/full-skill-1.md`: the embedded Codex guidance names the sixth hook, the Git check before a shell command (nexus-e7rm4)
- `codex/conexus/skills/brainstorming-gate/full-skill-1.md`: the embedded Codex guidance names the sixth hook, the Git check before a shell command (nexus-e7rm4)
- `codex/conexus/skills/catalog/full-skill-1.md`: the embedded Codex guidance names the sixth hook, the Git check before a shell command (nexus-e7rm4)
- `codex/conexus/skills/cli-controller/full-skill-1.md`: the embedded Codex guidance names the sixth hook, the Git check before a shell command (nexus-e7rm4)
- `codex/conexus/skills/code-review-expert/full-skill-1.md`: the embedded Codex guidance names the sixth hook, the Git check before a shell command (nexus-e7rm4)
- `codex/conexus/skills/code-review-expert/full-skill-2.md`: the embedded Codex guidance names the sixth hook, the Git check before a shell command (nexus-e7rm4)
- `codex/conexus/skills/codebase-analysis/full-skill-1.md`: the embedded Codex guidance names the sixth hook, the Git check before a shell command (nexus-e7rm4)
- `codex/conexus/skills/codebase-deep-analyzer/full-skill-1.md`: the embedded Codex guidance names the sixth hook, the Git check before a shell command (nexus-e7rm4)
- `codex/conexus/skills/composition-probe/full-skill-1.md`: the embedded Codex guidance names the sixth hook, the Git check before a shell command (nexus-e7rm4)
- `codex/conexus/skills/composition-probe/full-skill-2.md`: the embedded Codex guidance names the sixth hook, the Git check before a shell command (nexus-e7rm4)
- `codex/conexus/skills/continuation/full-skill-1.md`: the embedded Codex guidance names the sixth hook, the Git check before a shell command (nexus-e7rm4)
- `codex/conexus/skills/create-plan/SKILL.md`: the embedded Codex guidance names the sixth hook, the Git check before a shell command (nexus-e7rm4)
- `codex/conexus/skills/debug/full-skill-1.md`: the embedded Codex guidance names the sixth hook, the Git check before a shell command (nexus-e7rm4)
- `codex/conexus/skills/debugger/full-skill-1.md`: the embedded Codex guidance names the sixth hook, the Git check before a shell command (nexus-e7rm4)
- `codex/conexus/skills/decision-drift-review/full-skill-1.md`: the embedded Codex guidance names the sixth hook, the Git check before a shell command (nexus-e7rm4)
- `codex/conexus/skills/deep-analysis/full-skill-1.md`: the embedded Codex guidance names the sixth hook, the Git check before a shell command (nexus-e7rm4)
- `codex/conexus/skills/deep-analyst/full-skill-1.md`: the embedded Codex guidance names the sixth hook, the Git check before a shell command (nexus-e7rm4)
- `codex/conexus/skills/deep-research-synthesizer/full-skill-1.md`: the embedded Codex guidance names the sixth hook, the Git check before a shell command (nexus-e7rm4)
- `codex/conexus/skills/design-to-code-trace/full-skill-1.md`: the embedded Codex guidance names the sixth hook, the Git check before a shell command (nexus-e7rm4)
- `codex/conexus/skills/developer/full-skill-1.md`: the embedded Codex guidance names the sixth hook, the Git check before a shell command (nexus-e7rm4)
- `codex/conexus/skills/devonthink-index/SKILL.md`: the embedded Codex guidance names the sixth hook, the Git check before a shell command (nexus-e7rm4)
- `codex/conexus/skills/document/full-skill-1.md`: the embedded Codex guidance names the sixth hook, the Git check before a shell command (nexus-e7rm4)
- `codex/conexus/skills/enrich-plan/SKILL.md`: the embedded Codex guidance names the sixth hook, the Git check before a shell command (nexus-e7rm4)
- `codex/conexus/skills/finishing-branch/SKILL.md`: the embedded Codex guidance names the sixth hook, the Git check before a shell command (nexus-e7rm4)
- `codex/conexus/skills/git-worktrees/full-skill-1.md`: the embedded Codex guidance names the sixth hook, the Git check before a shell command (nexus-e7rm4)
- `codex/conexus/skills/implement/full-skill-1.md`: the embedded Codex guidance names the sixth hook, the Git check before a shell command (nexus-e7rm4)
- `codex/conexus/skills/knowledge-tidying/SKILL.md`: the embedded Codex guidance names the sixth hook, the Git check before a shell command (nexus-e7rm4)
- `codex/conexus/skills/mailbox/full-skill-1.md`: the embedded Codex guidance names the sixth hook, the Git check before a shell command (nexus-e7rm4)
- `codex/conexus/skills/nexus/full-skill-1.md`: the embedded Codex guidance names the sixth hook, the Git check before a shell command (nexus-e7rm4)
- `codex/conexus/skills/nx-preflight/SKILL.md`: the embedded Codex guidance names the sixth hook, the Git check before a shell command (nexus-e7rm4)
- `codex/conexus/skills/orchestration/full-skill-1.md`: the embedded Codex guidance names the sixth hook, the Git check before a shell command (nexus-e7rm4)
- `codex/conexus/skills/pdf-process/SKILL.md`: the embedded Codex guidance names the sixth hook, the Git check before a shell command (nexus-e7rm4)
- `codex/conexus/skills/peer-messaging/full-skill-1.md`: the embedded Codex guidance names the sixth hook, the Git check before a shell command (nexus-e7rm4)
- `codex/conexus/skills/phase-review-gate/full-skill-1.md`: the embedded Codex guidance names the sixth hook, the Git check before a shell command (nexus-e7rm4)
- `codex/conexus/skills/plan-audit/SKILL.md`: the embedded Codex guidance names the sixth hook, the Git check before a shell command (nexus-e7rm4)
- `codex/conexus/skills/plan-first/SKILL.md`: the embedded Codex guidance names the sixth hook, the Git check before a shell command (nexus-e7rm4)
- `codex/conexus/skills/plan-validation/SKILL.md`: the embedded Codex guidance names the sixth hook, the Git check before a shell command (nexus-e7rm4)
- `codex/conexus/skills/rdr-accept-checklist/full-skill-1.md`: the embedded Codex guidance names the sixth hook, the Git check before a shell command (nexus-e7rm4)
- `codex/conexus/skills/rdr-accept/SKILL.md`: the embedded Codex guidance names the sixth hook, the Git check before a shell command (nexus-e7rm4)
- `codex/conexus/skills/rdr-audit-checklist/full-skill-1.md`: the embedded Codex guidance names the sixth hook, the Git check before a shell command (nexus-e7rm4)
- `codex/conexus/skills/rdr-audit-checklist/full-skill-2.md`: the embedded Codex guidance names the sixth hook, the Git check before a shell command (nexus-e7rm4)
- `codex/conexus/skills/rdr-audit/full-skill-1.md`: the embedded Codex guidance names the sixth hook, the Git check before a shell command (nexus-e7rm4)
- `codex/conexus/skills/rdr-close/full-skill-1.md`: the embedded Codex guidance names the sixth hook, the Git check before a shell command (nexus-e7rm4)
- `codex/conexus/skills/rdr-create/full-skill-1.md`: the embedded Codex guidance names the sixth hook, the Git check before a shell command (nexus-e7rm4)
- `codex/conexus/skills/rdr-fix-checklist/full-skill-1.md`: the embedded Codex guidance names the sixth hook, the Git check before a shell command (nexus-e7rm4)
- `codex/conexus/skills/rdr-fix/SKILL.md`: the embedded Codex guidance names the sixth hook, the Git check before a shell command (nexus-e7rm4)
- `codex/conexus/skills/rdr-gate-checklist/full-skill-1.md`: the embedded Codex guidance names the sixth hook, the Git check before a shell command (nexus-e7rm4)
- `codex/conexus/skills/rdr-gate/SKILL.md`: the embedded Codex guidance names the sixth hook, the Git check before a shell command (nexus-e7rm4)
- `codex/conexus/skills/rdr-list/SKILL.md`: the embedded Codex guidance names the sixth hook, the Git check before a shell command (nexus-e7rm4)
- `codex/conexus/skills/rdr-research/full-skill-1.md`: the embedded Codex guidance names the sixth hook, the Git check before a shell command (nexus-e7rm4)
- `codex/conexus/skills/rdr-show/full-skill-1.md`: the embedded Codex guidance names the sixth hook, the Git check before a shell command (nexus-e7rm4)
- `codex/conexus/skills/receiving-review/full-skill-1.md`: the embedded Codex guidance names the sixth hook, the Git check before a shell command (nexus-e7rm4)
- `codex/conexus/skills/research-synthesis/full-skill-1.md`: the embedded Codex guidance names the sixth hook, the Git check before a shell command (nexus-e7rm4)
- `codex/conexus/skills/research/SKILL.md`: the embedded Codex guidance names the sixth hook, the Git check before a shell command (nexus-e7rm4)
- `codex/conexus/skills/review-code/full-skill-1.md`: the embedded Codex guidance names the sixth hook, the Git check before a shell command (nexus-e7rm4)
- `codex/conexus/skills/serena-code-nav/full-skill-1.md`: the embedded Codex guidance names the sixth hook, the Git check before a shell command (nexus-e7rm4)
- `codex/conexus/skills/setup/full-skill-1.md`: the embedded Codex guidance names the sixth hook, the Git check before a shell command (nexus-e7rm4)
- `codex/conexus/skills/strategic-planner/full-skill-1.md`: the embedded Codex guidance names the sixth hook, the Git check before a shell command (nexus-e7rm4)
- `codex/conexus/skills/strategic-planning/full-skill-1.md`: the embedded Codex guidance names the sixth hook, the Git check before a shell command (nexus-e7rm4)
- `codex/conexus/skills/substantive-critic/full-skill-1.md`: the embedded Codex guidance names the sixth hook, the Git check before a shell command (nexus-e7rm4)
- `codex/conexus/skills/substantive-critique/full-skill-1.md`: the embedded Codex guidance names the sixth hook, the Git check before a shell command (nexus-e7rm4)
- `codex/conexus/skills/test-validate/full-skill-1.md`: the embedded Codex guidance names the sixth hook, the Git check before a shell command (nexus-e7rm4)
- `codex/conexus/skills/test-validator/full-skill-1.md`: the embedded Codex guidance names the sixth hook, the Git check before a shell command (nexus-e7rm4)
- `codex/conexus/skills/tumbler-footnotes/full-skill-1.md`: the embedded Codex guidance names the sixth hook, the Git check before a shell command (nexus-e7rm4)
- `codex/conexus/skills/tutorial/full-skill-1.md`: the embedded Codex guidance names the sixth hook, the Git check before a shell command (nexus-e7rm4)
- `codex/conexus/skills/upgrade/full-skill-1.md`: the embedded Codex guidance names the sixth hook, the Git check before a shell command (nexus-e7rm4)
- `codex/conexus/skills/why-was-this-written/full-skill-1.md`: the embedded Codex guidance names the sixth hook, the Git check before a shell command (nexus-e7rm4)
- `codex/conexus/skills/writing-nx-skills/full-skill-1.md`: the embedded Codex guidance names the sixth hook, the Git check before a shell command (nexus-e7rm4)
- `conexus/hooks/scripts/routing/_user_git_seatbelt.py` (nexus-h0krx): a refused file checkout or
  restore names the safe route: copy the file outside the repository, then write the committed version back.
- `conexus/hooks/scripts/routing/destructive_action_advice.py` (nexus-h0krx): the stash advice gives the same restore command.
- `codex/conexus/resources/agent-shared/CONTEXT_PROTOCOL.md` (nexus-h0krx): the generated copy of the line below.
- `conexus/resources/agent-shared/CONTEXT_PROTOCOL.md` (nexus-h0krx): the mutation-test restore gives the same command.
- `codex/conexus-prose-edit/skills/prose-cut/SKILL.md`: the embedded Codex guidance gains the paragraph on the `PUSH_CLAIM` lines of a Codex push, so the skill's parts are re-cut (nexus-o5x5r)
- `codex/conexus-prose-edit/skills/prose-cut/full-skill-2.md`: the embedded Codex guidance gains the paragraph on the `PUSH_CLAIM` lines of a Codex push, so the skill's parts are re-cut (nexus-o5x5r)
- `codex/conexus/agents/nexus-code-review-expert.toml`: the reviewer's list of Nexus tools it must not call gains `mcp__nexus__ci_push_claim`, the Codex-only push claim tool (nexus-o5x5r)
- `codex/conexus/agents/nexus-substantive-critic.toml`: the reviewer's list of Nexus tools it must not call gains `mcp__nexus__ci_push_claim`, the Codex-only push claim tool (nexus-o5x5r)
- `codex/conexus/skills/code-review-expert/SKILL.md`: the embedded Codex guidance gains the paragraph on the `PUSH_CLAIM` lines of a Codex push, so the skill's parts are re-cut (nexus-o5x5r)
- `codex/conexus/skills/create-plan/full-skill-1.md`: the embedded Codex guidance gains the paragraph on the `PUSH_CLAIM` lines of a Codex push, so the skill's parts are re-cut (nexus-o5x5r)
- `codex/conexus/skills/debugger/SKILL.md`: the embedded Codex guidance gains the paragraph on the `PUSH_CLAIM` lines of a Codex push, so the skill's parts are re-cut (nexus-o5x5r)
- `codex/conexus/skills/debugger/full-skill-2.md`: the embedded Codex guidance gains the paragraph on the `PUSH_CLAIM` lines of a Codex push, so the skill's parts are re-cut (nexus-o5x5r)
- `codex/conexus/skills/deep-analyst/full-skill-2.md`: the embedded Codex guidance gains the paragraph on the `PUSH_CLAIM` lines of a Codex push, so the skill's parts are re-cut (nexus-o5x5r)
- `codex/conexus/skills/deep-research-synthesizer/full-skill-2.md`: the embedded Codex guidance gains the paragraph on the `PUSH_CLAIM` lines of a Codex push, so the skill's parts are re-cut (nexus-o5x5r)
- `codex/conexus/skills/finishing-branch/full-skill-1.md`: the embedded Codex guidance gains the paragraph on the `PUSH_CLAIM` lines of a Codex push, so the skill's parts are re-cut (nexus-o5x5r)
- `codex/conexus/skills/pdf-process/full-skill-1.md`: the embedded Codex guidance gains the paragraph on the `PUSH_CLAIM` lines of a Codex push, so the skill's parts are re-cut (nexus-o5x5r)
- `codex/conexus/skills/plan-first/full-skill-1.md`: the embedded Codex guidance gains the paragraph on the `PUSH_CLAIM` lines of a Codex push, so the skill's parts are re-cut (nexus-o5x5r)
- `codex/conexus/skills/rdr-accept-checklist/full-skill-2.md`: the embedded Codex guidance gains the paragraph on the `PUSH_CLAIM` lines of a Codex push, so the skill's parts are re-cut (nexus-o5x5r)
- `codex/conexus/skills/rdr-fix-checklist/SKILL.md`: the embedded Codex guidance gains the paragraph on the `PUSH_CLAIM` lines of a Codex push, so the skill's parts are re-cut (nexus-o5x5r)
- `codex/conexus/skills/rdr-fix-checklist/full-skill-2.md`: the embedded Codex guidance gains the paragraph on the `PUSH_CLAIM` lines of a Codex push, so the skill's parts are re-cut (nexus-o5x5r)
- `codex/conexus/skills/strategic-planner/full-skill-2.md`: the embedded Codex guidance gains the paragraph on the `PUSH_CLAIM` lines of a Codex push, so the skill's parts are re-cut (nexus-o5x5r)
- `codex/conexus/skills/substantive-critic/SKILL.md`: the embedded Codex guidance gains the paragraph on the `PUSH_CLAIM` lines of a Codex push, so the skill's parts are re-cut (nexus-o5x5r)
- `codex/conexus/skills/substantive-critic/full-skill-2.md`: the embedded Codex guidance gains the paragraph on the `PUSH_CLAIM` lines of a Codex push, so the skill's parts are re-cut (nexus-o5x5r)
- `codex/conexus/skills/test-validator/full-skill-2.md`: the embedded Codex guidance gains the paragraph on the `PUSH_CLAIM` lines of a Codex push, so the skill's parts are re-cut (nexus-o5x5r)

## Deferred to the next client release

