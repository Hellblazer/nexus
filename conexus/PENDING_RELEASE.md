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
## Awaiting the next release (pinned: v8.7.1)

ONE PATH PER BULLET, on the bullet's FIRST line.

- `conexus/agents/developer.md`: the caller owns close behind the stacked-review gate, and the agent commits only when its brief says to; the Monitor bullet loses its incident date (prompt audit 2026-12-09)
- `conexus/agents/strategic-planner.md`: an incident date becomes "In one observed run" in the round-count passage; the rule is unchanged (prompt audit 2026-12-09)
- `conexus/commands/continuation.md`: the example handoff path is a generic placeholder (prompt audit 2026-12-09)
- `conexus/hooks/scripts/_audience.py`: reads the `session_state_post` user setting, default off; the Windows profile lookup moves to `_audience_profile.py` (nexus-9hs8z.6)
- `conexus/hooks/scripts/_audience_profile.py`: new; the Windows profile-directory lookup moved out of `_audience.py` and imported lazily (nexus-9hs8z.6)
- `conexus/hooks/scripts/_endpoint_resolve.py`: `pinned_endpoint` takes the account's config directory from its caller and a `lease_margin`, so the session-state helper resolves its endpoint and credential as the telemetry senders do (nexus-9hs8z.12)
- `conexus/hooks/scripts/session_state_post.py`: new; the detached helper that posts a session's state to `session/state` with replace and bounded retries, its endpoint pinned to the account config; inert until the `session_state_post` setting is on (nexus-9hs8z.7, nexus-9hs8z.12)
- `conexus/skills/catalog/SKILL.md`: `implements-heuristic` is described as a legacy type that no current code writes, and existing edges remain (prompt audit 2026-12-09)
- `conexus/skills/orchestration/SKILL.md`: incident ids and dates removed from the false-loss, VERIFY, debugger and ratchet passages; the rules are unchanged (prompt audit 2026-12-09)
- `conexus/hooks/scripts/routing/_lib.py`: the routing poster opens through its bearer opener and no longer calls `install_opener`. No change for users (the poster runs in a one-shot child); an in-process post in tests no longer leaves urllib's process-wide opener refusing redirects (binary-download fallback 302 leak, 2026-12-10)
- `conexus/skills/tutorial/SKILL.md`: loop step (b) starts a stopped local service with `nx daemon service start` once and re-runs `nx doctor` when doctor prints `T3 mode: local` and every ✗ row is a service-down row, instead of stopping before any lesson can teach the start; any other failure still stops (nexus-c3y18)

