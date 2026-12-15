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
## Awaiting the next release (pinned: v8.8.0)

ONE PATH PER BULLET, on the bullet's FIRST line.

- `conexus/hooks/scripts/_tuple_sender.py`: check current engine bindings for senders without local files (nexus-didxm)
- `conexus/hooks/scripts/mailbox_drain.py`: resolve standalone senders within the drain budget (nexus-didxm)
- `.agents/plugins/marketplace.json`: nexus-hxa24
- `conexus/skills/nexus/reference.md`: the tool count line says 50 agent tools plus 3 hook tools (nexus-c6t9v)
- `codex/conexus-prose-edit/agents/nexus-line-editor.toml`: the Codex agent profile, installed by `nx codex install-agents` (nexus-c6t9v.2.6)
- `codex/conexus-prose-edit/plugin.json`: nexus-hxa24
- `codex/conexus-prose-edit/skills/line-editor/SKILL.md`: nexus-hxa24
- `codex/conexus-prose-edit/skills/prose-cut/SKILL.md`: nexus-hxa24
- `codex/conexus-prose-edit/skills/prose-edit/SKILL.md`: nexus-hxa24
- `codex/conexus-prose-edit/skills/prose-edit/markup-route.md`: nexus-hxa24
- `codex/conexus-prose-edit/skills/prose-edit/scripts/brief.py`: nexus-hxa24
- `codex/conexus-prose-edit/skills/prose-edit/scripts/memory.py`: nexus-hxa24
- `codex/conexus-prose-edit/skills/prose-edit/scripts/review.py`: nexus-hxa24
- `codex/conexus-prose-edit/skills/prose-edit/scripts/suggest.py`: nexus-hxa24
- `codex/conexus/agents/nexus-architect-planner.toml`: the Codex agent profile, installed by `nx codex install-agents` (nexus-c6t9v.2.6)
- `codex/conexus/agents/nexus-code-review-expert.toml`: the Codex agent profile, installed by `nx codex install-agents` (nexus-c6t9v.2.6)
- `codex/conexus/agents/nexus-codebase-deep-analyzer.toml`: the Codex agent profile, installed by `nx codex install-agents` (nexus-c6t9v.2.6)
- `codex/conexus/agents/nexus-debugger.toml`: the Codex agent profile, installed by `nx codex install-agents` (nexus-c6t9v.2.6)
- `codex/conexus/agents/nexus-deep-analyst.toml`: the Codex agent profile, installed by `nx codex install-agents` (nexus-c6t9v.2.6)
- `codex/conexus/agents/nexus-deep-research-synthesizer.toml`: the Codex agent profile, installed by `nx codex install-agents` (nexus-c6t9v.2.6)
- `codex/conexus/agents/nexus-developer.toml`: the Codex agent profile, installed by `nx codex install-agents` (nexus-c6t9v.2.6)
- `codex/conexus/agents/nexus-strategic-planner.toml`: the Codex agent profile, installed by `nx codex install-agents` (nexus-c6t9v.2.6)
- `codex/conexus/agents/nexus-substantive-critic.toml`: the Codex agent profile, installed by `nx codex install-agents` (nexus-c6t9v.2.6)
- `codex/conexus/agents/nexus-test-validator.toml`: the Codex agent profile, installed by `nx codex install-agents` (nexus-c6t9v.2.6)
- `codex/conexus/hooks/guidance.md`: the session guidance the Codex SessionStart hook adds (nexus-c6t9v.2.4)
- `codex/conexus/hooks/hooks.json`: the five Codex hooks, including the UserPromptSubmit mcp_tool hook that calls mailbox_peek (nexus-c6t9v.2.4, nexus-c6t9v.1.9)
- `codex/conexus/launch/_stdio_loop.py`: nexus-hxa24
- `codex/conexus/mcp.json`: nexus-hxa24
- `codex/conexus/mcp/sequential_thinking.py`: nexus-hxa24
- `codex/conexus/plugin.json`: nexus-hxa24
- `codex/conexus/registry.yaml`: nexus-hxa24
- `codex/conexus/resources/agent-shared/CONTEXT_PROTOCOL.md`: nexus-hxa24
- `codex/conexus/resources/agent-shared/ERROR_HANDLING.md`: nexus-hxa24
- `codex/conexus/resources/agent-shared/MAINTENANCE.md`: nexus-hxa24
- `codex/conexus/resources/agent-shared/README.md`: nexus-hxa24
- `codex/conexus/resources/agent-shared/RELAY_TEMPLATE.md`: nexus-hxa24
- `codex/conexus/resources/pdf-process/after-indexing.md`: nexus-hxa24
- `codex/conexus/resources/rdr/README-TEMPLATE.md`: nexus-hxa24
- `codex/conexus/resources/rdr/REGISTER.md`: nexus-hxa24
- `codex/conexus/resources/rdr/TEMPLATE.md`: nexus-hxa24
- `codex/conexus/resources/rdr/post-mortem/TEMPLATE.md`: nexus-hxa24
- `codex/conexus/resources/rdr_process/AUDIT-PROMPT.md`: nexus-hxa24
- `codex/conexus/resources/rdr_process/INCIDENT-TEMPLATE.md`: nexus-hxa24
- `codex/conexus/resources/tier-discipline.md`: nexus-hxa24
- `codex/conexus/skills/analyze-code/SKILL.md`: nexus-hxa24
- `codex/conexus/skills/analyze/SKILL.md`: nexus-hxa24
- `codex/conexus/skills/architect-planner/SKILL.md`: nexus-hxa24
- `codex/conexus/skills/architecture/SKILL.md`: nexus-hxa24
- `codex/conexus/skills/asks/SKILL.md`: nexus-hxa24
- `codex/conexus/skills/brainstorming-gate/SKILL.md`: nexus-hxa24
- `codex/conexus/skills/catalog/SKILL.md`: nexus-hxa24
- `codex/conexus/skills/cli-controller/SKILL.md`: nexus-hxa24
- `codex/conexus/skills/code-review-expert/SKILL.md`: nexus-hxa24
- `codex/conexus/skills/codebase-analysis/SKILL.md`: nexus-hxa24
- `codex/conexus/skills/codebase-deep-analyzer/SKILL.md`: nexus-hxa24
- `codex/conexus/skills/composition-probe/SKILL.md`: nexus-hxa24
- `codex/conexus/skills/continuation/SKILL.md`: nexus-hxa24
- `codex/conexus/skills/create-plan/SKILL.md`: nexus-hxa24
- `codex/conexus/skills/debug/SKILL.md`: nexus-hxa24
- `codex/conexus/skills/debugger/SKILL.md`: nexus-hxa24
- `codex/conexus/skills/decision-drift-review/SKILL.md`: nexus-hxa24
- `codex/conexus/skills/deep-analysis/SKILL.md`: nexus-hxa24
- `codex/conexus/skills/deep-analyst/SKILL.md`: nexus-hxa24
- `codex/conexus/skills/deep-research-synthesizer/SKILL.md`: nexus-hxa24
- `codex/conexus/skills/design-to-code-trace/SKILL.md`: nexus-hxa24
- `codex/conexus/skills/developer/SKILL.md`: nexus-hxa24
- `codex/conexus/skills/devonthink-index/SKILL.md`: nexus-hxa24
- `codex/conexus/skills/document/SKILL.md`: nexus-hxa24
- `codex/conexus/skills/enrich-plan/SKILL.md`: nexus-hxa24
- `codex/conexus/skills/finishing-branch/SKILL.md`: nexus-hxa24
- `codex/conexus/skills/git-worktrees/SKILL.md`: nexus-hxa24
- `codex/conexus/skills/implement/SKILL.md`: nexus-hxa24
- `codex/conexus/skills/knowledge-tidying/SKILL.md`: nexus-hxa24
- `codex/conexus/skills/mailbox/SKILL.md`: nexus-hxa24
- `codex/conexus/skills/nexus/SKILL.md`: nexus-hxa24
- `codex/conexus/skills/nexus/reference.md`: nexus-hxa24
- `codex/conexus/skills/nx-preflight/SKILL.md`: nexus-hxa24
- `codex/conexus/skills/orchestration/SKILL.md`: nexus-hxa24
- `codex/conexus/skills/orchestration/reference.md`: nexus-hxa24
- `codex/conexus/skills/pdf-process/SKILL.md`: nexus-hxa24
- `codex/conexus/skills/peer-messaging/SKILL.md`: nexus-hxa24
- `codex/conexus/skills/phase-review-gate/SKILL.md`: nexus-hxa24
- `codex/conexus/skills/plan-audit/SKILL.md`: nexus-hxa24
- `codex/conexus/skills/plan-first/SKILL.md`: nexus-hxa24
- `codex/conexus/skills/plan-validation/SKILL.md`: nexus-hxa24
- `codex/conexus/skills/rdr-accept-checklist/SKILL.md`: nexus-hxa24
- `codex/conexus/skills/rdr-accept/SKILL.md`: nexus-hxa24
- `codex/conexus/skills/rdr-audit-checklist/SKILL.md`: nexus-hxa24
- `codex/conexus/skills/rdr-audit/SKILL.md`: nexus-hxa24
- `codex/conexus/skills/rdr-close/SKILL.md`: nexus-hxa24
- `codex/conexus/skills/rdr-create/SKILL.md`: nexus-hxa24
- `codex/conexus/skills/rdr-fix-checklist/SKILL.md`: nexus-hxa24
- `codex/conexus/skills/rdr-fix/SKILL.md`: nexus-hxa24
- `codex/conexus/skills/rdr-gate-checklist/SKILL.md`: nexus-hxa24
- `codex/conexus/skills/rdr-gate/SKILL.md`: nexus-hxa24
- `codex/conexus/skills/rdr-list/SKILL.md`: nexus-hxa24
- `codex/conexus/skills/rdr-research/SKILL.md`: nexus-hxa24
- `codex/conexus/skills/rdr-show/SKILL.md`: nexus-hxa24
- `codex/conexus/skills/receiving-review/SKILL.md`: nexus-hxa24
- `codex/conexus/skills/research-synthesis/SKILL.md`: nexus-hxa24
- `codex/conexus/skills/research/SKILL.md`: nexus-hxa24
- `codex/conexus/skills/review-code/SKILL.md`: nexus-hxa24
- `codex/conexus/skills/serena-code-nav/SKILL.md`: nexus-hxa24
- `codex/conexus/skills/setup/SKILL.md`: nexus-hxa24
- `codex/conexus/skills/strategic-planner/SKILL.md`: nexus-hxa24
- `codex/conexus/skills/strategic-planning/SKILL.md`: nexus-hxa24
- `codex/conexus/skills/substantive-critic/SKILL.md`: nexus-hxa24
- `codex/conexus/skills/substantive-critique/SKILL.md`: nexus-hxa24
- `codex/conexus/skills/test-validate/SKILL.md`: nexus-hxa24
- `codex/conexus/skills/test-validator/SKILL.md`: nexus-hxa24
- `codex/conexus/skills/tumbler-footnotes/SKILL.md`: nexus-hxa24
- `codex/conexus/skills/tutorial/SKILL.md`: nexus-hxa24
- `codex/conexus/skills/tutorial/lessons/01-setup-and-tiers.md`: nexus-hxa24
- `codex/conexus/skills/tutorial/lessons/02-memory-in-practice.md`: nexus-hxa24
- `codex/conexus/skills/tutorial/lessons/03-agents-and-a-shared-brief.md`: nexus-hxa24
- `codex/conexus/skills/tutorial/lessons/04-a-second-session-and-mail.md`: nexus-hxa24
- `codex/conexus/skills/tutorial/lessons/05-the-board-and-asks.md`: nexus-hxa24
- `codex/conexus/skills/tutorial/lessons/06-guardrails.md`: nexus-hxa24
- `codex/conexus/skills/tutorial/lessons/07-review-discipline.md`: nexus-hxa24
- `codex/conexus/skills/tutorial/lessons/08-team-lessons.md`: nexus-hxa24
- `codex/conexus/skills/tutorial/rdr/01a-bootstrap.md`: nexus-hxa24
- `codex/conexus/skills/tutorial/rdr/01b-the-practice-repository.md`: nexus-hxa24
- `codex/conexus/skills/tutorial/rdr/02-research.md`: nexus-hxa24
- `codex/conexus/skills/tutorial/rdr/03-the-gate.md`: nexus-hxa24
- `codex/conexus/skills/tutorial/rdr/04-fix-the-findings.md`: nexus-hxa24
- `codex/conexus/skills/tutorial/rdr/05-fix-check-and-regate.md`: nexus-hxa24
- `codex/conexus/skills/tutorial/rdr/06-accept.md`: nexus-hxa24
- `codex/conexus/skills/tutorial/rdr/07-close-and-cleanup.md`: nexus-hxa24
- `codex/conexus/skills/tutorial/rdr/TRACK.md`: nexus-hxa24
- `codex/conexus/skills/tutorial/rdr/fixtures/critique-001-r1.md`: nexus-hxa24
- `codex/conexus/skills/tutorial/rdr/fixtures/critique-001-r2.md`: nexus-hxa24
- `codex/conexus/skills/tutorial/rdr/fixtures/critique-002-r1.md`: nexus-hxa24
- `codex/conexus/skills/tutorial/rdr/fixtures/draft-001.md`: nexus-hxa24
- `codex/conexus/skills/tutorial/rdr/fixtures/fixture-002.md`: nexus-hxa24
- `codex/conexus/skills/tutorial/rdr/fixtures/greet`: nexus-hxa24
- `codex/conexus/skills/tutorial/rdr/fixtures/lesson2-key-discoveries.md`: nexus-hxa24
- `codex/conexus/skills/tutorial/rdr/fixtures/vendor/split_lines`: nexus-hxa24
- `codex/conexus/skills/upgrade/SKILL.md`: nexus-hxa24
- `codex/conexus/skills/why-was-this-written/SKILL.md`: nexus-hxa24
- `codex/conexus/skills/writing-nx-skills/SKILL.md`: nexus-hxa24
- `codex/conexus/skills/writing-nx-skills/promotion.md`: nexus-hxa24
- `codex/sn/mcp.json`: nexus-hxa24
- `codex/sn/plugin.json`: nexus-hxa24
- `codex/sn/skills/symbol-and-docs/SKILL.md`: nexus-hxa24
- `conexus/agents/architect-planner.md`: the start-of-work T3 read names corpus="knowledge" (prior work; code: Read, Grep), so a dispatched agent no longer searches every code__ collection (search-503)
- `conexus/agents/code-review-expert.md`: the start-of-work T3 read names corpus="knowledge" (prior work; code: Read, Grep), so a dispatched agent no longer searches every code__ collection (search-503)
- `conexus/agents/codebase-deep-analyzer.md`: the start-of-work T3 read names corpus="knowledge" (prior work; code: Read, Grep), so a dispatched agent no longer searches every code__ collection (search-503)
- `conexus/agents/debugger.md`: the start-of-work T3 read names corpus="knowledge" (prior work; code: Read, Grep), so a dispatched agent no longer searches every code__ collection (search-503)
- `conexus/agents/deep-analyst.md`: the start-of-work T3 read names corpus="knowledge" (prior work; code: Read, Grep), so a dispatched agent no longer searches every code__ collection (search-503)
- `conexus/agents/deep-research-synthesizer.md`: the start-of-work T3 read names corpus="knowledge" (prior work; code: Read, Grep), so a dispatched agent no longer searches every code__ collection (search-503)
- `conexus/agents/developer.md`: the start-of-work T3 read names corpus="knowledge" (prior work; code: Read, Grep), so a dispatched agent no longer searches every code__ collection (search-503)
- `conexus/agents/strategic-planner.md`: the start-of-work T3 read names corpus="knowledge" (prior work; code: Read, Grep), so a dispatched agent no longer searches every code__ collection (search-503)
- `conexus/agents/substantive-critic.md`: the start-of-work T3 read names corpus="knowledge" (prior work; code: Read, Grep), so a dispatched agent no longer searches every code__ collection (search-503)
- `conexus/agents/test-validator.md`: the start-of-work T3 read names corpus="knowledge" (prior work; code: Read, Grep), so a dispatched agent no longer searches every code__ collection (search-503)
- `codex/conexus-prose-edit/skills/prose-edit/agents/openai.yaml`: the Codex skill's interface metadata, rendered from the package source (nexus-hxa24)
- `codex/conexus/skills/analyze-code/agents/openai.yaml`: the Codex skill's interface metadata, rendered from the package source (nexus-hxa24)
- `codex/conexus/skills/create-plan/agents/openai.yaml`: the Codex skill's interface metadata, rendered from the package source (nexus-hxa24)
- `codex/conexus/skills/debug/agents/openai.yaml`: the Codex skill's interface metadata, rendered from the package source (nexus-hxa24)
- `codex/conexus/skills/implement/agents/openai.yaml`: the Codex skill's interface metadata, rendered from the package source (nexus-hxa24)
- `codex/conexus/skills/nx-preflight/agents/openai.yaml`: the Codex skill's interface metadata, rendered from the package source (nexus-hxa24)
- `codex/conexus/skills/plan-audit/agents/openai.yaml`: the Codex skill's interface metadata, rendered from the package source (nexus-hxa24)
- `codex/conexus/skills/rdr-list/agents/openai.yaml`: the Codex skill's interface metadata, rendered from the package source (nexus-hxa24)
- `codex/conexus/skills/research/agents/openai.yaml`: the Codex skill's interface metadata, rendered from the package source (nexus-hxa24)
- `codex/conexus/skills/review-code/agents/openai.yaml`: the Codex skill's interface metadata, rendered from the package source (nexus-hxa24)
- `codex/conexus/skills/test-validate/agents/openai.yaml`: the Codex skill's interface metadata, rendered from the package source (nexus-hxa24)
- `conexus/skills/upgrade/SKILL.md`: documents nx upgrade --client-steps (develop cf60b11124; its bead is not named in the commit)

## Deferred to the next client release