- `.agents/plugins/marketplace.json` — native Codex distribution (nexus-hxa24)
- `codex/conexus-prose-edit/plugin.json` — native Codex distribution (nexus-hxa24)
- `codex/conexus-prose-edit/skills/line-editor/SKILL.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus-prose-edit/skills/prose-cut/SKILL.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus-prose-edit/skills/prose-edit/SKILL.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus-prose-edit/skills/prose-edit/markup-route.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus-prose-edit/skills/prose-edit/scripts/brief.py` — native Codex distribution (nexus-hxa24)
- `codex/conexus-prose-edit/skills/prose-edit/scripts/memory.py` — native Codex distribution (nexus-hxa24)
- `codex/conexus-prose-edit/skills/prose-edit/scripts/review.py` — native Codex distribution (nexus-hxa24)
- `codex/conexus-prose-edit/skills/prose-edit/scripts/suggest.py` — native Codex distribution (nexus-hxa24)
- `codex/conexus/launch/codex_session.py` — native Codex distribution (nexus-hxa24)
- `codex/conexus/mcp.json` — native Codex distribution (nexus-hxa24)
- `codex/conexus/mcp/sequential_thinking.py` — native Codex distribution (nexus-hxa24)
- `codex/conexus/plugin.json` — native Codex distribution (nexus-hxa24)
- `codex/conexus/registry.yaml` — native Codex distribution (nexus-hxa24)
- `codex/conexus/resources/agent-shared/CONTEXT_PROTOCOL.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/resources/agent-shared/ERROR_HANDLING.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/resources/agent-shared/MAINTENANCE.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/resources/agent-shared/README.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/resources/agent-shared/RELAY_TEMPLATE.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/resources/pdf-process/after-indexing.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/resources/rdr/README-TEMPLATE.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/resources/rdr/REGISTER.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/resources/rdr/TEMPLATE.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/resources/rdr/post-mortem/TEMPLATE.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/resources/rdr_process/AUDIT-PROMPT.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/resources/rdr_process/INCIDENT-TEMPLATE.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/resources/tier-discipline.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/skills/analyze-code/SKILL.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/skills/analyze/SKILL.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/skills/architect-planner/SKILL.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/skills/architecture/SKILL.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/skills/asks/SKILL.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/skills/brainstorming-gate/SKILL.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/skills/catalog/SKILL.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/skills/cli-controller/SKILL.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/skills/code-review-expert/SKILL.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/skills/codebase-analysis/SKILL.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/skills/codebase-deep-analyzer/SKILL.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/skills/composition-probe/SKILL.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/skills/continuation/SKILL.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/skills/create-plan/SKILL.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/skills/debug/SKILL.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/skills/debugger/SKILL.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/skills/decision-drift-review/SKILL.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/skills/deep-analysis/SKILL.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/skills/deep-analyst/SKILL.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/skills/deep-research-synthesizer/SKILL.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/skills/design-to-code-trace/SKILL.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/skills/developer/SKILL.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/skills/devonthink-index/SKILL.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/skills/document/SKILL.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/skills/enrich-plan/SKILL.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/skills/finishing-branch/SKILL.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/skills/git-worktrees/SKILL.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/skills/implement/SKILL.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/skills/knowledge-tidying/SKILL.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/skills/mailbox/SKILL.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/skills/nexus/SKILL.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/skills/nexus/reference.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/skills/nx-preflight/SKILL.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/skills/orchestration/SKILL.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/skills/orchestration/reference.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/skills/pdf-process/SKILL.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/skills/peer-messaging/SKILL.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/skills/phase-review-gate/SKILL.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/skills/plan-audit/SKILL.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/skills/plan-first/SKILL.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/skills/plan-validation/SKILL.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/skills/rdr-accept-checklist/SKILL.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/skills/rdr-accept/SKILL.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/skills/rdr-audit-checklist/SKILL.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/skills/rdr-audit/SKILL.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/skills/rdr-close/SKILL.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/skills/rdr-create/SKILL.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/skills/rdr-fix-checklist/SKILL.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/skills/rdr-fix/SKILL.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/skills/rdr-gate-checklist/SKILL.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/skills/rdr-gate/SKILL.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/skills/rdr-list/SKILL.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/skills/rdr-research/SKILL.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/skills/rdr-show/SKILL.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/skills/receiving-review/SKILL.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/skills/research-synthesis/SKILL.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/skills/research/SKILL.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/skills/review-code/SKILL.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/skills/serena-code-nav/SKILL.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/skills/setup/SKILL.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/skills/strategic-planner/SKILL.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/skills/strategic-planning/SKILL.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/skills/substantive-critic/SKILL.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/skills/substantive-critique/SKILL.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/skills/test-validate/SKILL.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/skills/test-validator/SKILL.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/skills/tumbler-footnotes/SKILL.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/skills/tutorial/SKILL.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/skills/tutorial/lessons/01-setup-and-tiers.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/skills/tutorial/lessons/02-memory-in-practice.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/skills/tutorial/lessons/03-agents-and-a-shared-brief.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/skills/tutorial/lessons/04-a-second-session-and-mail.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/skills/tutorial/lessons/05-the-board-and-asks.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/skills/tutorial/lessons/06-guardrails.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/skills/tutorial/lessons/07-review-discipline.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/skills/tutorial/lessons/08-team-lessons.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/skills/tutorial/rdr/01a-bootstrap.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/skills/tutorial/rdr/01b-the-practice-repository.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/skills/tutorial/rdr/02-research.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/skills/tutorial/rdr/03-the-gate.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/skills/tutorial/rdr/04-fix-the-findings.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/skills/tutorial/rdr/05-fix-check-and-regate.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/skills/tutorial/rdr/06-accept.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/skills/tutorial/rdr/07-close-and-cleanup.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/skills/tutorial/rdr/TRACK.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/skills/tutorial/rdr/fixtures/critique-001-r1.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/skills/tutorial/rdr/fixtures/critique-001-r2.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/skills/tutorial/rdr/fixtures/critique-002-r1.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/skills/tutorial/rdr/fixtures/draft-001.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/skills/tutorial/rdr/fixtures/fixture-002.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/skills/tutorial/rdr/fixtures/greet` — native Codex distribution (nexus-hxa24)
- `codex/conexus/skills/tutorial/rdr/fixtures/lesson2-key-discoveries.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/skills/tutorial/rdr/fixtures/vendor/split_lines` — native Codex distribution (nexus-hxa24)
- `codex/conexus/skills/upgrade/SKILL.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/skills/why-was-this-written/SKILL.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/skills/writing-nx-skills/SKILL.md` — native Codex distribution (nexus-hxa24)
- `codex/conexus/skills/writing-nx-skills/promotion.md` — native Codex distribution (nexus-hxa24)
- `codex/sn/mcp.json` — native Codex distribution (nexus-hxa24)
- `codex/sn/plugin.json` — native Codex distribution (nexus-hxa24)
- `codex/sn/skills/symbol-and-docs/SKILL.md` — native Codex distribution (nexus-hxa24)

## Deferred to the next client release
