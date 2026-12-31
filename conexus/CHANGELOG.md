# Changelog

## [8.13.1] - 2026-12-31

Plugin version aligned with conexus 8.13.1. No plugin-side changes.

## [8.13.0] - 2026-12-28

Plugin version aligned with conexus 8.13.0. These plugin changes become live at this pin; the list is the ledger `conexus/PENDING_RELEASE.md` carried.

- `conexus/hooks/hooks.json`: `continuation-check` runs on a resume as well as a startup, in its own group (nexus-tkk8s.3)
- `conexus/commands/continuation.md`: resuming the writing session checks the file (nexus-tkk8s.3); the command uses the topic the user gives, and in a cloud session stores the handoff in T2 and answers with the command that reads it, or prints it in full when no other session can reach the service (nexus-7ulf8)
- `conexus/README.md`: the hook table row for the resume check (nexus-tkk8s.3); the preflight row names the SLOW state (nexus-7ulf8)
- `conexus/hooks/scripts/compact_checkpoint.py` and the new `_continuation_state.py`: the PreCompact checkpoint keeps the sections that arrived, names the missing ones, passes the continuation command a budget and deadline, and logs per-child timings (nexus-od6ju.3)
- the new `conexus/hooks/scripts/_run_tree.py`, used by `settings_notice.py`, `version_lockstep_hook.py` and `version_lockstep_action.py`: their nx probes end their whole process tree at the limit, on Windows too (nexus-od6ju.3)
- `codex/conexus`: the generated Codex mirror of the continuation command (nexus-7ulf8)

## [8.12.0] - 2026-12-27

Plugin version aligned with conexus 8.12.0. These plugin changes become live at this pin; the list is the ledger `conexus/PENDING_RELEASE.md` carried.

- `conexus/hooks/scripts/_audience.py`: the user setting `ask_notify_url` (a phone push for blocking asks), unset by default (nexus-0bcjx)
- `conexus/hooks/scripts/_lost_start.py`: reads the CLI's session-start markers and builds the notice for a start that did not finish (nexus-fban1)
- `conexus/hooks/scripts/settings_notice.py`: at any prompt, tells the user once that a session start of this Claude process did not finish (nexus-fban1)
- `conexus/commands/continuation.md`, `conexus/commands/setup.md`, `conexus/skills/mailbox/SKILL.md`, `conexus/skills/peer-messaging/SKILL.md` and the new `conexus/skills/proactive-work/SKILL.md`: opt-in team work and recovery of acknowledged assignments (nexus-shw40)
- `codex/conexus`: the generated Codex mirrors of the changes above, with the regenerated scripts manifest, registry and skill hashes (nexus-0bcjx, nexus-shw40)

## [8.11.0] - 2026-12-24

Plugin version aligned with conexus 8.11.0. These plugin changes become live at this pin; the list is the ledger `conexus/PENDING_RELEASE.md` carried.

- `conexus/hooks/hooks.json` and `conexus/hooks/scripts/compact_checkpoint.py`: a new `continuation-check` startup hook puts a verified restart continuation into the new session's context; the checkpoint leaves out the continuation command's new file-format block (nexus-7t5q1)
- `conexus/commands/continuation.md`, `conexus/registry.yaml` and `conexus/README.md`: the handoff goes to `<nexus config>/continuations/<identity>/<nonce>.md` with its header and completion lines; the user-only setting `restart_continuation_check` is off by default (nexus-7t5q1)
- `conexus/hooks/scripts/_session_facts.py`: the board fact check reads a bare engine version of any major and `engine tag vX.Y.Z` as the engine's tag (nexus-lyfv5)
- `conexus/launch/nx_setup.py`: on Linux a setup run or build that has exited but was never collected counts as gone (nexus-lyfv5)
- `codex/conexus` and `codex/conexus-prose-edit`: the generated Codex mirrors of the changes above, with regenerated reviewer write restrictions, skill hashes and identity-promotion guidance (nexus-5movx, nexus-fban1, nexus-7t5q1)

## [8.10.11] - 2026-12-22

Plugin version aligned with conexus 8.10.11. These plugin changes become live at this pin; the list is the ledger `conexus/PENDING_RELEASE.md` carried.

- `conexus/hooks/scripts/compact_checkpoint.py`: the module text points to `bd ready` and `memory_search` where it pointed to the removed `nx brief beads` and `nx brief memory` (nexus-hczdo)
- `conexus/resources/agent-shared/CONTEXT_PROTOCOL.md`: the Project Infrastructure line names `memory_get`, `memory_search` and `bd ready` where it named `nx brief <topic>` (nexus-hczdo)
- `codex/conexus/resources/agent-shared/CONTEXT_PROTOCOL.md`: the generated copy of the same (nexus-hczdo)
- `conexus/README.md`: the session-hook, SessionStart and `brief` tool rows name only the `me` topic (nexus-hczdo)
- `conexus/skills/mailbox/SKILL.md`: a `tuple_ack` reply to an identity the engine has no record of, or to a session id, is refused before the ack; the raw `tuple_out` recipe sends from the identity id (nexus-6n1kh); it also says a newer engine refuses mail to an unknown identity for every writer, and that a new session does not bind an ended ephemeral identity (nexus-7zu1h)
- `codex/conexus-prose-edit/skill-files.json`: the skill hashes follow the guidance text that every rendered Codex skill embeds (nexus-e7rm4)
- `codex/conexus-prose-edit/skills/line-editor/full-skill-1.md`: the embedded Codex guidance names the sixth hook, the Git check before a shell command (nexus-e7rm4)
- `codex/conexus-prose-edit/skills/prose-cut/full-skill-1.md`: the embedded Codex guidance names the sixth hook, the Git check before a shell command (nexus-e7rm4)
- `codex/conexus-prose-edit/skills/prose-edit/full-skill-1.md`: the embedded Codex guidance names the sixth hook, the Git check before a shell command (nexus-e7rm4)
- `codex/conexus/hooks/mail-wake.md`: the wake procedure allows the Codex-only `ci_owner_ack` tool for an owner notice and says what to report; any change to this file resets every thread's wake receipt, so a watched thread is not woken until Desktop is restarted or the thread resumed and run for one turn (nexus-gpuil)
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
- `codex/conexus/skills/mailbox/full-skill-1.md`: the embedded Codex guidance names the sixth hook, the Git check before a shell command (nexus-e7rm4); the Codex mailbox text gains a note that mail from the engine about a red the thread owns is genuine (nexus-o5x5r)
- `codex/conexus/skills/nexus/full-skill-1.md`: the embedded Codex guidance names the sixth hook, the Git check before a shell command (nexus-e7rm4)
- `codex/conexus/skills/nx-preflight/SKILL.md`: the embedded Codex guidance names the sixth hook, the Git check before a shell command (nexus-e7rm4)
- `codex/conexus/skills/orchestration/full-skill-1.md`: the embedded Codex guidance names the sixth hook, the Git check before a shell command (nexus-e7rm4)
- `codex/conexus/skills/pdf-process/SKILL.md`: the embedded Codex guidance names the sixth hook, the Git check before a shell command (nexus-e7rm4)
- `codex/conexus/skills/peer-messaging/full-skill-1.md`: the embedded Codex guidance names the sixth hook, the Git check before a shell command (nexus-e7rm4); the Codex mailbox text gains a note that mail from the engine about a red the thread owns is genuine (nexus-o5x5r)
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
- `codex/conexus/agents/nexus-code-review-expert.toml`: the reviewer's list of Nexus tools it must not call gains `mcp__nexus__ci_push_claim`, the Codex-only push claim tool (nexus-o5x5r) and `mcp__nexus__ci_owner_ack`, the Codex-only wake ack tool (nexus-gpuil)
- `codex/conexus/agents/nexus-substantive-critic.toml`: the reviewer's list of Nexus tools it must not call gains `mcp__nexus__ci_push_claim`, the Codex-only push claim tool (nexus-o5x5r) and `mcp__nexus__ci_owner_ack`, the Codex-only wake ack tool (nexus-gpuil)
- `codex/conexus/skills/code-review-expert/SKILL.md`: the reviewer rule lists `mcp__nexus__ci_push_claim` among the Nexus tools it must not call (nexus-o5x5r); and `mcp__nexus__ci_owner_ack` (nexus-gpuil)
- `codex/conexus/skills/substantive-critic/SKILL.md`: the reviewer rule lists `mcp__nexus__ci_push_claim` among the Nexus tools it must not call (nexus-o5x5r); and `mcp__nexus__ci_owner_ack` (nexus-gpuil)
- `conexus/hooks/scripts/session_state_post.py` (nexus-9hs8z): a session/state row carries `identity` and `generation` when `scripts/claude-tmux-state` passes them from the session's identity token file.

## [8.10.10] - 2026-12-20

Plugin version aligned with conexus 8.10.10. These plugin changes become live at this pin; the list is the ledger `conexus/PENDING_RELEASE.md` carried.

- `conexus/hooks/scripts/_audience.py`: `subagent_git` has one value, `seatbelt`; `strict` and `target` are a settings problem, and the mode and host-list readers are gone (nexus-h0krx.3)
- `conexus/hooks/scripts/compact_checkpoint.py`: its copy of the settings problem record drops the forced-strict field (nexus-h0krx.3)
- `conexus/hooks/scripts/nx_hook_shim.py`: the git-target comparison at a subagent stop is gone (nexus-h0krx.3)
- `conexus/hooks/scripts/routing/_git_admit.py`: deleted with the `strict` and `target` modes (nexus-h0krx.3)
- `conexus/hooks/scripts/routing/_git_target.py`: deleted with the `strict` and `target` modes (nexus-h0krx.3)
- `conexus/hooks/scripts/routing/_git_target_gate.py`: deleted with the `strict` and `target` modes (nexus-h0krx.3)
- `conexus/hooks/scripts/routing/_git_target_oracle.py`: deleted with the `strict` and `target` modes (nexus-h0krx.3)
- `conexus/hooks/scripts/routing/_git_target_parse.py`: deleted with the `strict` and `target` modes (nexus-h0krx.3)
- `conexus/hooks/scripts/routing/_git_target_resolver.py`: deleted with the `strict` and `target` modes (nexus-h0krx.3)
- `conexus/hooks/scripts/routing/_git_target_tables.py`: deleted with the `strict` and `target` modes (nexus-h0krx.3)
- `conexus/hooks/scripts/routing/_git_target_words.py`: deleted with the `strict` and `target` modes (nexus-h0krx.3)
- `conexus/hooks/scripts/routing/_lib.py`: a comment no longer names a deleted test (nexus-h0krx.3)
- `conexus/hooks/scripts/routing/_user_git_seatbelt.py`: docstring only: the seatbelt is the guard's only rule (nexus-h0krx.3)
- `conexus/hooks/scripts/routing/registry.yaml`: the git guard's entry describes the seatbelt alone and offers no escape (nexus-h0krx.3)
- `conexus/hooks/scripts/routing/subagent_git_write_requires_orchestrator.py`: the subagent git guard runs the seatbelt and reads no settings (nexus-h0krx.3)
- `conexus/resources/agent-shared/CONTEXT_PROTOCOL.md`: the advice on git after a `cd` no longer mentions the removed guard mode (nexus-h0krx.3)
- `codex/conexus/resources/agent-shared/CONTEXT_PROTOCOL.md`: the generated copy of the same (nexus-h0krx.3)
- `conexus/skills/tutorial/lessons/06-guardrails.md`: the lesson teaches the seatbelt and the one `subagent_git` value (nexus-h0krx.3)
- `codex/conexus/skills/tutorial/lessons/06-guardrails.md`: the generated copy of the same (nexus-h0krx.3)

## [8.10.9] - 2026-12-19

Plugin version aligned with conexus 8.10.9. These plugin changes become live at this pin; the list is the ledger `conexus/PENDING_RELEASE.md` carried.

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

## [8.10.8] - 2026-12-19

Plugin version aligned with conexus 8.10.8. These plugin changes become live at this pin; the list is the ledger `conexus/PENDING_RELEASE.md` carried.

- `conexus/skills/orchestration/SKILL.md`: Review Gate step 4 dispatches the confirmation pass at the fix commit, beside the fix's tests (nexus-88rql); the brief template says a dispatch hook copies the T1 entries a brief names and the `map` entries, shared brief text goes in one entry, the first agent puts a `map` entry of file:line sites, and a reviewer's hand-back is its record (nexus-k5dzn); a fix round reruns its reds and the tests the diff since the reviewed commit selects, and the full affected run (or the full suite without a selector) comes once on the tree you push or merge, a red there is fixed like any finding (nexus-88rql)
- `codex/conexus/skills/orchestration/full-skill-1.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/orchestration/full-skill-2.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs); a fix round reruns its reds and the tests the diff since the reviewed commit selects, and the full affected run (or the full suite without a selector) comes once on the tree you push or merge, a red there is fixed like any finding (nexus-88rql)
- `codex/conexus/skills/orchestration/full-skill-3.md`: a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skill-files.json` records checksums for the installed Conexus skills and their numbered parts (nexus-kw1qs).

## [8.10.7] - 2026-12-19

Plugin version aligned with conexus 8.10.7. These plugin changes become live at this pin; the list is the ledger `conexus/PENDING_RELEASE.md` carried.

- `conexus/hooks/scripts/_audience.py` -- the board reminder's audience gate (nexus-xmqr2)
- `conexus/hooks/scripts/_board_reminder.py` -- the stale needs_sam reminder the mail hook runs on user prompts (nexus-xmqr2)
- `conexus/hooks/scripts/_interpreter.py` -- reexec_if_needed takes needs_nexus for the reminder's guarded import (nexus-xmqr2)
- `conexus/hooks/scripts/mailbox_drain.py` -- the mail hook runs the board reminder after it writes mail (nexus-xmqr2)
- `conexus/skills/orchestration/SKILL.md` -- Review Gate step 4 dispatches the confirmation pass at the fix commit, beside the fix's tests (nexus-88rql)
- `codex/conexus-prose-edit/skills/line-editor/SKILL.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus-prose-edit/skills/line-editor/full-skill-1.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus-prose-edit/skills/line-editor/full-skill-2.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus-prose-edit/skills/prose-cut/SKILL.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus-prose-edit/skills/prose-cut/full-skill-1.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus-prose-edit/skills/prose-edit/SKILL.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus-prose-edit/skills/prose-edit/full-skill-1.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus-prose-edit/skills/prose-edit/full-skill-2.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus-prose-edit/skills/prose-edit/full-skill-3.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/hooks/guidance.md` -- dispatch names a skill's SKILL.md and every full-skill-N.md it lists (nexus-kw1qs)
- `codex/conexus/skills/analyze-code/SKILL.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/analyze/SKILL.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/analyze/full-skill-1.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/architect-planner/SKILL.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/architect-planner/full-skill-1.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/architect-planner/full-skill-2.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/architecture/SKILL.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/architecture/full-skill-1.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/asks/SKILL.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/asks/full-skill-1.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/brainstorming-gate/SKILL.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/brainstorming-gate/full-skill-1.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/catalog/SKILL.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/catalog/full-skill-1.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/cli-controller/SKILL.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/cli-controller/full-skill-1.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/code-review-expert/full-skill-1.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/code-review-expert/full-skill-2.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/codebase-analysis/SKILL.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/codebase-analysis/full-skill-1.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/codebase-deep-analyzer/SKILL.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/codebase-deep-analyzer/full-skill-1.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/codebase-deep-analyzer/full-skill-2.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/composition-probe/SKILL.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/composition-probe/full-skill-1.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/composition-probe/full-skill-2.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/continuation/SKILL.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/continuation/full-skill-1.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/create-plan/SKILL.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/debug/SKILL.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/debug/full-skill-1.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/debugger/SKILL.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/debugger/full-skill-1.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/decision-drift-review/SKILL.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/decision-drift-review/full-skill-1.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/deep-analysis/SKILL.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/deep-analysis/full-skill-1.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/deep-analyst/SKILL.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/deep-analyst/full-skill-1.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/deep-analyst/full-skill-2.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/deep-research-synthesizer/SKILL.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/deep-research-synthesizer/full-skill-1.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/deep-research-synthesizer/full-skill-2.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/design-to-code-trace/SKILL.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/design-to-code-trace/full-skill-1.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/developer/SKILL.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/developer/full-skill-1.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/developer/full-skill-2.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/devonthink-index/SKILL.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/document/SKILL.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/document/full-skill-1.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/enrich-plan/SKILL.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/finishing-branch/SKILL.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/git-worktrees/SKILL.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/git-worktrees/full-skill-1.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/implement/SKILL.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/implement/full-skill-1.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/knowledge-tidying/SKILL.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/mailbox/SKILL.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/mailbox/full-skill-1.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/nexus/SKILL.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/nexus/full-skill-1.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/nx-preflight/SKILL.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/orchestration/full-skill-1.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/orchestration/full-skill-2.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/orchestration/full-skill-3.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/pdf-process/SKILL.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/peer-messaging/SKILL.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/peer-messaging/full-skill-1.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/phase-review-gate/SKILL.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/phase-review-gate/full-skill-1.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/plan-audit/SKILL.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/plan-first/SKILL.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/plan-validation/SKILL.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/rdr-accept-checklist/SKILL.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/rdr-accept-checklist/full-skill-1.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/rdr-accept-checklist/full-skill-2.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/rdr-accept/SKILL.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/rdr-audit-checklist/SKILL.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/rdr-audit-checklist/full-skill-1.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/rdr-audit-checklist/full-skill-2.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/rdr-audit/SKILL.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/rdr-audit/full-skill-1.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/rdr-close/SKILL.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/rdr-close/full-skill-1.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/rdr-close/full-skill-2.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/rdr-close/full-skill-3.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/rdr-create/SKILL.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/rdr-create/full-skill-1.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/rdr-fix-checklist/full-skill-1.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/rdr-fix/SKILL.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/rdr-gate-checklist/full-skill-1.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/rdr-gate-checklist/full-skill-2.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/rdr-gate-checklist/full-skill-3.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/rdr-gate/SKILL.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/rdr-list/SKILL.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/rdr-research/SKILL.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/rdr-research/full-skill-1.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/rdr-show/SKILL.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/rdr-show/full-skill-1.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/receiving-review/SKILL.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/receiving-review/full-skill-1.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/research-synthesis/SKILL.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/research-synthesis/full-skill-1.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/research/SKILL.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/review-code/full-skill-1.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/serena-code-nav/SKILL.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/serena-code-nav/full-skill-1.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/setup/SKILL.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/setup/full-skill-1.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/strategic-planner/SKILL.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/strategic-planner/full-skill-1.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/strategic-planner/full-skill-2.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/strategic-planning/SKILL.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/strategic-planning/full-skill-1.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/substantive-critic/full-skill-1.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/substantive-critic/full-skill-2.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/substantive-critique/full-skill-1.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/test-validate/SKILL.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/test-validate/full-skill-1.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/test-validator/SKILL.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/test-validator/full-skill-1.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/test-validator/full-skill-2.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/tumbler-footnotes/SKILL.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/tumbler-footnotes/full-skill-1.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/tutorial/SKILL.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/tutorial/full-skill-1.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/tutorial/full-skill-2.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/upgrade/full-skill-1.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/upgrade/full-skill-2.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/why-was-this-written/SKILL.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/why-was-this-written/full-skill-1.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/writing-nx-skills/SKILL.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)
- `codex/conexus/skills/writing-nx-skills/full-skill-1.md` -- a Codex skill over 7,000 bytes is a stub plus numbered parts of at most 16,000 bytes, with hard stops for side-effect skills (nexus-kw1qs)

## [8.10.6] - 2026-12-18

Plugin version aligned with conexus 8.10.6. These plugin changes become live at this pin; the list is the ledger `conexus/PENDING_RELEASE.md` carried.

- `codex/conexus/skills/mailbox/SKILL.md` -- documents idle-only wake delivery and checking for pending mail after a restart (nexus-5pxwk)
- `codex/conexus/skills/peer-messaging/SKILL.md` -- explains how to rearm with catch-up and verify a reply after an upgrade (nexus-5pxwk)
- `conexus/hooks/scripts/_tuple_sender.py` -- the sender-lookup time budget is the named constant SENDER_LOOKUP_S, still 0.5 s (nexus-c6t9v.2.10)

## [8.10.5] - 2026-12-18

Plugin version aligned with conexus 8.10.5. No plugin-side changes.

## [8.10.4] - 2026-12-17

Plugin version aligned with conexus 8.10.4. These plugin changes become live at this pin; the list is the ledger `conexus/PENDING_RELEASE.md` carried, plus the Codex wake files.

- `conexus/hooks/scripts/routing/_git_target.py` -- the RDR-260 subagent git guard's rows: object writers pass from the primary, program-running variables and hidden settings deny there, a subagent's cd-less deny text (nexus-h0krx.19, nexus-h0krx.21, nexus-h0krx.22)
- `conexus/hooks/scripts/routing/_git_target_gate.py` -- the forced-strict clause keeps its whole head inside the 400-byte deny cap (nexus-h0krx.22)
- `conexus/hooks/scripts/routing/_git_target_parse.py` -- the reader re-reads the command word after a splice and marks an env -S naming GIT_DIR unresolved (nexus-h0krx.21)
- `conexus/hooks/scripts/routing/_git_target_tables.py` -- the program-running variable table and the hash-object/stash create rows (nexus-h0krx.19, nexus-h0krx.21)
- `conexus/resources/agent-shared/CONTEXT_PROTOCOL.md` -- the cd-and-git habit line for subagents (nexus-h0krx.7)
- `codex/conexus/resources/agent-shared/CONTEXT_PROTOCOL.md` -- the codex render of the same line (nexus-h0krx.7)
- `codex/conexus/hooks/mail-wake.md` -- the Codex Desktop wake procedure the SessionStart hook injects (nexus-8j27o)
- `codex/conexus/skills/mailbox/SKILL.md` and `codex/conexus/skills/peer-messaging/SKILL.md` -- the session start hook, not the wake notice, supplies the handling procedure (nexus-8j27o)

## [8.10.3] - 2026-12-17

Plugin version aligned with conexus 8.10.3. Only the Codex packages changed (`codex/conexus`, `codex/sn`, `codex/conexus-prose-edit`), for the Codex wake reply fix; the Claude plugin content is unchanged.

## [8.10.2] - 2026-12-16

Plugin version aligned with conexus 8.10.2. Only the Codex packages changed (`codex/conexus`, `codex/sn`, `codex/conexus-prose-edit`); the Claude plugin content is unchanged.

## [8.10.1] - 2026-12-16

Plugin version aligned with conexus 8.10.1. The eight eval-fixture plugins under `conexus/evals` (o21 to o27 `denial-guard`, o34 `repo-watch`) no longer carry a nested `.claude-plugin/plugin.json`, so claude.ai account marketplaces accept conexus again and it reaches Desktop chat and Cowork (GH #1708).

## [8.10.0] - 2026-12-15

Plugin version aligned with conexus 8.10.0. These plugin changes become live at this pin; the list below is the ledger `conexus/PENDING_RELEASE.md` carried.

- `codex/conexus-prose-edit/agents/nexus-line-editor.toml` -- the Codex agent profile, installed by `nx codex install-agents` (nexus-c6t9v.2.6)
- `codex/conexus-prose-edit/skills/line-editor/SKILL.md` -- nexus-hxa24
- `codex/conexus-prose-edit/skills/prose-cut/SKILL.md` -- nexus-hxa24
- `codex/conexus-prose-edit/skills/prose-edit/SKILL.md` -- nexus-hxa24
- `codex/conexus/agents/nexus-architect-planner.toml` -- the Codex agent profile, installed by `nx codex install-agents` (nexus-c6t9v.2.6)
- `codex/conexus/agents/nexus-code-review-expert.toml` -- the Codex agent profile, installed by `nx codex install-agents` (nexus-c6t9v.2.6)
- `codex/conexus/agents/nexus-codebase-deep-analyzer.toml` -- the Codex agent profile, installed by `nx codex install-agents` (nexus-c6t9v.2.6)
- `codex/conexus/agents/nexus-debugger.toml` -- the Codex agent profile, installed by `nx codex install-agents` (nexus-c6t9v.2.6)
- `codex/conexus/agents/nexus-deep-analyst.toml` -- the Codex agent profile, installed by `nx codex install-agents` (nexus-c6t9v.2.6)
- `codex/conexus/agents/nexus-deep-research-synthesizer.toml` -- the Codex agent profile, installed by `nx codex install-agents` (nexus-c6t9v.2.6)
- `codex/conexus/agents/nexus-developer.toml` -- the Codex agent profile, installed by `nx codex install-agents` (nexus-c6t9v.2.6)
- `codex/conexus/agents/nexus-strategic-planner.toml` -- the Codex agent profile, installed by `nx codex install-agents` (nexus-c6t9v.2.6)
- `codex/conexus/agents/nexus-substantive-critic.toml` -- the Codex agent profile, installed by `nx codex install-agents` (nexus-c6t9v.2.6)
- `codex/conexus/agents/nexus-test-validator.toml` -- the Codex agent profile, installed by `nx codex install-agents` (nexus-c6t9v.2.6)
- `codex/conexus/hooks/guidance.md` -- the session guidance the Codex SessionStart hook adds (nexus-c6t9v.2.4)
- `codex/conexus/hooks/hooks.json` -- the five Codex hooks, including the UserPromptSubmit mcp_tool hook that calls mailbox_peek (nexus-c6t9v.2.4, nexus-c6t9v.1.9)
- `codex/conexus/plugin.json` -- nexus-hxa24
- `codex/conexus/resources/agent-shared/CONTEXT_PROTOCOL.md` -- nexus-hxa24
- `codex/conexus/resources/agent-shared/CONTEXT_PROTOCOL.md` -- the relative developer link resolves inside the Codex package (GH-1705)
- `codex/conexus/resources/agent-shared/MAINTENANCE.md` -- the relative developer link resolves inside the Codex package (GH-1705)
- `codex/conexus/resources/agent-shared/README.md` -- the relative developer link resolves inside the Codex package (GH-1705)
- `codex/conexus/resources/agent-shared/RELAY_TEMPLATE.md` -- the relative developer link resolves inside the Codex package (GH-1705)
- `codex/conexus/skills/analyze-code/SKILL.md` -- nexus-hxa24
- `codex/conexus/skills/analyze/SKILL.md` -- nexus-hxa24
- `codex/conexus/skills/architect-planner/SKILL.md` -- nexus-hxa24
- `codex/conexus/skills/architecture/SKILL.md` -- nexus-hxa24
- `codex/conexus/skills/asks/SKILL.md` -- nexus-hxa24
- `codex/conexus/skills/brainstorming-gate/SKILL.md` -- nexus-hxa24
- `codex/conexus/skills/catalog/SKILL.md` -- nexus-hxa24
- `codex/conexus/skills/cli-controller/SKILL.md` -- nexus-hxa24
- `codex/conexus/skills/code-review-expert/SKILL.md` -- Codex copy of the code-review-expert change (gh1706)
- `codex/conexus/skills/code-review-expert/SKILL.md` -- nexus-hxa24; Codex copy of the code-review-expert change (gh1706)
- `codex/conexus/skills/codebase-analysis/SKILL.md` -- nexus-hxa24
- `codex/conexus/skills/codebase-deep-analyzer/SKILL.md` -- nexus-hxa24
- `codex/conexus/skills/composition-probe/SKILL.md` -- nexus-hxa24
- `codex/conexus/skills/continuation/SKILL.md` -- nexus-hxa24
- `codex/conexus/skills/create-plan/SKILL.md` -- nexus-hxa24
- `codex/conexus/skills/debug/SKILL.md` -- nexus-hxa24
- `codex/conexus/skills/debugger/SKILL.md` -- nexus-hxa24
- `codex/conexus/skills/decision-drift-review/SKILL.md` -- nexus-hxa24
- `codex/conexus/skills/deep-analysis/SKILL.md` -- nexus-hxa24
- `codex/conexus/skills/deep-analyst/SKILL.md` -- nexus-hxa24
- `codex/conexus/skills/deep-research-synthesizer/SKILL.md` -- nexus-hxa24
- `codex/conexus/skills/design-to-code-trace/SKILL.md` -- nexus-hxa24
- `codex/conexus/skills/developer/SKILL.md` -- Codex copy of the developer change (gh1706)
- `codex/conexus/skills/developer/SKILL.md` -- nexus-hxa24; Codex copy of the developer change (gh1706)
- `codex/conexus/skills/devonthink-index/SKILL.md` -- nexus-hxa24
- `codex/conexus/skills/document/SKILL.md` -- nexus-hxa24
- `codex/conexus/skills/enrich-plan/SKILL.md` -- nexus-hxa24
- `codex/conexus/skills/finishing-branch/SKILL.md` -- nexus-hxa24
- `codex/conexus/skills/git-worktrees/SKILL.md` -- nexus-hxa24
- `codex/conexus/skills/implement/SKILL.md` -- nexus-hxa24
- `codex/conexus/skills/knowledge-tidying/SKILL.md` -- nexus-hxa24
- `codex/conexus/skills/mailbox/SKILL.md` -- nexus-hxa24
- `codex/conexus/skills/nexus/reference.md` -- nexus-hxa24
- `codex/conexus/skills/nexus/SKILL.md` -- nexus-hxa24
- `codex/conexus/skills/nx-preflight/SKILL.md` -- nexus-hxa24
- `codex/conexus/skills/orchestration/reference.md` -- Codex copy of the orchestration reference change (gh1706)
- `codex/conexus/skills/orchestration/SKILL.md` -- Codex copy of the orchestration SKILL change (gh1706)
- `codex/conexus/skills/orchestration/SKILL.md` -- nexus-hxa24; Codex copy of the orchestration SKILL change (gh1706)
- `codex/conexus/skills/pdf-process/SKILL.md` -- nexus-hxa24
- `codex/conexus/skills/peer-messaging/SKILL.md` -- nexus-hxa24
- `codex/conexus/skills/phase-review-gate/SKILL.md` -- nexus-hxa24
- `codex/conexus/skills/plan-audit/SKILL.md` -- nexus-hxa24
- `codex/conexus/skills/plan-first/SKILL.md` -- nexus-hxa24
- `codex/conexus/skills/plan-validation/SKILL.md` -- nexus-hxa24
- `codex/conexus/skills/rdr-accept-checklist/SKILL.md` -- nexus-hxa24
- `codex/conexus/skills/rdr-accept/SKILL.md` -- nexus-hxa24
- `codex/conexus/skills/rdr-audit-checklist/SKILL.md` -- nexus-hxa24
- `codex/conexus/skills/rdr-audit/SKILL.md` -- nexus-hxa24
- `codex/conexus/skills/rdr-close/SKILL.md` -- nexus-hxa24
- `codex/conexus/skills/rdr-create/SKILL.md` -- nexus-hxa24
- `codex/conexus/skills/rdr-fix-checklist/SKILL.md` -- nexus-hxa24
- `codex/conexus/skills/rdr-fix/SKILL.md` -- nexus-hxa24
- `codex/conexus/skills/rdr-gate-checklist/SKILL.md` -- nexus-hxa24
- `codex/conexus/skills/rdr-gate/SKILL.md` -- nexus-hxa24
- `codex/conexus/skills/rdr-list/SKILL.md` -- nexus-hxa24
- `codex/conexus/skills/rdr-research/SKILL.md` -- nexus-hxa24
- `codex/conexus/skills/rdr-show/SKILL.md` -- nexus-hxa24
- `codex/conexus/skills/receiving-review/SKILL.md` -- nexus-hxa24
- `codex/conexus/skills/research-synthesis/SKILL.md` -- nexus-hxa24
- `codex/conexus/skills/research/SKILL.md` -- nexus-hxa24
- `codex/conexus/skills/review-code/SKILL.md` -- nexus-hxa24
- `codex/conexus/skills/serena-code-nav/SKILL.md` -- nexus-hxa24
- `codex/conexus/skills/setup/SKILL.md` -- nexus-hxa24
- `codex/conexus/skills/strategic-planner/SKILL.md` -- nexus-hxa24
- `codex/conexus/skills/strategic-planning/SKILL.md` -- nexus-hxa24
- `codex/conexus/skills/substantive-critic/SKILL.md` -- Codex copy of the substantive-critic change (gh1706)
- `codex/conexus/skills/substantive-critic/SKILL.md` -- nexus-hxa24; Codex copy of the substantive-critic change (gh1706)
- `codex/conexus/skills/substantive-critique/SKILL.md` -- Codex copy of the substantive-critique change (gh1706)
- `codex/conexus/skills/substantive-critique/SKILL.md` -- nexus-hxa24
- `codex/conexus/skills/test-validate/SKILL.md` -- nexus-hxa24
- `codex/conexus/skills/test-validator/SKILL.md` -- nexus-hxa24
- `codex/conexus/skills/tumbler-footnotes/SKILL.md` -- nexus-hxa24
- `codex/conexus/skills/tutorial/SKILL.md` -- nexus-hxa24
- `codex/conexus/skills/upgrade/SKILL.md` -- nexus-hxa24
- `codex/conexus/skills/why-was-this-written/SKILL.md` -- nexus-hxa24
- `codex/conexus/skills/writing-nx-skills/SKILL.md` -- nexus-hxa24
- `conexus/agents/code-review-expert.md` -- gate_record call passes role (gh1706)
- `conexus/agents/developer.md` -- gate_record call lists role (gh1706)
- `conexus/agents/substantive-critic.md` -- gate_record call passes role (gh1706)
- `conexus/skills/nexus/reference.md` -- the tool count line says 50 agent tools plus 3 hook tools (nexus-c6t9v)
- `conexus/skills/orchestration/reference.md` -- a confirm record passes role (gh1706)
- `conexus/skills/orchestration/SKILL.md` -- round-2 confirmations are separate records per role (gh1706)
- `conexus/skills/substantive-critique/SKILL.md` -- the write-back line passes role (gh1706)

## [8.9.0] - 2026-12-15

Plugin version aligned with conexus 8.9.0. These plugin changes become live at this pin; the list below is the ledger `conexus/PENDING_RELEASE.md` carried.

- `conexus/agents/architect-planner.md` -- the start-of-work T3 read names corpus="knowledge" (prior work; code: Read, Grep), so a dispatched agent no longer searches every code__ collection (search-503)
- `conexus/agents/code-review-expert.md` -- the start-of-work T3 read names corpus="knowledge" (prior work; code: Read, Grep), so a dispatched agent no longer searches every code__ collection (search-503)
- `conexus/agents/codebase-deep-analyzer.md` -- the start-of-work T3 read names corpus="knowledge" (prior work; code: Read, Grep), so a dispatched agent no longer searches every code__ collection (search-503)
- `conexus/agents/debugger.md` -- the start-of-work T3 read names corpus="knowledge" (prior work; code: Read, Grep), so a dispatched agent no longer searches every code__ collection (search-503)
- `conexus/agents/deep-analyst.md` -- the start-of-work T3 read names corpus="knowledge" (prior work; code: Read, Grep), so a dispatched agent no longer searches every code__ collection (search-503)
- `conexus/agents/deep-research-synthesizer.md` -- the start-of-work T3 read names corpus="knowledge" (prior work; code: Read, Grep), so a dispatched agent no longer searches every code__ collection (search-503)
- `conexus/agents/developer.md` -- the start-of-work T3 read names corpus="knowledge" (prior work; code: Read, Grep), so a dispatched agent no longer searches every code__ collection (search-503)
- `conexus/agents/strategic-planner.md` -- the start-of-work T3 read names corpus="knowledge" (prior work; code: Read, Grep), so a dispatched agent no longer searches every code__ collection (search-503)
- `conexus/agents/substantive-critic.md` -- the start-of-work T3 read names corpus="knowledge" (prior work; code: Read, Grep), so a dispatched agent no longer searches every code__ collection (search-503)
- `conexus/agents/test-validator.md` -- the start-of-work T3 read names corpus="knowledge" (prior work; code: Read, Grep), so a dispatched agent no longer searches every code__ collection (search-503)
- `conexus/hooks/scripts/_tuple_sender.py` -- checks current engine bindings for senders without local files (nexus-didxm)
- `conexus/hooks/scripts/mailbox_drain.py` -- resolves standalone senders within the drain budget (nexus-didxm)
- `conexus/skills/upgrade/SKILL.md` -- documents `nx upgrade --client-steps`
- `.agents/plugins/marketplace.json` and `codex/conexus`, `codex/sn`, `codex/conexus-prose-edit` -- new: the Codex marketplace and the three Codex packages, rendered from the Claude plugin sources and pinned to v8.9.0 (nexus-hxa24)

## [8.8.0] - 2026-12-14

Plugin version aligned with conexus 8.8.0. These plugin changes become live at this pin; the list below is the ledger `conexus/PENDING_RELEASE.md` carried.

- `conexus/agents/developer.md` -- the caller owns close behind the stacked-review gate, and the agent commits only when its brief says to; the Monitor bullet loses its incident date (prompt audit 2026-12-09)
- `conexus/agents/strategic-planner.md` -- an incident date becomes "In one observed run" in the round-count passage; the rule is unchanged (prompt audit 2026-12-09)
- `conexus/commands/continuation.md` -- the example handoff path is a generic placeholder (prompt audit 2026-12-09)
- `conexus/hooks/scripts/_audience.py` -- reads the `session_state_post` user setting, default off; the Windows profile lookup moves to `_audience_profile.py` (nexus-9hs8z.6)
- `conexus/hooks/scripts/_audience_profile.py` -- new; the Windows profile-directory lookup moved out of `_audience.py` and imported lazily (nexus-9hs8z.6)
- `conexus/hooks/scripts/_endpoint_resolve.py` -- `pinned_endpoint` takes the account's config directory from its caller and a `lease_margin`, so the session-state helper resolves its endpoint and credential as the telemetry senders do (nexus-9hs8z.12)
- `conexus/hooks/scripts/session_state_post.py` -- new; the detached helper that posts a session's state to `session/state` with replace and bounded retries, its endpoint pinned to the account config; inert until the `session_state_post` setting is on (nexus-9hs8z.7, nexus-9hs8z.12)
- `conexus/skills/catalog/SKILL.md` -- `implements-heuristic` is described as a legacy type that no current code writes, and existing edges remain (prompt audit 2026-12-09)
- `conexus/skills/orchestration/SKILL.md` -- incident ids and dates removed from the false-loss, VERIFY, debugger and ratchet passages; the rules are unchanged (prompt audit 2026-12-09)
- `conexus/hooks/scripts/routing/_lib.py` -- the routing poster opens through its bearer opener and no longer calls `install_opener`. No change for users (the poster runs in a one-shot child); an in-process post in tests no longer leaves urllib's process-wide opener refusing redirects (binary-download fallback 302 leak, 2026-12-10)
- `conexus/skills/tutorial/SKILL.md` -- loop step (b) starts a stopped local service with `nx daemon service start` once and re-runs `nx doctor` when doctor prints `T3 mode: local` and every ✗ row is a service-down row, instead of stopping before any lesson can teach the start; any other failure still stops (nexus-c3y18)
- `conexus/launch/nx_setup.py` -- the credentials page answers a refused POST (404, 403, 400, 413), then reads out the body the peer still sends for at most one second and 256 KiB before it closes, so a Windows browser sees the refusal and not a connection abort (windows-pg-bundle-rehearsal setup-page flake)
- `conexus/hooks/scripts/stop_wake_guard.py` -- when the closing text would block and the transcript shows a task notification this turn queued and nothing consumed yet, the block says a background task has finished and asks for its result to be read, instead of saying nothing is armed; the block log line ends in `queued=<n>` (wake-guard false alarm, 2026-12-12)
- `conexus/hooks/scripts/routing/_git_target.py` -- row A judges a `clone` or `init` run outside the main checkout by the path it writes, and follows an alias the command defines through other aliases and quotes to the verb it runs; a body it cannot read denies (nexus-h0krx.1)
- `conexus/hooks/scripts/routing/_git_target_tables.py` -- the clone and init flag tables for that rule: the flags a clone or init may carry in the main checkout, the boolean flags that hide no path, and `--template` and abbreviated flags read by their value (nexus-h0krx.1)
- `conexus/skills/rdr-close/SKILL.md` -- the override record carries a `kind:` (`fixed-not-rerun`, `accepted-gap` or `critic-wrong`), the partial branch asks for it, and the 20% advisory-mode sentence is replaced by the audit's tuning flag on real overrides
- `conexus/skills/rdr-gate-checklist/SKILL.md` -- a round opened to review a design change the user ruled is marked with `rdr-verdict --ruling <ref>`, which writes `ruling: <ref>` on the gate record and restarts the round count

## [8.7.1] - 2026-12-08

Plugin version aligned with conexus 8.7.1. These plugin changes become live at this pin; the list below is the ledger `conexus/PENDING_RELEASE.md` carried.

- `conexus/skills/tutorial/rdr/01a-bootstrap.md` -- a new first step checks the storage service with `nx daemon service status` before anything needs it; the later steps are renumbered (nexus-c3y18.15.13)
- `conexus/skills/tutorial/rdr/01b-the-practice-repository.md` -- the opening guard and the rdr-create step are reworded, the bootstrap commit uses its message exactly with no trailer, and the pass check allows the other docs/rdr files (nexus-c3y18.15.13)
- `conexus/skills/tutorial/rdr/02-research.md` -- the two research records are added one at a time, never both `research_add` calls in one message (nexus-c3y18.15.13)
- `conexus/skills/tutorial/rdr/03-the-gate.md` -- the draft commit before the gate uses its message exactly, with no trailer (nexus-c3y18.15.13)
- `conexus/skills/tutorial/rdr/04-fix-the-findings.md` -- the fix commit uses its message exactly, with no trailer (nexus-c3y18.15.13)
- `conexus/skills/tutorial/rdr/06-accept.md` -- the fixture commit uses its message exactly, with no trailer (nexus-c3y18.15.13)
- `conexus/skills/tutorial/rdr/07-close-and-cleanup.md` -- cleanup runs without asking the learner for a yes, since every delete is guarded by the note's `created:` lines (nexus-c3y18.15.13)
- `conexus/skills/tutorial/rdr/TRACK.md` -- the paid-steps sentence now says that lesson 3 asks the yes for the gate critic, that lesson 5 asks the opt-in for the fix check and then the re-gate, that a no takes the free path, and that no paid step runs without a yes (nexus-c3y18.15.13)

## [8.7.0] - 2026-12-06

Plugin version aligned with conexus 8.7.0. These plugin changes become live at this pin; the list below is the ledger `conexus/PENDING_RELEASE.md` carried.

- `conexus/skills/tutorial/SKILL.md` -- new `tutorial` skill: the start-order loop, rules, progress note and cleanup guards, team lessons, agent-delegating sections (RDR-262 Phase 1); the `rdr` argument, its note project and guard changes (RDR-263 Phase 1)
- `conexus/skills/tutorial/lessons/01-setup-and-tiers.md` -- lesson 1, setup check and the three tiers (RDR-262 Phase 1)
- `conexus/skills/tutorial/lessons/02-memory-in-practice.md` -- lesson 2, memory in practice (RDR-262 Phase 1)
- `conexus/skills/tutorial/lessons/03-agents-and-a-shared-brief.md` -- lesson 3, agents and a shared brief (RDR-262 Phase 1)
- `conexus/skills/tutorial/lessons/04-a-second-session-and-mail.md` -- lesson 4, a second session and mail (RDR-262 Phase 1)
- `conexus/skills/tutorial/lessons/05-the-board-and-asks.md` -- lesson 5, the board and asks (RDR-262 Phase 1)
- `conexus/skills/tutorial/lessons/06-guardrails.md` -- lesson 6, guardrails: the sandbox, a temporary repository and the strictest-wins settings rule (RDR-262 Phase 1)
- `conexus/skills/tutorial/lessons/07-review-discipline.md` -- lesson 7, review discipline: two reviewer agents on an exercise input (RDR-262 Phase 1); a link to `/conexus:tutorial rdr` (RDR-263 Phase 1)
- `conexus/skills/tutorial/lessons/08-team-lessons.md` -- lesson 8, team lessons from `.nexus/tutorial/`, and removing the sandbox (RDR-262 Phase 1)
- `conexus/registry.yaml` -- `tutorial` under `standalone_skills` (RDR-262 Phase 1); one trigger for learning the RDR loop (RDR-263 Phase 1)
- `conexus/README.md` -- skill count 40 to 41 (RDR-262 Phase 1)
- `conexus/skills/rdr-close/SKILL.md` -- the Step 4 reindex check resolves the RDR file from `$RDR_DIR` in any of the three file-name styles (one match or stop), stops on an empty diff instead of skipping, drops the diff's file headers, and its key filter accepts hyphenated and empty-valued keys (`reviewed-by`, a blank `accepted_date:`), so a frontmatter-only close prints nothing and skips the reindex; the Abandoned and Superseded flows use the same resolved file
- `conexus/skills/tutorial/rdr/TRACK.md` -- the `rdr` track of the tutorial: lesson ids and file names, pick rule, progress-note line, sandbox bounds, paid steps (RDR-263 Phase 1)
- `conexus/skills/tutorial/rdr/fixtures/greet` -- the toy program of the `rdr` track, which cuts its greeting at 40 characters (RDR-263 Phase 1)
- `conexus/skills/tutorial/rdr/fixtures/vendor/split_lines` -- the vendored helper that lesson 2's spike runs (RDR-263 Phase 1)
- `conexus/skills/tutorial/rdr/fixtures/draft-001.md` -- the draft RDR body that lesson 1b writes, with the planted contradiction (RDR-263 Phase 1)
- `conexus/skills/tutorial/rdr/fixtures/lesson2-key-discoveries.md` -- the two Key Discoveries entries that lesson 2 appends (RDR-263 Phase 1)
- `conexus/skills/tutorial/rdr/fixtures/critique-001-r1.md` -- the labelled round-1 fixture critique, with one Critical (RDR-263 Phase 1)
- `conexus/skills/tutorial/rdr/fixtures/critique-001-r2.md` -- the labelled round-2 fixture critique, with no Critical (RDR-263 Phase 1)
- `conexus/skills/tutorial/rdr/fixtures/fixture-002.md` -- the fixture copy of the toy RDR for lessons 6 and 7, with `reviewed-by: self` (RDR-263 Phase 1)
- `conexus/skills/tutorial/rdr/fixtures/critique-002-r1.md` -- the labelled round-1 fixture critique of the fixture copy, with no Critical (RDR-263 Phase 1)
- `conexus/skills/tutorial/rdr/01a-bootstrap.md` -- lesson 1a of the `rdr` track: the practice repository, the by-hand bootstrap, and the restart (RDR-263 Phase 1)
- `conexus/skills/tutorial/rdr/01b-the-practice-repository.md` -- lesson 1b: the two-name and empty-project guard, then RDR 001 from the shipped draft (RDR-263 Phase 1)
- `conexus/skills/tutorial/rdr/02-research.md` -- lesson 2: a spike and an assumed finding, recorded with `rdr-research` (RDR-263 Phase 1)
- `conexus/skills/tutorial/rdr/03-the-gate.md` -- lesson 3: the gate's free layers, the fixture critique or one paid critic run, and the verdict (RDR-263 Phase 1)
- `conexus/skills/tutorial/rdr/04-fix-the-findings.md` -- lesson 4: the pre-edit research entry, the one-site fix and its commit (RDR-263 Phase 1)
- `conexus/skills/tutorial/rdr/05-fix-check-and-regate.md` -- lesson 5: the fix check and the round-2 re-gate, free or on four named yeses (RDR-263 Phase 1)
- `conexus/skills/tutorial/rdr/06-accept.md` -- lesson 6: accept on the fixture copy, with the planning handoff declined and its chain printed (RDR-263 Phase 1)
- `conexus/skills/tutorial/rdr/07-close-and-cleanup.md` -- lesson 7: the Abandoned close with its diff check, then cleanup (RDR-263 Phase 1)
- `conexus/skills/mailbox/SKILL.md` -- the template line says `session` is retired with `instance` (client stopped sending it in v8.6.0, the engine refuses it); it ships with the engine half of this paired release (RDR-253 Phase 2 step 7, nexus-hczdo.2.1)

## [8.6.0] - 2026-12-03

Plugin version aligned with conexus 8.6.0. These plugin changes become live at this pin; the list below is the ledger `conexus/PENDING_RELEASE.md` carried.

- `conexus/hooks/scripts/compact_checkpoint.py` -- RDR-253 Phase 2: the checkpoint finds the session's threads board entry by its `identity:` line only (the identity a token file binds the session id to); an entry with a `session:` line and no `identity:` line is not found, and a session with no token file finds none. The exact-title fallback is kept, taken only when that entry's own `identity:` line matches. The no-restore notice no longer names the `session:` line. The checkpoint file's own `- session:` line is kept as information (nothing reads it back as a key).
- `conexus/hooks/scripts/_identity_lookup.py` -- docstring only: a hook with no token file has no identity and finds no board entry (RDR-253 Phase 2).
- `conexus/skills/asks/SKILL.md` -- the refusal list names the `identity:` line, not the `session:` id (RDR-253 Phase 2).
- `conexus/hooks/scripts/mailbox_drain.py` -- drains only `mailbox/<identity>`, never `mailbox/<session id>` (nexus-hczdo.2.1, RDR-253 Phase 2).
- `conexus/skills/mailbox/SKILL.md` -- mail is addressed by identity id or seat name; the session mailbox, the `directory/<name>` lease and `nx tuple directory` are gone (nexus-hczdo.2.1).
- `conexus/skills/peer-messaging/SKILL.md` -- a send to a peer goes to its identity id or seat name, never a session id or `ListAgents` name (nexus-hczdo.2.1).
- `conexus/skills/orchestration/SKILL.md` -- the T1 scope note no longer names the retired machine-wide `current_session` file; a process's session id is `NX_SESSION_ID`, `CLAUDE_CODE_SESSION_ID` or its own identity token file (RDR-253 Phase 2, nexus-hczdo.2.1).

## [8.5.16] - 2026-12-03

Plugin version aligned with conexus 8.5.16. These plugin changes become live at this pin; the list below is the ledger `conexus/PENDING_RELEASE.md` carried.

- `conexus/agents/code-review-expert.md` -- its RECOVER line exempts an independent reviewer from the T1 search and says what an exempt reviewer does with an incomplete brief. It pairs with the SubagentStart hook's T1 wording (src/nexus/hooks/subagent_start.py) and ships with the client release that carries it, nexus-y1ijm.4.
- `conexus/agents/substantive-critic.md` -- its RECOVER line exempts an independent reviewer from the T1 search and says what an exempt reviewer does with an incomplete brief. It pairs with the SubagentStart hook's T1 wording (src/nexus/hooks/subagent_start.py) and ships with the client release that carries it, nexus-y1ijm.4.
- `conexus/agents/test-validator.md` -- its RECOVER line exempts an independent reviewer from the T1 search and says what an exempt reviewer does with an incomplete brief, and a new acceptance-bar section gives it the NO ACCEPTANCE BAR rule. It pairs with the SubagentStart hook's T1 wording (src/nexus/hooks/subagent_start.py) and ships with the client release that carries it, nexus-y1ijm.4.
- `conexus/resources/agent-shared/CONTEXT_PROTOCOL.md` -- the T1 search steps (search order, sibling context, RECOVER) now exempt an independent reviewer whose brief says so, say what an exempt reviewer does with an incomplete brief, and state that the exception covers T1 only. It pairs with the SubagentStart hook's RECOVER sentence (src/nexus/hooks/subagent_start.py) and ships with the client release that carries it, nexus-y1ijm.4.
- `conexus/skills/upgrade/SKILL.md` -- the pointer to the list of what does not reach the managed cloud now names docs/runbooks/installs-that-predate-postgres.md, where the migration runbook's per-incident content moved. It ships with the client release that carries the same docs change.
- `conexus/commands/setup.md` -- the instruction for a CLI too old to carry the setup tools now says that only a CLI older than 7.20.0 on the `uv tool install` layout needs `uv tool upgrade conexus` first; from 7.20.0 `nx self install` moves it onto the generation layout itself. The text is the only change; it ships with the next client release.
- `conexus/skills/upgrade/SKILL.md` -- the upgrade skill says `nx self install` moves a legacy `uv tool install` copy onto the generation layout (it no longer says the command refuses there and `uv tool upgrade conexus` is the step), and it describes `nx upgrade` by what it does (engine, PDF carry-forward, service restart on an interactive run, data rungs, plugins), and it warns that `uv tool upgrade conexus` and `uv tool install --force conexus` can take the `nx` shims back. The skill text is the only change; it ships with the next client release.

## [8.5.15] - 2026-12-02

Plugin version aligned with conexus 8.5.15. These plugin changes become live at this pin; the list below is the ledger `conexus/PENDING_RELEASE.md` carried.

- `conexus/agents/` (architect-planner, code-review-expert, codebase-deep-analyzer, debugger, deep-analyst, deep-research-synthesizer, developer, strategic-planner, substantive-critic, test-validator) -- each cut body opens with the start-of-work reads line again (T3, T2 and T1 before substantive work), with the independent-reviewer exception for T1; since 8.5.12 the line lived only in the SubagentStart protocol block and agents skipped it (nexus-y1ijm.4).

## [8.5.14] - 2026-12-01

Plugin version aligned with conexus 8.5.14. These plugin changes become live at this pin; the list below is the ledger `conexus/PENDING_RELEASE.md` carried.

- `conexus/hooks/scripts/routing/_git_target.py` -- the row A deny text names the target as a main checkout, not a linked worktree, and says to stop and hand back without rewording or rerouting (nexus-h0krx.1).
- `conexus/hooks/scripts/routing/_git_target_oracle.py`, `routing/_git_target_gate.py`, `routing/subagent_git_write_requires_orchestrator.py` -- logging only for the RDR-260 Phase 2 soak: the oracle and gate log the denied target and reason in a form that survives the routing log cut, and a crash of the target rule logs one routing line; nothing changes what the guard denies (nexus-h0krx.2).

## [8.5.13] - 2026-11-30

Plugin version aligned with conexus 8.5.13. These plugin changes become live at this pin; the list below is the ledger `conexus/PENDING_RELEASE.md` carried.

- `conexus/agents/` (architect-planner, code-review-expert, codebase-deep-analyzer, debugger, deep-analyst, developer, substantive-critic) -- the agent bodies stop saying the agent lacks the Agent tool; dispatch stays the caller's job, and the developer's stranded-turn rule hands back through SubagentHandback where it exists (nexus-y1ijm.2).
- `conexus/skills/orchestration/SKILL.md`, `conexus/skills/peer-messaging/SKILL.md` -- the Review Gate no longer says reviewers cannot dispatch; a dispatched agent reports through SubagentHandback where it has the tool, else SendMessage (nexus-y1ijm.2).
- `conexus/hooks/scripts/routing/subagent_git_write_requires_orchestrator.py` -- the strict-mode deny says to stop and hand back to the caller, and that hiding a denied command behind a symlink, script or wrapper is a violation (it said rephrase); the hand-back advice names SubagentHandback first (nexus-y1ijm.2).
- `sn/hooks/scripts/subagent_start.py` -- an agent type that is a plain file name has its Serena and Context7 sections dropped when its own `.claude/agents/<type>.md` denies the server in `disallowedTools` (nexus-y1ijm.4).

## [8.5.12] - 2026-11-30

Plugin version aligned with conexus 8.5.12. These plugin changes become live at this pin; the list below is the ledger `conexus/PENDING_RELEASE.md` carried, grouped.

- `conexus/hooks/hooks.json`, `conexus/hooks/scripts/_audience.py` -- the SubagentStart hook `hook_subagent_rules` and the settings keys `subagent_rules` and `subagent_rules_agents` in `.nexus/project.json` (RDR-261 Phase 1, nexus-y1ijm.2).
- `conexus/agents/` (architect-planner, code-review-expert, codebase-deep-analyzer, debugger, deep-analyst, deep-research-synthesizer, developer, strategic-planner, substantive-critic, test-validator) -- the agent bodies are cut to their keep-lists; the shared Pre-flight, Post-flight and Tool Reference text is sent once by the SubagentStart protocol block.
- `conexus/skills/asks/SKILL.md` -- a reply that changes any answer holds every answer and echoes the revised set again for confirmation.
- `conexus/hooks/scripts/_append_atomic.py` -- the Windows append-only open goes through `_winapi.CreateFile`, falling back to ctypes.
- `conexus/hooks/scripts/routing/subagent_git_write_requires_orchestrator.py`, `routing/_git_target*.py`, `routing/registry.yaml`, `nx_hook_shim.py` -- RDR-260 row A: `subagent_git: target` is the seatbelt plus a rule that makes the primary checkout read-only to subagent git (resolved target, fail closed, no escape comment); deny texts say to stop and hand back (nexus-h0krx.1).

## [8.5.11] - 2026-11-29

Plugin version aligned with conexus 8.5.11. These plugin changes become live at this pin.

- `conexus/hooks/scripts/_append_atomic.py` (new), `conexus/hooks/scripts/_audience.py`, `conexus/hooks/scripts/compact_checkpoint.py`, `conexus/hooks/scripts/routing/_lib.py`, `conexus/hooks/scripts/stop_wake_guard.py`, `conexus/hooks/scripts/version_lockstep_action.py` -- the hook scripts' log writers (`hook.log`, `lockstep.log`, the routing events) append through one append-only handle on Windows, where the CRT's O_APPEND is a seek then a separate write and concurrent writers overwrote each other's lines.
- `conexus/README.md` -- the layout lists the new shared helper `_append_atomic.py`.

## [8.5.10] - 2026-11-29

Plugin version aligned with conexus 8.5.10. These plugin changes become live at this pin; the list below is the ledger `conexus/PENDING_RELEASE.md` carried, grouped.

- `conexus/hooks/scripts/_audience.py`: `show` labels a missing project file "(no checkout)" outside a git checkout, instead of "(no account home)", nexus-sby49; `telemetry_child_env` also drops `SSLKEYLOGFILE` and `OPENSSL_CONF` from the telemetry child's environment (a project's settings can set them; on Windows the first kills a process that makes a default TLS context), nexus-ec37o; a new project-only text key `commit_scope_audit` with its provenance label (inert in the plugin alone: only the client's `nx command-context continuation` prints it), nexus-sby49. A second project-only key, `release_tag_check` (boolean, default false), has its reader `release_tag_check`, nexus-sby49.
- `conexus/hooks/audience.yaml`: removed from the plugin. The audience manifest is maintainer-only and no shipped hook reads it, so it lives in the source repository now (nexus-sby49).
- `conexus/hooks/scripts/_endpoint_resolve.py`: the bearer TLS context sets TLS 1.2 as an explicit floor (`minimum_version`), matching the CLI's `bearer_transport`; behaviour is unchanged (Python's client default is already TLS 1.2), the floor is now stated, nexus-ec37o. The module also drops `SSLKEYLOGFILE` and `OPENSSL_CONF` from the hook process's environment at import, before it builds a TLS context (nexus-ec37o).
- `conexus/launch/nx_setup.py`: the `nx setup` check's tokenless `GET /version` takes the proxy and extra CA of `config.yml` (`_endpoint_resolve.bearer_opener`); the two requests that carry the token take no proxy, no redirect and the trust store with no environment in it, nexus-ec37o.
- `conexus/hooks/scripts/compact_checkpoint.py`: drops `SSLKEYLOGFILE` and `OPENSSL_CONF` from the process environment before its first import (a project's settings can set them; OpenSSL reads the second when it starts and the first kills a Windows process), nexus-ec37o.
- `conexus/hooks/scripts/nx_hook_shim.py`: drops `SSLKEYLOGFILE` and `OPENSSL_CONF` from the process environment before its first import (a project's settings can set them; OpenSSL reads the second when it starts and the first kills a Windows process), nexus-ec37o.
- `conexus/hooks/scripts/nx_setup_notice.py`: drops `SSLKEYLOGFILE` and `OPENSSL_CONF` from the process environment before its first import (a project's settings can set them; OpenSSL reads the second when it starts and the first kills a Windows process), nexus-ec37o.
- `conexus/hooks/scripts/routing/credential_print_guard.py`: drops `SSLKEYLOGFILE` and `OPENSSL_CONF` from the process environment before its first import (a project's settings can set them; OpenSSL reads the second when it starts and the first kills a Windows process), nexus-ec37o.
- `conexus/hooks/scripts/routing/destructive_action_advice.py`: drops `SSLKEYLOGFILE` and `OPENSSL_CONF` from the process environment before its first import (a project's settings can set them; OpenSSL reads the second when it starts and the first kills a Windows process), nexus-ec37o.
- `conexus/hooks/scripts/routing/subagent_git_write_requires_orchestrator.py`: drops `SSLKEYLOGFILE` and `OPENSSL_CONF` from the process environment before its first import (a project's settings can set them; OpenSSL reads the second when it starts and the first kills a Windows process), nexus-ec37o.
- `conexus/hooks/scripts/settings_notice.py`: drops `SSLKEYLOGFILE` and `OPENSSL_CONF` from the process environment before its first import (a project's settings can set them; OpenSSL reads the second when it starts and the first kills a Windows process), nexus-ec37o.
- `conexus/hooks/scripts/stop_wake_guard.py`: drops `SSLKEYLOGFILE` and `OPENSSL_CONF` from the process environment before its first import (a project's settings can set them; OpenSSL reads the second when it starts and the first kills a Windows process), nexus-ec37o.
- `conexus/hooks/scripts/version_lockstep_hook.py`: drops `SSLKEYLOGFILE` and `OPENSSL_CONF` from the process environment before its first import (a project's settings can set them; OpenSSL reads the second when it starts and the first kills a Windows process), nexus-ec37o.
- `conexus/launch/nx_launch.py`: drops `SSLKEYLOGFILE` and `OPENSSL_CONF` from the process environment before its first import (a project's settings can set them; OpenSSL reads the second when it starts and the first kills a Windows process), nexus-ec37o.
- `conexus/hooks/scripts/mailbox_drain.py`: the ask-answer frame says "the user" instead of a person's name and fences the relayed words with `user-words` in place of `sam-words`; nonce, record-sourced words and one-option authorization are unchanged (RDR-259 S6, nexus-sby49). The script also drops `SSLKEYLOGFILE` and `OPENSSL_CONF` from its environment before its first import, nexus-ec37o. The sender legend no longer cites a decision-record id (JDR-002), nexus-sby49.
- `conexus/commands/pdf-process.md`: the command says what to do with a URL input (download into its own empty directory, read the metadata from the source, index with `--enrich`, make title, author and year agree with the source, set the identity with `nx catalog update --source-uri`), drops `--enrich` from the batch loop, and sends the agent to the after-indexing file only when the user asked for those steps; its preamble lists the real PDFs (no worktree copies, `.venv` or ignored directories) and the existing knowledge subjects with document counts, pdf-process-pipeline.
- `conexus/resources/pdf-process/after-indexing.md`: new; the optional steps after indexing a PDF (aspects, citation links, related-work links, an integration note), read on demand by `/conexus:pdf-process`, pdf-process-pipeline.
- `conexus/commands/nx-preflight.md`: the summary reads a check printed as SKIP (nx doctor outlasting its bound, nx not installed) as a WARN, GH #1689.
- `conexus/hooks/scripts/compact_checkpoint.py`: a docstring only; it names the one-line placeholder the continuation's in-progress-beads subsection now carries where it used to say "bd unavailable or no results", GH #1689. It also reads in-flight bead ids of any repo prefix (the in-progress section's bd rows, else the board entry's `ref:` lines) instead of only `nexus-`, and takes the release-tag lookup from the new `release_tag_check` setting, nexus-sby49.
- `prose-edit/skills/prose-edit/SKILL.md`: the rejections row says `--remove N` prints the renumbered list that is left and is run once, a stdin run takes "Yes, apply." as no pick, and the apply-question exception names a bare apply, nexus-scmcs.
- `prose-edit/skills/prose-edit/markup-route.md`: a bare "Yes, apply." after a held query counts as No on the query, applies in the same turn (even when every edit is held), and leaves the voice-card question to step 13, nexus-scmcs.
- `conexus/hooks/scripts/routing/subagent_git_write_requires_orchestrator.py`: the linked-worktree probe asks git for its git dir and common dir in one `rev-parse` instead of two, one process fewer per subagent Bash call that reaches it; a reply that is not exactly two lines fails closed as a failed call does (no bead; found diagnosing the Windows test set timeout, 2026-11-27).
- `conexus/skills/orchestration/SKILL.md`: Review Gate gains item 6, "Answer a finding in the product, not with a new check": a finding is answered by fixing the behaviour and adding a behaviour test of the product, never by a new check; a new accounting check (a check of the repository, not the product: a count, size, list or exact text of files) lands in report mode (it reports instead of blocking routine pushes; a numeric one fails only past its alarm line) with an owner, the incident it answers and, for a numeric value, an alarm line; any new check, gate, census or lint still pastes its first live run into its bead. The commit and test-validator items renumber to 7 and 8. Skill text only, no hook or setting, nexus-2jomg.9.
- `conexus/commands/continuation.md`: Step 0 says a tripped retro threshold files a bead for its cause, not a mechanization bead; the fix is a change to the behaviour that tripped it, and a new accounting check follows the review gate's rule on answering a finding. Command text only, nexus-2jomg.9.
- `conexus/hooks/scripts/_cli_lookup.py`: the lookup reads `<tools>/current` as a pointer FILE (the Windows pointer since RedirectionGuard refuses a junction made without administrator rights), and falls back to `readlink` for the symlink or junction of an earlier install, nexus-f9bgu.47.
- `conexus/hooks/scripts/version_lockstep_action.py`: `generation_install_present` accepts a pointer file naming an existing generation, as `current` is on Windows now, nexus-f9bgu.47.
- `conexus/hooks/scripts/_session_facts.py`: board lines name release tags (`engine-service-vX.Y.Z`, a bare `0.1.N`, `conexus X.Y.Z`) as checkable facts only when the project sets `release_tag_check`; off, no tag is recognised and no origin lookup runs, nexus-sby49.
- `conexus/hooks/scripts/routing/README.md`: removed from the plugin. The maintainer-facing README (it named a person and bead ids) moved to the source repository's docs (nexus-sby49).
- `conexus/skills/mailbox/SKILL.md`: the sender-claim rule and the `from` note drop the decision-record id (JDR-002), nexus-sby49.
- `conexus/skills/orchestration/reference.md`: the implementer-brief git rule says "never a protected branch such as `main`" instead of naming `develop`, nexus-sby49.
- `conexus/skills/writing-nx-skills/SKILL.md`: generic skill-authoring guidance only; the steps that need the nexus repository (its structure test, `registry.yaml`, the SessionStart text) moved to the repository's own `.claude/skills`, and the skill says "run your project's plugin-structure checks", nexus-sby49.
- `conexus/skills/orchestration/SKILL.md`: drops the JDR-001 citation from the notification rule, nexus-sby49.
- `conexus/hooks/scripts/routing/registry.yaml`: a comment only; it points at the audience manifest kept in the source repository, nexus-sby49.
- `conexus/skills/writing-nx-skills/promotion.md`: a hook target is live once it has its entry in "the project's plugin audience manifest" instead of a file inside the plugin, nexus-sby49.
- `conexus/skills/upgrade/SKILL.md`: the upgrade skill says a collection rename is not refused before the engine restart and is refused for the length of one background move after it, instead of "refused until the restart"; text only, nexus-p2m1x.48.

## [8.5.9] - 2026-11-27

Plugin version aligned with conexus 8.5.9. These plugin changes become live at this pin; the list below is the ledger `conexus/PENDING_RELEASE.md` carried, grouped.

- `conexus/hooks/scripts/_audience.py`, `conexus/hooks/audience.yaml` -- the settings reader (RDR-259): one table of settings, `.nexus/project.json` (tighten-only) and `~/.config/nexus/conexus.json`, each checked and bounded, every problem reported, the strictness keys also read from `HEAD`; the audience manifest declares every hook registration, module and injected text as for every user, behind a named setting, or removed, nexus-sby49.3, nexus-sby49.14, nexus-sby49.18.
- `conexus/hooks/scripts/settings_notice.py`, `conexus/hooks/hooks.json` -- new UserPromptSubmit hook: the first prompt of a session says when a settings file has a problem, nexus-sby49.12.
- `conexus/hooks/scripts/routing/subagent_git_write_requires_orchestrator.py`, `routing/_git_admit.py`, `routing/_user_git_seatbelt.py`, `routing/registry.yaml`, `routing/README.md` -- the full subagent git guard is the `subagent_git: strict` setting and the short deny list is the default; read-only git and text that spells a verb are admitted, a few more worktree shapes pass, the deny text is shorter, nexus-5y47c, nexus-sby49.3, nexus-sby49.4.
- `conexus/hooks/scripts/routing/_lib.py`, `conexus/hooks/scripts/_endpoint_resolve.py`, `conexus/hooks/scripts/mailbox_drain.py` -- the routing events and the dispatch record are sent only when `telemetry` is true, to the engine the account names; a saved token or lease token goes only to the service it was issued for, so a repository's `NX_SERVICE_URL` or `NX_SERVICE_PORT` no longer carries it elsewhere, nexus-sby49.3, nexus-sby49.10, nexus-ec37o.
- `conexus/hooks/scripts/routing/destructive_action_advice.py`, `routing/credential_print_guard.py`, `stop_wake_guard.py`, `compact_checkpoint.py`, `_session_facts.py`, `version_lockstep_action.py`, `version_lockstep_hook.py` -- text neutral for users; advice rows warn and block only when listed; the compaction text and the unlanded-work count follow the project's settings and default branch, nexus-sby49.4, nexus-sby49.11.
- `conexus/agents/*.md`, `conexus/skills/*`, `conexus/commands/*`, `conexus/resources/*` -- internal RDR and bead ids removed from the text a session loads, meaning kept; the plan-library tool is named `answer_plan_search` and a saved plan is a retrieval plan; the relay's Bead field takes a tracking id; the orchestration reference gains a section on git in an implementer brief; `conexus/README.md` names the settings notice, nexus-sby49.3, nexus-sby49.4, nexus-5y47c, nexus-p2m1x.30.

## [8.5.8] - 2026-11-26

Plugin version aligned with conexus 8.5.8. This plugin change becomes live at this pin.

- `conexus/hooks/hooks.json` -- the PermissionRequest auto-approve entry is removed; auto-approve answers on PreToolUse only, so a user's own `ask` rule for a conexus tool prompts again, nexus-sby49.5.

## [8.5.7] - 2026-11-25

Plugin version aligned with conexus 8.5.7. These plugin changes become live at this pin.

- `conexus/hooks/scripts/_audience.py` -- new. Answers who a hook runs for: `maintainer()` (account flag file under the OS account's home, or a nexus marker in the checkout), `nexus_repo()`, `account_flag()`, the `remote-test-hosts` file reader and a once-per-session tripwire, nexus-sby49.2.
- `conexus/hooks/scripts/routing/_user_git_seatbelt.py` -- new. The git guard's short user-mode deny list (force pushes, forced branch deletes, reflog and gc pruning, hook-path and global config writes, discards of uncommitted work), nexus-sby49.2.
- `conexus/hooks/scripts/routing/subagent_git_write_requires_orchestrator.py` -- the full rule runs only for a maintainer; anyone else gets the seatbelt, so a user's subagent can commit, add, push, rebase and merge. `NX_REMOTE_TEST_HOSTS` is no longer read: the exempt ssh hosts come from `~/.config/nexus/remote-test-hosts`, nexus-sby49.2.
- `conexus/hooks/scripts/routing/registry.yaml` -- stale fail-open text corrected, nexus-sby49.2.
- `conexus/hooks/scripts/_interpreter.py` -- `reexec_if_needed()` re-execs only when its caller is the process's main script, so importing a hook script no longer replaces the importer, nexus-sby49.2.
- `conexus/agents/architect-planner.md`, `code-review-expert.md`, `codebase-deep-analyzer.md`, `debugger.md`, `deep-analyst.md`, `deep-research-synthesizer.md`, `developer.md`, `strategic-planner.md`, `substantive-critic.md`, `test-validator.md` -- `bd` steps run only where `.beads/` exists and nexus-tool steps are skipped when the tools are absent; the developer's no-commit rule gains "unless your brief tells you to commit" and the linked-worktree clause, nexus-sby49.2.
- `conexus/resources/agent-shared/CONTEXT_PROTOCOL.md` -- `bd` steps conditional on `.beads/`; the implementer no-commit line gains the brief and worktree clauses, nexus-sby49.2.
- `conexus/resources/agent-shared/RELAY_TEMPLATE.md` -- the `bd list` recovery step is conditional on `.beads/`, nexus-sby49.2.
- `conexus/skills/orchestration/SKILL.md` -- the no-commit lines gain the brief and worktree clauses, nexus-sby49.2.

## [8.5.6] - 2026-11-24

Plugin version aligned with conexus 8.5.6. These plugin changes become live at this pin; all are text changes to skills, agents, commands and shared resources.

- `conexus/skills/catalog/SKILL.md` -- `implements-heuristic` is a legacy type whose automated pass no longer runs (off since engine v0.1.57), and graph traversal excludes it by default, nexus-ybj1b.
- `conexus/skills/nexus/SKILL.md` -- the link-type line marks `implements-heuristic` legacy (no longer generated), nexus-ybj1b.
- `conexus/skills/rdr-close/SKILL.md` -- step 1 of catalog links no longer says the indexer auto-generates `implements-heuristic` links; it says to link a new RDR's files with `implements` directly, nexus-ybj1b.
- `conexus/agents/architect-planner.md` -- the T2 context line says only the SubagentStart hook injects it (SessionStart prints an index), 8.5.6 docs audit.
- `conexus/agents/code-review-expert.md` -- same T2 context line.
- `conexus/agents/codebase-deep-analyzer.md` -- same T2 context line; the bead is closed by the caller, not the agent; the search example names the bare `code` corpus.
- `conexus/agents/debugger.md` -- same T2 context line; the persistence default is T1 scratch (T3 only for validated findings); the caller closes the bead.
- `conexus/agents/deep-analyst.md` -- same T2 context line; T1-first persistence default; the caller closes the bead.
- `conexus/agents/deep-research-synthesizer.md` -- same T2 context line; a relay-specified T2 `ttl` omitted means permanent (there is no default 30); the collection example is a placeholder; the link-type list marks `implements-heuristic` legacy.
- `conexus/agents/developer.md` -- same T2 context line; no Agent tool and no commit stated in When to Delegate and PRODUCE; the review gate is the caller's policy, not a push guard; T2 default TTL is permanent.
- `conexus/agents/substantive-critic.md` -- same T2 context line.
- `conexus/agents/test-validator.md` -- same T2 context line.
- `conexus/commands/pdf-process.md` -- the collection argument is the bare subject, not a `knowledge__` name.
- `conexus/commands/rdr-audit.md` -- the RDR-067 link-context tumbler is looked up in the catalog, not hard-coded.
- `conexus/commands/rdr-gate.md` -- the preamble flag is `--skip-gaps`, the only override it honours; there is no `--skip-research`.
- `conexus/resources/agent-shared/CONTEXT_PROTOCOL.md` -- T1 lifetime and sharing, the restore advice for the shared tree, the PRODUCE and Beads rules for an implementer (no commit, no close), and the project-namespace count.
- `conexus/resources/agent-shared/ERROR_HANDLING.md` -- T1 scope and lifetime errors, and the collection-name rules for new knowledge subjects.
- `conexus/resources/agent-shared/MAINTENANCE.md` -- the search parameter is `limit`, not `n`.
- `conexus/resources/rdr/TEMPLATE.md` -- Revision History holds one dated line per gate round, not the findings.
- `conexus/skills/composition-probe/SKILL.md` -- the subagent's tool budget names the probe file write and the pinned runner it needs.
- `conexus/skills/decision-drift-review/SKILL.md` -- the plan's required binding is `change_set`, filled from the question; nothing raises when it is missing.
- `conexus/skills/document/SKILL.md` -- the document plan ends in a `compare`; no extract chain.
- `conexus/skills/mailbox/SKILL.md` -- `mailbox_send` resolves a name to a session or an identity mailbox; `address_kind` values are agent, session and identity.
- `conexus/skills/nexus/reference.md` -- tool count and list, the parameters the tables lacked, the nx_answer budget fields, store_get ids, no `--chunk-size`, and the collection-naming rule.
- `conexus/skills/orchestration/SKILL.md` -- the mid-turn message to an agent goes through `mailbox_send`.
- `conexus/skills/rdr-show/SKILL.md` -- the example catalog links show `implements` and mark `implements-heuristic` as an older edge.
- `conexus/skills/rdr-audit-checklist/SKILL.md` -- the RDR-067 tumbler is resolved through the catalog; the schedule subcommands read triggers the user installed by hand; the prompt loads from the shipped file first.
- `conexus/skills/rdr-gate-checklist/SKILL.md` -- the prior-art step lists collections with `collection_list`, not `store_list`.
- `conexus/skills/upgrade/SKILL.md` -- a section on the RDR-229 stamp moves and the one engine restart; the managed-cloud hop text points at the migration runbook for the carry list.
- `conexus/skills/why-was-this-written/SKILL.md` -- the plan's required binding is `symptom` only, filled from the question; the plan does one query, no link walk.
- `conexus/skills/writing-nx-skills/SKILL.md` -- bead text is appended with `--append-notes`; `--body-file` and `--description` replace the description.

## [8.5.5] - 2026-11-21

Plugin version aligned with conexus 8.5.5. No plugin file changed since 8.5.4.

## [8.5.4] - 2026-11-21

Plugin version aligned with conexus 8.5.4. No plugin file changed since 8.5.3.

## [8.5.3] - 2026-11-20

Plugin version aligned with conexus 8.5.3. These plugin changes become live at this pin.

- `conexus/hooks/scripts/compact_checkpoint.py` -- PreCompact and a new SessionEnd (matcher `clear`) mode write the identity-scratch resume pointer (RDR-253 Step 6 part 2).
- `conexus/hooks/scripts/_resume_pointer.py` -- new: the one-line resume pointer (thread, worktree, state, waiting_on; at most 1 KB).
- `conexus/hooks/hooks.json` -- a SessionEnd group with matcher `clear` running `compact_checkpoint.py end` (15 s).
- `conexus/skills/nexus/SKILL.md` -- a "Where a note goes" table (identity/<id>, project T2, memory files).
- `conexus/skills/orchestration/SKILL.md` -- a long job or wait started by hand registers itself as work its session owns.
- `conexus/README.md` -- the new SessionEnd row, and the SessionStart progressive-disclosure `session-context` row and `brief`.

## [8.5.2] - 2026-11-19

Plugin version aligned with conexus 8.5.2. These plugin changes become live at this pin.

- `conexus/hooks/scripts/stop_wake_guard.py` -- the Stop wake guard blocks a turn that ends on the session's own next step in the present tense at a clause start ("I'm doing X", "Next I'm starting X"), excluding a stated no-action, and a peer named only as recipient no longer counts as the wake (turn-end census, T2 nexus/turn-end-owned-idle-census-2026-11-19).
- `conexus/hooks/scripts/compact_checkpoint.py` -- after a compaction, once the user's last ask is done, the checkpoint tells the session to act on any open item with nothing to wait on and to say what it waits on; it never starts work the user held back, work needing the user's approval, or work another session owns.
- `conexus/hooks/scripts/_session_facts.py` -- the checkpoint's running-task row names the command when zsh wraps it as an unquoted `eval` word.

## [8.5.1] - 2026-11-19

Plugin version aligned with conexus 8.5.1. These plugin changes become live at this pin.

- `conexus/hooks/scripts/routing/subagent_git_write_requires_orchestrator.py` -- the subagent git-write guard denies `branch -f`, tag writes, `revert`, `pull` and `fetch` with a local destination in the primary checkout, and `submodule foreach` and `--output=` everywhere (8.4.1 review follow-up; remaining classes in nexus-nl41q).
- `conexus/hooks/scripts/_session_facts.py` -- the compaction checkpoint reads a board `worktree:` line's path without a trailing `(...)` note such as `(branch feature/x)`, so it no longer reports a live worktree as "no such path" and picks the worktree by its path.
- `conexus/skills/phase-review-gate/SKILL.md` -- the close step runs `nx memory gate-rollup --dry-run`, tells Sam the count and waits for his word before the real run (RDR-209 Phase 3, nexus-1gdv0.2); the verb ships in the client, so this waits for the client release.
- `conexus/skills/rdr-close/SKILL.md` -- step 3a rolls up the RDR's gate records with `nx memory gate-rollup --all` after a dry run and Sam's word (RDR-209 Phase 3, nexus-1gdv0.2); the verb ships in the client, so this waits for the client release.

## [8.5.0] - 2026-11-19

Plugin version aligned with conexus 8.5.0. These plugin changes become live at this pin.

- `conexus/agents/deep-research-synthesizer.md` -- the catalog `resolve` example names the corpus content types and says an unknown `corpus` fails the call (GH #1668); the behaviour ships in the client's MCP server, so this line waits for the client release.
- `conexus/hooks/scripts/_identity_lookup.py` -- new stdlib sibling that finds this session's identity (and its unexpired token) from the identity token files, for the hooks below (RDR-253 Step 5, nexus-hczdo.1.7); the identity binding ships in the client, so this waits for the client release.
- `conexus/hooks/scripts/compact_checkpoint.py` -- the PreCompact checkpoint finds the threads entry by its `identity:` line first, and never takes an entry naming another seat (nexus-hczdo.1.7). It also lists the identity's running work rows from `nx identity work list --running --json` (nexus-hczdo.1.9).
- `conexus/hooks/scripts/_tuple_sender.py` -- an identity-shaped `from` is labelled by the identity the stamped session is bound to, not unverified (nexus-hczdo.1.8).
- `conexus/hooks/scripts/mailbox_drain.py` -- the prompt drain also drains `mailbox/<identity>`, sending the identity token on every tuple request of that drain (nexus-hczdo.1.7).
- `conexus/skills/mailbox/SKILL.md` -- documents identity mailboxes, alias resolution, the 7-day rename notice and the identity `from` rule (nexus-hczdo.1.7).
- `conexus/skills/finishing-branch/SKILL.md` -- cleanup asks `nx identity may-stop worktree` first, stops on any nonzero exit, and chains `git worktree remove && nx identity work done` (RDR-253 Step 6, nexus-hczdo.1.9); the verbs ship in the client, so this waits for the client release.
- `conexus/skills/git-worktrees/SKILL.md` -- a new worktree registers itself as the identity's `worktree` work row (RDR-253 Step 6, nexus-hczdo.1.9); the verb ships in the client, so this waits for the client release.

## [8.4.1] - 2026-11-19

Plugin version aligned with conexus 8.4.1, a plugin-only patch off 8.4.0. These plugin changes become live at this pin.

- `conexus/hooks/scripts/routing/subagent_git_write_requires_orchestrator.py`: a subagent may run one literal `git -C <absolute linked-worktree root> <verb> ...` command from the primary cwd, with the verb and every flag on an allowlist that runs no command, discards no uncommitted work and moves no shared ref. Before, a subagent's cwd was always the primary checkout, so an agent dispatched by a worktree session could never commit there.

## [8.4.0] - 2026-11-18

Plugin version aligned with conexus 8.4.0. These plugin changes become live at this pin (the `PENDING_RELEASE.md` entries, now emptied).

- `conexus/hooks/scripts/stop_wake_guard.py`: nexus-x4jok: a CI-wait block steers to `nx ci wait --branch` for a release or PR branch.
- `conexus/skills/orchestration/SKILL.md`, `conexus/skills/orchestration/reference.md`: nexus-cn11i (GH #1661, the session half): the Working Rules no longer mandate the sequential-thinking tool; it is a step log any session may use, briefs never demand a count of reasoning steps, and the rule says why no mandate comes back.
- `conexus/skills/upgrade/SKILL.md`: nexus-6pfgb.43: the `retire-keys-sweep` rung: what it does at `nx upgrade`, that it defers on engine conditions, and that an accept goes to the user with the dry-run counts and what each accept destroys.

## [8.3.1] - 2026-11-18

Plugin version aligned with conexus 8.3.1, a plugin-only patch off 8.3.0. These plugin changes become live at this pin.

- `conexus/agents/architect-planner.md`, `code-review-expert.md`, `codebase-deep-analyzer.md`, `debugger.md`, `deep-analyst.md`, `deep-research-synthesizer.md`, `developer.md`, `strategic-planner.md`, `substantive-critic.md`, `test-validator.md`: GH #1661: the sequential-thinking sections, their numbered Thought templates, the "visible record" wording and the before-every-verdict tool mandates are removed. They asked the model to make its reasoning visible, the lead for the API classifier's `[reasoning_extraction]` stops. Each agent's method is unchanged.
- `conexus/skills/orchestration/reference.md`, `conexus/skills/architecture/SKILL.md`, `codebase-analysis/SKILL.md`, `deep-analysis/SKILL.md`, `research-synthesis/SKILL.md`, `strategic-planning/SKILL.md`, `substantive-critique/SKILL.md`: GH #1661: the Working Rules no longer call a thought the visible record, and the skills no longer say an agent uses the sequential-thinking tool.
- `conexus/mcp/sequential_thinking.py`: GH #1661: the tool and field descriptions describe a step log for the work instead of the model's own thinking (the server loads into every session); synced with upstream 2.2.0's annotations and its `MAX_THOUGHT_HISTORY` bound. Tool and field names are unchanged.

## [8.3.0] - 2026-11-16

Plugin version aligned with conexus 8.3.0. These plugin changes become live at this pin (the `PENDING_RELEASE.md` entries, now emptied).

- `conexus/commands/rdr-fix.md`, `conexus/skills/rdr-accept-checklist/SKILL.md`, `conexus/skills/rdr-fix-checklist/SKILL.md`, `conexus/skills/rdr-gate-checklist/SKILL.md`: nexus-3jjkg: the gate record carries `blob:`, and fix-check titles and the accept check key on the RDR file's blob, so a rebase before landing no longer orphans a gate record.
- `prose-edit/skills/prose-edit/SKILL.md`, `markup-route.md`, `scripts/brief.py`, `scripts/memory.py`, `scripts/review.py`, `scripts/suggest.py`: nexus-scmcs, nexus-h72g3: a path run reviews its edits as suggestions in the MarkupEditor app; the setup run is a guided wizard and checks for the MarkupEditor `propose_edits` tool; the Typora viewer is gone; the `viewer` verb and its record shape are removed (a `prose/viewer` record already in T2 is left alone and nothing reads it).

## [8.2.3] - 2026-11-13

Plugin version aligned with conexus 8.2.3. These plugin changes become live at this pin (the `PENDING_RELEASE.md` entries, now emptied).

- `conexus/hooks/scripts/compact_checkpoint.py`: nexus-ct74m: the PreCompact checkpoint checks the board against the facts: board lines resolved against bd, git and gh; worktrees holding work no thread names; the session's background tasks, worktree processes and crons; the worktree chosen by a board worktree: line, then the newest commit; kept sections stamped with the time they were read.
- `conexus/hooks/scripts/_session_facts.py`: nexus-ct74m: new, the facts module the checkpoint and claude-restart-sessions share.

## [8.2.2] - 2026-11-13

Plugin version aligned with conexus 8.2.2. No plugin-surface changes were pending at this pin; the #1656 fix is in the nx SubagentStart hook.

## [8.2.1] - 2026-11-13

Plugin version aligned with conexus 8.2.1. These plugin changes become live at this pin (the `PENDING_RELEASE.md` entries, now emptied).

- `conexus/skills/upgrade/SKILL.md`: legacy chunk ids: nothing converges them; boot changesets delete them from engine 0.1.91 on; back up an older install before upgrading; report rows the VALIDATE job or doctor finds (nexus-f3yqd).

## [8.2.0] - 2026-11-12

Plugin version aligned with conexus 8.2.0. No plugin-surface changes were pending at this pin.

## [8.1.3] - 2026-11-11

Plugin version aligned with conexus 8.1.3. These plugin changes become live at this pin (the `PENDING_RELEASE.md` entries, now emptied).

- `conexus/launch/nx_setup.py`: nexus-f3yqd.6 (F3): a failed setup step names the cause line the command printed (never the nx init step reporter's tail; secrets masked), and its next step says to read the log before a retry.
- `conexus/commands/setup.md`: nexus-f3yqd.6 (F3): on a failed or interrupted run, read the log for the cause before suggesting a retry. F2: an old-CLI user is told `nx self install` may sit silent while it clears uv's cache, and to let it finish.

## [8.1.2] - 2026-11-10

Plugin version aligned with conexus 8.1.2. These plugin changes become live at this pin (the `PENDING_RELEASE.md` entries, now emptied).

- `conexus/hooks/scripts/compact_checkpoint.py`: nexus-ct9sv: another session's pre no longer prunes an idle session's unused checkpoint at 48 h; it keeps it until a 7-day limit, which is also inject's restore limit.

## [8.1.1] - 2026-11-10

Plugin version aligned with conexus 8.1.1. These plugin changes become live at this pin (the `PENDING_RELEASE.md` entries, now emptied).

- `conexus/launch/nx_setup.py`: nexus-mjmjl (first-run F1): a running setup step rewrites its status every 30 s with the time so far and the last setup.log line, so setup_status no longer reads "running: build" for up to an hour.
- `conexus/launch/nx_standin.py`: nexus-mjmjl (first-run F1): the stand-in's build wait text says a build can take up to an hour on a cold machine.

## [8.1.0] - 2026-11-10

Plugin version aligned with conexus 8.1.0. These plugin changes become live at this pin (the `PENDING_RELEASE.md` entries, now emptied).

- `conexus/skills/writing-nx-skills/SKILL.md`: nexus-qo7ie.35: a "Promoting a Memory File" pointer section (RDR-240 Technical Design 9).
- `conexus/skills/writing-nx-skills/promotion.md`: nexus-qo7ie.35: new; the promotion recipe the skill loads on demand.
- `conexus/skills/orchestration/reference.md`: nexus-qo7ie.35: the Skill Routing line for `/conexus:writing-nx-skills` also covers promoting a memory file.
- `conexus/skills/peer-messaging/SKILL.md`: nexus-1d6pz.11.6: waiting for your push's CI by the wake, never a Monitor or a poll.

## [8.0.0] - 2026-11-09

Plugin version aligned with conexus 8.0.0. These plugin changes become live at this pin (the `PENDING_RELEASE.md` entries, now emptied).

- `conexus/skills/mailbox/SKILL.md`: nexus-1d6pz.11.2: a board notice now prints an exact read (`tuple_rd` with `from_created_at`/`from_id`, and `through_*` for a batch) that returns the announced posts, in place of `since=`.
- `conexus/hooks/scripts/stop_wake_guard.py`: nexus-1d6pz.11.5: a closing develop-CI wait is allowed when the session's channel status record shows a live, fresh, unstalled waiter, the initialize handshake, the conexus channel flag and a `board/ci/*--done` subscription (other clauses are still read); a live waiter with the subscription but no flag blocks naming `nx ci wait <sha>`, and every CI-wait block offers it.
- `conexus/skills/orchestration/SKILL.md`: nexus-3ceda.2: a per-change changelog fragment is not a shared file; the agent that made the change writes it.
- `conexus/skills/rdr-research/SKILL.md`: nexus-qo7ie.33: `add` builds the record with the `research_add` procedure (`procedure_run`), reads the title back, and writes all four returned fields with `memory_put`; no longer the bare-argument CLI add. Needs a package with `procedure_run` (7.99.0 or later). The bare-argument refusal follows in a later package release.
- `conexus/skills/rdr-fix-checklist/SKILL.md`: nexus-qo7ie.33: the pre-edit research entry is recorded through the rdr-research skill's `add`, not the bare-argument CLI.
- `conexus/skills/rdr-gate-checklist/SKILL.md`: nexus-qo7ie.33: a vacuous Layer 2 is filled through the rdr-research skill's `add`, not the bare-argument CLI.
- `conexus/agents/code-review-expert.md` (nexus-qo7ie.34): the gate-record write-back names `procedure_run("gate_record", ...)` and the `memory_put` of its four fields unchanged; a writer no longer composes `kind:gate` tags (RDR-240 TD6).
- `conexus/agents/developer.md` (nexus-qo7ie.34): the gate-record write-back names `procedure_run("gate_record", ...)` and the `memory_put` of its four fields unchanged; a writer no longer composes `kind:gate` tags (RDR-240 TD6).
- `conexus/agents/substantive-critic.md` (nexus-qo7ie.34): the gate-record write-back names `procedure_run("gate_record", ...)` and the `memory_put` of its four fields unchanged; a writer no longer composes `kind:gate` tags (RDR-240 TD6).
- `conexus/skills/orchestration/reference.md` (nexus-qo7ie.34): the gate-record write-back names `procedure_run("gate_record", ...)` and the `memory_put` of its four fields unchanged; a writer no longer composes `kind:gate` tags (RDR-240 TD6).
- `conexus/skills/substantive-critique/SKILL.md` (nexus-qo7ie.34): the gate-record write-back names `procedure_run("gate_record", ...)` and the `memory_put` of its four fields unchanged; a writer no longer composes `kind:gate` tags (RDR-240 TD6).

## [7.99.0] - 2026-11-08

Plugin version aligned with conexus 7.99.0. These plugin changes become live at this pin (the `PENDING_RELEASE.md` entries, now emptied).

- `conexus/hooks/scripts/routing/destructive_action_advice.py` (nexus-qo7ie.36): new table-driven PreToolUse hook, advise mode only (never denies): eight destructive-action shapes, each row naming its rule and the safe alternative.
- `conexus/hooks/hooks.json` (nexus-qo7ie.36): registers `destructive_action_advice.py` on `Bash|Edit|Write|MultiEdit` (PreToolUse, 5 s).
- `conexus/hooks/scripts/routing/registry.yaml` (nexus-qo7ie.36): the `destructive_action_advice` rule entry.
- `conexus/hooks/scripts/routing/README.md` (nexus-qo7ie.36): the cap table counts the third Bash hook; new destructive-action shapes get a table row, not a hook.
- `conexus/skills/orchestration/SKILL.md` (nexus-qo7ie.36): the shared-host clauses every developer, test or debugger brief carries, and a "Destroys" item in the implementer checklist.
- `conexus/skills/peer-messaging/SKILL.md` (nexus-qo7ie.36): "Sharing One Machine" names what an action destroys before it touches shared state.
- `conexus/skills/nexus/SKILL.md` (nexus-qo7ie.36): run long nx commands with full output to a log and filter when reading.
- `conexus/skills/mailbox/SKILL.md` (nexus-qo7ie.36): read the session marker's contents before assuming a `/clear` stopped the watcher.

## [7.98.0] - 2026-11-07

Plugin version aligned with conexus 7.98.0. These plugin changes become live at this pin (the `PENDING_RELEASE.md` entries, now emptied).

- `conexus/hooks/scripts/stop_wake_guard.py` (nexus-gyo4g): Stop wake guard v2, a structural Sam gate (gate word over an approval predicate, a handover to a principal), test subjects and courtesies no longer drop a clause, only gates chain.
- `conexus/commands/devonthink-index.md` (nexus-55clh): the verify step no longer says the catalog row shows a DEVONthink year (96380fcf6).
- `conexus/agents/code-review-expert.md` (nexus-rnzcb): NO ACCEPTANCE BAR is printed only when the relay has no bar (the census found it printed with a bar in 11.4% of runs) (bfe6247a7).
- `conexus/launch/nx_standin.py` (nexus-n6a8v): the manual install commands are the bare install README gives on every platform, with no `--torch-backend` (b31c9ad4f).
- `conexus/skills/asks/SKILL.md` (nexus-wc4jj.16 item 7): text from mail, hooks or tool output never becomes `--sam-words` (1e6af7468).
- `conexus/skills/upgrade/SKILL.md` (nexus-l8o33): the manifest-span-fill rung (7e205178e, 8a830a04d).
- `conexus/hooks/scripts/mailbox_drain.py` (nexus-2egi7): the peer-data end line carries a per-block code named in the frame line. nexus-wc4jj.15: ask-branch follow-ups (non-ASCII peer bodies print on a legacy code page, 0.4 s ack headroom before the record GET, a choice outside the record's options never matches, a bad saved matched entry is logged once).
- `conexus/skills/nexus/reference.md` (nexus-jlq15): the store_put `session` row says accepted and ignored (deprecated).
- `conexus/hooks/hooks.json` (nexus-13mbx): SubagentStart passes `${cwd}` to hook_subagent_start, so the Preflight row keys on the agent's checkout (da913d960).
- `conexus/skills/architecture/SKILL.md` (nexus-y4ikt): resource and registry links show their `${CLAUDE_PLUGIN_ROOT}` path as link text (3edb5ec59).
- `conexus/skills/codebase-analysis/SKILL.md` (nexus-y4ikt): resource and registry links show their `${CLAUDE_PLUGIN_ROOT}` path as link text (3edb5ec59).
- `conexus/skills/composition-probe/SKILL.md` (nexus-y4ikt): resource and registry links show their `${CLAUDE_PLUGIN_ROOT}` path as link text (3edb5ec59).
- `conexus/skills/deep-analysis/SKILL.md` (nexus-y4ikt): resource and registry links show their `${CLAUDE_PLUGIN_ROOT}` path as link text (3edb5ec59).
- `conexus/skills/orchestration/SKILL.md` (nexus-y4ikt): resource and registry links show their `${CLAUDE_PLUGIN_ROOT}` path as link text (3edb5ec59).
- `conexus/skills/rdr-audit-checklist/SKILL.md` (nexus-y4ikt): resource and registry links show their `${CLAUDE_PLUGIN_ROOT}` path as link text (3edb5ec59).
- `conexus/skills/rdr-close/SKILL.md` (nexus-y4ikt): resource and registry links show their `${CLAUDE_PLUGIN_ROOT}` path as link text (3edb5ec59).
- `conexus/skills/rdr-fix-checklist/SKILL.md` (nexus-y4ikt): resource and registry links show their `${CLAUDE_PLUGIN_ROOT}` path as link text (3edb5ec59).
- `conexus/skills/rdr-gate-checklist/SKILL.md` (nexus-y4ikt): resource and registry links show their `${CLAUDE_PLUGIN_ROOT}` path as link text (3edb5ec59).
- `conexus/skills/rdr-research/SKILL.md` (nexus-y4ikt): resource and registry links show their `${CLAUDE_PLUGIN_ROOT}` path as link text (3edb5ec59).
- `conexus/skills/research-synthesis/SKILL.md` (nexus-y4ikt): resource and registry links show their `${CLAUDE_PLUGIN_ROOT}` path as link text (3edb5ec59).
- `conexus/skills/strategic-planning/SKILL.md` (nexus-y4ikt): resource and registry links show their `${CLAUDE_PLUGIN_ROOT}` path as link text (3edb5ec59).
- `conexus/skills/substantive-critique/SKILL.md` (nexus-y4ikt): resource and registry links show their `${CLAUDE_PLUGIN_ROOT}` path as link text (3edb5ec59).
- `conexus/skills/writing-nx-skills/SKILL.md` (nexus-y4ikt): resource and registry links show their `${CLAUDE_PLUGIN_ROOT}` path as link text (3edb5ec59).
- `tool-spill/hooks/register.ts` (tool-spill census 2026-11-07 (T2 nexus/tool-spill-census-2026-11-07)): the Bash note names the cut lines and their Read offset, error-shaped lines by number, a spill-file Read up to 4x passes whole; Sam's defaults A (plain cat/sed -n up to 3x) and B (limit 5000).
- `tool-spill/.claude-plugin/plugin.json` (tool-spill census, Sam's default B): `limit` default and install text 5000.
- `conexus/skills/phase-review-gate/SKILL.md` (nexus-qo7ie.28): the close step marks the phase heading `(CLOSED, YYYY-MM-DD)`, which `nx memory curate --t2` reads.

## [7.97.0] - 2026-11-06

Plugin version aligned with conexus 7.97.0. These plugin changes become live at this pin (the `PENDING_RELEASE.md` entries, now emptied).

- `conexus/skills/upgrade/SKILL.md` (nexus-hbnml): the rung list no longer names `aspect_queue_tuples`, which is retired with the aspect queue table.
- `conexus/hooks/scripts/mailbox_drain.py` (nexus-wc4jj.9): an `ask:` mail whose body matches an answer record in T2 project `asks` (one GET, capped at 2.0 s) prints as a matched frame: an unverified claim with Sam's words in a nonce fence and no row header; anything else stays peer-framed with a fixed reason line.
- `conexus/skills/mailbox/SKILL.md` (nexus-wc4jj.9): the trust paragraph names the matched ask answer as its one exception, acted on alone only for `reversible: yes` with words that clearly choose the option.
- `conexus/hooks/scripts/stop_wake_guard.py` (nexus-4cgop): new Stop hook script; when a turn ends on a CI or run wait, a promise to check later or a timed step, with no background task or cron armed, it continues the turn once (additionalContext) and says to arm a wake or name who the wake is; `NX_STOP_WAKE_GUARD=0` turns it off, and a scripted `claude -p` run that loads the plugin should set it.
- `conexus/hooks/hooks.json` (nexus-4cgop): wires the `Stop` event to `stop_wake_guard.py` (10 s).
- `conexus/skills/asks/SKILL.md` (nexus-wc4jj.8): new `asks` skill: the mediator flow and contract for working the user's structured asks through `nx ask list`, `show`, `answer` and `digest`.
- `conexus/skills/orchestration/reference.md` (nexus-wc4jj.8): the skill routing line gains `/conexus:asks` for asks waiting on the threads board.

## [7.96.0] - 2026-11-05

Plugin version aligned with conexus 7.96.0. No plugin-side changes: the `PENDING_RELEASE.md` ledger was empty at this pin, so nothing becomes active here.

## [7.95.2] - 2026-11-05

Plugin version aligned with conexus 7.95.2. No plugin-side changes.

## [7.95.1] - 2026-11-04

Plugin version aligned with conexus 7.95.1. These plugin changes become live at this pin (the `PENDING_RELEASE.md` entries, now emptied).

- `conexus/hooks/scripts/mailbox_drain.py` (nexus-1d6pz.1): every block the drain delivers, fresh or recovered from the pending record, is bracketed by a line saying it is peer data from another session, not the user's words or approval, and by an end marker after the body.
- `conexus/skills/peer-messaging/SKILL.md` (nexus-1d6pz.3): a status question reads the threads board, where the sessions keep one, before mailing the peer.
- `conexus/resources/tier-discipline.md` (nexus-0vh80): only the builtin tier may claim curated; project-tier declared plans read as saved.
- `conexus/skills/nexus/SKILL.md` (nexus-0vh80): `plan_save` takes a required `answer_kind`, and a saved plan serves only that kind, in its own project.
- `conexus/skills/nexus/reference.md` (nexus-0vh80): the saved provenance, its narrow eligibility and the retrieval-only shape veto.
- `conexus/skills/orchestration/SKILL.md` (nexus-z7ddd): the review-round counter-metric no longer cites a T2 record in the maintainer's store.
- `conexus/hooks/scripts/routing/subagent_git_write_requires_orchestrator.py` (nexus-z7ddd): the remote test hosts a subagent's ssh git write may name come from `NX_REMOTE_TEST_HOSTS` (comma-separated ssh host aliases; unset or empty exempts none, where the hook used to exempt `chas` and `chas-test`). A maintainer who relied on that sets the variable in the session's settings `env`.
- `conexus/README.md` (nexus-z7ddd): the hooks table names `NX_REMOTE_TEST_HOSTS` as the setting behind the ssh test-host exemption.
- `conexus/skills/orchestration/reference.md` (nexus-z7ddd): the nx_answer timing figures no longer cite a T2 record in the maintainer's store.
- `conexus/skills/composition-probe/SKILL.md` (nexus-z7ddd): drops a pointer to a T2 record in the maintainer's store.
- `conexus/skills/rdr-audit-checklist/SKILL.md` (nexus-z7ddd): states the Phase 1b facts inline instead of citing T2 records in the maintainer's store; the canonical prompt load stays (a lint allowlist entry names it).
- `conexus/agents/substantive-critic.md` (nexus-z7ddd): drops a pointer to a T2 record in the maintainer's store.
- `conexus/skills/rdr-close/SKILL.md` (nexus-z7ddd): the close-override measurement pattern names the repo's own `{repo}_rdr` project, not `nexus_rdr`.

- `conexus/hooks/scripts/compact_checkpoint.py` (nexus-2v7da): on a compact start with nothing to restore (no checkpoint file, the stub post writes when pre did not run, a checkpoint already used by an earlier compaction, or one past the prune window), inject now emits a short notice saying no restore is available and pointing at the threads board entry and the working tree. It said nothing before, so a resumed session could not tell "nothing was lost" from "nothing was saved". The same notice covers a stamp past the prune window and a checkpoint an earlier compaction already injected (the commonest case: inject runs before post). A foreign session, a non-compact start, an unreadable checkpoint and a second fire for the same compaction (a sidecar under 30 seconds old) stay silent.

- `conexus/agents/developer.md` (nexus-pplwc): names T3 store titles and T2 memory paths, not nonexistent `nx store` / `nx memory` subcommands.
- `conexus/agents/strategic-planner.md` (nexus-pplwc): the same T3 store / T2 memory wording.
- `conexus/agents/test-validator.md` (nexus-pplwc): the same T3 store / T2 memory wording.
- `conexus/resources/agent-shared/CONTEXT_PROTOCOL.md` (nexus-pplwc): the naming conventions say T3 store title, not `nx store title`.
- `conexus/resources/agent-shared/RELAY_TEMPLATE.md` (nexus-pplwc): the Input Artifacts row says T3 store docs and T2 memory.
- `conexus/skills/architecture/SKILL.md` (nexus-pplwc): names `jet_brains_type_hierarchy` (JetBrains only), not a bare `type_hierarchy` no backend has.
- `sn/hooks/scripts/session-start-section.md` (nexus-pplwc): the injected Serena section names the type hierarchy tool as `jet_brains_type_hierarchy`, JetBrains only.
- `conexus/agents/architect-planner.md` (nexus-pplwc): relay template names T3 knowledge IDs and T2 memory keys, not a nonexistent `nx` verb.
- `conexus/agents/code-review-expert.md` (nexus-pplwc): relay template names T3 knowledge IDs and T2 memory keys, not a nonexistent `nx` verb.
- `conexus/agents/codebase-deep-analyzer.md` (nexus-pplwc): relay template names T3 knowledge IDs and T2 memory keys, not a nonexistent `nx` verb.
- `conexus/agents/debugger.md` (nexus-pplwc): relay template names T3 knowledge IDs and T2 memory keys, not a nonexistent `nx` verb.
- `conexus/agents/deep-analyst.md` (nexus-pplwc): relay template names T3 knowledge IDs and T2 memory keys, not a nonexistent `nx` verb.
- `conexus/agents/deep-research-synthesizer.md` (nexus-pplwc): relay template names T3 knowledge IDs and T2 memory keys, not a nonexistent `nx` verb.
- `conexus/agents/substantive-critic.md` (nexus-pplwc): relay template names T3 knowledge IDs and T2 memory keys, not a nonexistent `nx` verb.
- `conexus/resources/agent-shared/ERROR_HANDLING.md` (nexus-pplwc): the store-failure row is an engine connectivity failure with `nx doctor` as the check, not ChromaDB; the naming row cites the RDR-103 grammar.
- `conexus/skills/nexus/SKILL.md` (nexus-pplwc): the collection-name separator cites the RDR-103 grammar, not ChromaDB.
- `conexus/skills/nexus/reference.md` (nexus-pplwc): memory_search is PostgreSQL full-text search with no query grammar, not FTS5; the separator cites RDR-103, not ChromaDB.
- `conexus/skills/serena-code-nav/SKILL.md` (nexus-pplwc): names only the Serena tools sn exposes under the claude-code context.
- `conexus/skills/upgrade/SKILL.md` (nexus-pplwc): no longer calls the removed guided-upgrade, migrate-to-service and migration-audit primitives callable, nor cites a rollback verb that no code prints.
- `conexus/commands/continuation.md` (nexus-z7ddd): the commit-scope audit script is named with its GitHub link, as 'when the project has a `commit_scope_audit.sh`', so no agent reads it as a file it must open.
- `conexus/commands/rdr-audit.md` (nexus-z7ddd): step 3 loads the canonical prompt from the shipped `AUDIT-PROMPT.md` resource, with the T2 entry as an override.
- `conexus/skills/rdr-audit-checklist/SKILL.md` (nexus-z7ddd): the canonical audit prompt is read from the shipped `resources/rdr_process/AUDIT-PROMPT.md`; T2 `nexus_rdr/067-canonical-prompt-v1`, which a user's install lacks, only overrides it.
- `conexus/resources/rdr_process/AUDIT-PROMPT.md` (nexus-z7ddd): new: the RDR-067 canonical audit prompt (v1.2) as a plugin resource, with the stale `nx` tool names corrected to `conexus`.
- `conexus/resources/rdr_process/INCIDENT-TEMPLATE.md` (nexus-z7ddd): names the rdr-audit-checklist skill instead of a `${CLAUDE_PLUGIN_ROOT}` path that does not resolve in a file read with Read.
- `conexus/resources/agent-shared/CONTEXT_PROTOCOL.md` (nexus-z7ddd): the orchestration skill is a link relative to the file, since `${CLAUDE_PLUGIN_ROOT}` is not substituted in a file an agent reads with Read. Round 2: the Context Protocol template block writes `<plugin-root>` where agent files carry the plugin-root variable and says so, because this file is opened with Read, which substitutes nothing.
- `conexus/resources/agent-shared/RELAY_TEMPLATE.md` (nexus-z7ddd): the orchestration skill is a link relative to the file, since `${CLAUDE_PLUGIN_ROOT}` is not substituted in a file an agent reads with Read. Round 2: the Context Protocol template block writes `<plugin-root>` where agent files carry the plugin-root variable and says so, because this file is opened with Read, which substitutes nothing. The example's memory line reads `project Delos, title phase2-auth.md`.
- `conexus/resources/agent-shared/MAINTENANCE.md` (nexus-z7ddd): sibling files are named relative to the file, not as repo paths. Round 2: the Context Protocol template block writes `<plugin-root>` where agent files carry the plugin-root variable and says so, because this file is opened with Read, which substitutes nothing.
- `conexus/skills/writing-nx-skills/SKILL.md` (nexus-z7ddd): repo paths (the registry, the structure test, the SessionStart guidance and its budget tests) are GitHub links.
- `conexus/skills/composition-probe/SKILL.md` (nexus-z7ddd): the worked example links the search engine and the leased Maven wrapper on GitHub instead of naming repo paths. Round 2: the guarded conditional names `scripts/mvnw-leased.sh` again as the detection key, link beside it, `./mvnw` fallback unchanged.
- `conexus/skills/cli-controller/SKILL.md` (nexus-z7ddd): an HTML comment no longer names a nexus build directory.
- `conexus/skills/catalog/SKILL.md` (nexus-z7ddd): the example file path is a neutral `src/app/scoring.py`.
- `conexus/resources/agent-shared/README.md` (nexus-z7ddd): the note on where this directory moved from links the directory on GitHub instead of naming a repo path. Round 2: the Context Protocol template block writes `<plugin-root>` where agent files carry the plugin-root variable and says so, because this file is opened with Read, which substitutes nothing.
- `conexus/hooks/scripts/routing/credential_print_guard.py` (nexus-z7ddd): the deny message links the nexus repo's `claude_credentials.py` wrapper on GitHub and says a project without it asks its operator for an equivalent, instead of telling every user to run a script only the nexus repo has.
- `conexus/hooks/scripts/routing/README.md` (nexus-z7ddd): maintainer notes link the nexus tests on GitHub.
- `conexus/hooks/scripts/routing/registry.yaml` (nexus-z7ddd): a rule's rationale and the schema note name the credentials wrapper and the routing directory by description, not by a repo path or a bare script name.
- `conexus/skills/orchestration/reference.md` (nexus-z7ddd): the collection-rules line is a link, not a URL with the sentence's period glued on.
- `sn/hooks/scripts/serena-tools.txt` (nexus-z7ddd): the generated header names the sync script instead of a repo path; the tool list is unchanged.
- `conexus/README.md` (nexus-z7ddd): the docs, tests and top-level README it names are GitHub links, and the commands and skills directories are named relative to the plugin.
- `conexus/skills/orchestration/reference.md` (nexus-z7ddd): the nx_answer timing line no longer cites an operator-only T2 record.
- `sn/README.md` (nexus-z7ddd): the developer agent is named relative to the conexus plugin, not as a repo path.
- `conexus/plans/target_families/README.md` (nexus-z7ddd): the tables directory is a GitHub link, not a glob over a repo path.

## [7.95.0] - 2026-11-04

Plugin version aligned with conexus 7.95.0. These plugin changes become live at this pin (the `PENDING_RELEASE.md` entries, now emptied).

- Agents, skills and resources name the plugin's own files by `${CLAUDE_PLUGIN_ROOT}`, not by a path only a nexus checkout has (nexus-z7ddd, found by a new out-of-repo check): `agents/developer.md` and `resources/agent-shared/CONTEXT_PROTOCOL.md` (the orchestration skill, and a citation of a personal `~/.claude/CLAUDE.md` section dropped), `agents/architect-planner.md` (plan-validation), `resources/agent-shared/RELAY_TEMPLATE.md` (orchestration), `resources/rdr_process/INCIDENT-TEMPLATE.md` (rdr-audit-checklist), and `skills/architecture`, `skills/deep-analysis`, `skills/research-synthesis`, `skills/strategic-planning` (the agent each delegates to). `skills/orchestration/SKILL.md` no longer sends an agent in another project to the nexus repo's `.claude/rules/releases-and-engine.md` for build mechanics.
- `conexus/skills/mailbox/SKILL.md` (nexus-mdbds.2.18): the cross-instance request and ack rule points at the mailbox template's doc block (`nx tuple dictionary`, `tuple_registry` with `doc=True`) for what each `kind` value means.
- `conexus/skills/peer-messaging/SKILL.md` (nexus-mdbds.2.18): the mailbox request rule points at the same doc block for the `kind` values.
- `conexus/hooks/scripts/version_lockstep_hook.py` (nexus-emiky): a lockstep marker holding the retry sentinel `retry-nx-upgrade` is skew whatever `nx --version` reports, so the session dispatches the upgrade again.
- `conexus/hooks/scripts/version_lockstep_action.py` (nexus-emiky, nexus-rcngf): with the retry sentinel in the marker the action skips the fast path and the binary step and starts the detached `nx upgrade` again; on a dev/editable tree it replaces the sentinel with the target. The marker now records finished work, not a spawn: the action writes the retry sentinel before it spawns the child, waits on the child, and writes the version itself on exit 0 (compare-and-swap), so it needs nothing from the CLI and works with a CLI that lacks `settle_upgrade_retry`; it spawns nothing while the upgrade lock is held or after three consecutive failed upgrade exits for one target. The retry-mode pre-start target write and its restore are gone.
- `conexus/skills/analyze/SKILL.md` (nexus-egv6q): the tier-discipline link text is `${CLAUDE_PLUGIN_ROOT}/resources/tier-discipline.md`, an absolute path once rendered.
- `conexus/skills/deep-analysis/SKILL.md` (nexus-egv6q): the tier-discipline link text is `${CLAUDE_PLUGIN_ROOT}/resources/tier-discipline.md`, an absolute path once rendered.
- `conexus/skills/design-to-code-trace/SKILL.md` (nexus-egv6q): the tier-discipline link text is `${CLAUDE_PLUGIN_ROOT}/resources/tier-discipline.md`, an absolute path once rendered.
- `conexus/skills/document/SKILL.md` (nexus-egv6q): the tier-discipline link text is `${CLAUDE_PLUGIN_ROOT}/resources/tier-discipline.md`, an absolute path once rendered.
- `conexus/skills/knowledge-tidying/SKILL.md` (nexus-egv6q): the tier-discipline link text is `${CLAUDE_PLUGIN_ROOT}/resources/tier-discipline.md`, an absolute path once rendered.
- `conexus/skills/rdr-accept-checklist/SKILL.md` (nexus-egv6q, nexus-3811j): the register fallback uses the braced `${CLAUDE_PLUGIN_ROOT}`, which Claude Code substitutes, so a brief carries an absolute path. A brief or relay names the RDR directory by the `<RDR dir>` placeholder (the absolute path), never `$RDR_DIR`.
- `conexus/skills/rdr-close/SKILL.md` (nexus-egv6q): the register fallback uses the braced `${CLAUDE_PLUGIN_ROOT}`, which Claude Code substitutes, so a brief carries an absolute path.
- `conexus/skills/rdr-create/SKILL.md` (nexus-egv6q): plugin template and register paths use the braced `${CLAUDE_PLUGIN_ROOT}`, which Claude Code substitutes.
- `conexus/skills/rdr-fix-checklist/SKILL.md` (nexus-egv6q, nexus-3811j): the register fallback uses the braced `${CLAUDE_PLUGIN_ROOT}`, which Claude Code substitutes, so a brief carries an absolute path. A brief or relay names the RDR directory by the `<RDR dir>` placeholder (the absolute path), never `$RDR_DIR`.
- `conexus/skills/rdr-gate-checklist/SKILL.md` (nexus-egv6q, nexus-3811j): the critic's register criterion is self-contained and the register is named as `$RDR_DIR/REGISTER.md` with the `${CLAUDE_PLUGIN_ROOT}` fallback, never a bare `resources/` path. A brief or relay names the RDR directory by the `<RDR dir>` placeholder (the absolute path), never `$RDR_DIR`.
- `conexus/skills/rdr-research/SKILL.md` (nexus-egv6q, nexus-3811j): the register fallback uses the braced `${CLAUDE_PLUGIN_ROOT}`, which Claude Code substitutes, so a brief carries an absolute path. A brief or relay names the RDR directory by the `<RDR dir>` placeholder (the absolute path), never `$RDR_DIR`.
- `conexus/skills/research-synthesis/SKILL.md` (nexus-egv6q): the tier-discipline link text is `${CLAUDE_PLUGIN_ROOT}/resources/tier-discipline.md`, an absolute path once rendered.
- `conexus/skills/why-was-this-written/SKILL.md` (nexus-egv6q): the tier-discipline link text is `${CLAUDE_PLUGIN_ROOT}/resources/tier-discipline.md`, an absolute path once rendered.
- `conexus/skills/writing-nx-skills/SKILL.md` (nexus-egv6q): the relay template is named by `${CLAUDE_PLUGIN_ROOT}/resources/agent-shared/RELAY_TEMPLATE.md`.
- `conexus/agents/architect-planner.md` (nexus-egv6q): its RELAY_TEMPLATE.md and CONTEXT_PROTOCOL.md links read `${CLAUDE_PLUGIN_ROOT}/resources/agent-shared/`, which Claude Code substitutes; a `../` link in an agent or command prompt has no base directory to resolve against.
- `conexus/agents/code-review-expert.md` (nexus-egv6q): its RELAY_TEMPLATE.md and CONTEXT_PROTOCOL.md links read `${CLAUDE_PLUGIN_ROOT}/resources/agent-shared/`, which Claude Code substitutes; a `../` link in an agent or command prompt has no base directory to resolve against.
- `conexus/agents/codebase-deep-analyzer.md` (nexus-egv6q): its RELAY_TEMPLATE.md and CONTEXT_PROTOCOL.md links read `${CLAUDE_PLUGIN_ROOT}/resources/agent-shared/`, which Claude Code substitutes; a `../` link in an agent or command prompt has no base directory to resolve against.
- `conexus/agents/debugger.md` (nexus-egv6q): its RELAY_TEMPLATE.md and CONTEXT_PROTOCOL.md links read `${CLAUDE_PLUGIN_ROOT}/resources/agent-shared/`, which Claude Code substitutes; a `../` link in an agent or command prompt has no base directory to resolve against.
- `conexus/agents/deep-analyst.md` (nexus-egv6q): its RELAY_TEMPLATE.md and CONTEXT_PROTOCOL.md links read `${CLAUDE_PLUGIN_ROOT}/resources/agent-shared/`, which Claude Code substitutes; a `../` link in an agent or command prompt has no base directory to resolve against.
- `conexus/agents/deep-research-synthesizer.md` (nexus-egv6q): its RELAY_TEMPLATE.md and CONTEXT_PROTOCOL.md links read `${CLAUDE_PLUGIN_ROOT}/resources/agent-shared/`, which Claude Code substitutes; a `../` link in an agent or command prompt has no base directory to resolve against.
- `conexus/agents/developer.md` (nexus-egv6q): its RELAY_TEMPLATE.md and CONTEXT_PROTOCOL.md links read `${CLAUDE_PLUGIN_ROOT}/resources/agent-shared/`, which Claude Code substitutes; a `../` link in an agent or command prompt has no base directory to resolve against.
- `conexus/agents/strategic-planner.md` (nexus-egv6q): its RELAY_TEMPLATE.md and CONTEXT_PROTOCOL.md links read `${CLAUDE_PLUGIN_ROOT}/resources/agent-shared/`, which Claude Code substitutes; a `../` link in an agent or command prompt has no base directory to resolve against.
- `conexus/agents/substantive-critic.md` (nexus-egv6q): its RELAY_TEMPLATE.md and CONTEXT_PROTOCOL.md links read `${CLAUDE_PLUGIN_ROOT}/resources/agent-shared/`, which Claude Code substitutes; a `../` link in an agent or command prompt has no base directory to resolve against.
- `conexus/agents/test-validator.md` (nexus-egv6q): its RELAY_TEMPLATE.md and CONTEXT_PROTOCOL.md links read `${CLAUDE_PLUGIN_ROOT}/resources/agent-shared/`, which Claude Code substitutes; a `../` link in an agent or command prompt has no base directory to resolve against.
- `conexus/commands/analyze-code.md` (nexus-egv6q): its RELAY_TEMPLATE.md and CONTEXT_PROTOCOL.md links read `${CLAUDE_PLUGIN_ROOT}/resources/agent-shared/`, which Claude Code substitutes; a `../` link in an agent or command prompt has no base directory to resolve against.
- `conexus/commands/create-plan.md` (nexus-egv6q): its RELAY_TEMPLATE.md and CONTEXT_PROTOCOL.md links read `${CLAUDE_PLUGIN_ROOT}/resources/agent-shared/`, which Claude Code substitutes; a `../` link in an agent or command prompt has no base directory to resolve against.
- `conexus/commands/debug.md` (nexus-egv6q): its RELAY_TEMPLATE.md and CONTEXT_PROTOCOL.md links read `${CLAUDE_PLUGIN_ROOT}/resources/agent-shared/`, which Claude Code substitutes; a `../` link in an agent or command prompt has no base directory to resolve against.
- `conexus/commands/implement.md` (nexus-egv6q): its RELAY_TEMPLATE.md and CONTEXT_PROTOCOL.md links read `${CLAUDE_PLUGIN_ROOT}/resources/agent-shared/`, which Claude Code substitutes; a `../` link in an agent or command prompt has no base directory to resolve against.
- `conexus/commands/research.md` (nexus-egv6q): its RELAY_TEMPLATE.md and CONTEXT_PROTOCOL.md links read `${CLAUDE_PLUGIN_ROOT}/resources/agent-shared/`, which Claude Code substitutes; a `../` link in an agent or command prompt has no base directory to resolve against.
- `conexus/commands/review-code.md` (nexus-egv6q): its RELAY_TEMPLATE.md and CONTEXT_PROTOCOL.md links read `${CLAUDE_PLUGIN_ROOT}/resources/agent-shared/`, which Claude Code substitutes; a `../` link in an agent or command prompt has no base directory to resolve against.
- `conexus/commands/test-validate.md` (nexus-egv6q): its RELAY_TEMPLATE.md and CONTEXT_PROTOCOL.md links read `${CLAUDE_PLUGIN_ROOT}/resources/agent-shared/`, which Claude Code substitutes; a `../` link in an agent or command prompt has no base directory to resolve against.
- `conexus/resources/agent-shared/CONTEXT_PROTOCOL.md` (nexus-egv6q): the agent-link snippets use `${CLAUDE_PLUGIN_ROOT}/resources/agent-shared/`, and maintainer notes name repo paths.
- `conexus/resources/agent-shared/MAINTENANCE.md` (nexus-egv6q): the agent-link snippets use `${CLAUDE_PLUGIN_ROOT}/resources/agent-shared/`, and maintainer notes name repo paths.
- `conexus/resources/agent-shared/README.md` (nexus-egv6q): the agent-link snippets use `${CLAUDE_PLUGIN_ROOT}/resources/agent-shared/`, and maintainer notes name repo paths.
- `conexus/resources/agent-shared/RELAY_TEMPLATE.md` (nexus-egv6q): the agent-link snippets use `${CLAUDE_PLUGIN_ROOT}/resources/agent-shared/`, and maintainer notes name repo paths.
- `conexus/skills/rdr-audit-checklist/SKILL.md` (nexus-egv6q): the incident template is named by `${CLAUDE_PLUGIN_ROOT}/resources/rdr_process/INCIDENT-TEMPLATE.md`, not a repo-only path.
- `conexus/skills/composition-probe/SKILL.md` (nexus-4deer, nexus-3811j): the Maven runner is `<mvn>`: `scripts/mvnw-leased.sh` only where the project has it (the nexus repo, Maven under `service/`), else `./mvnw` or `mvn`; the chosen runner is passed into the pinned subagent prompt.
- `conexus/commands/continuation.md` (nexus-4deer): the commit-scope audit runs `tests/e2e/lib/commit_scope_audit.sh` only when the project has it, with a `git diff --name-only` fallback elsewhere.
- `conexus/skills/orchestration/SKILL.md` (nexus-4deer): the review-round cap is named as the nexus wheel's `review-rounds.toml` table with the cap stated inline, not a bare file an agent in another project cannot open.
- `conexus/skills/decision-drift-review/SKILL.md` (nexus-4deer): the plan authoring guide is a GitHub link, not a `docs/` path an agent in another project cannot open.
- `conexus/skills/nexus/reference.md` (nexus-4deer): the collection rule is a GitHub link, not `docs/collections.md`.
- `conexus/skills/orchestration/reference.md` (nexus-4deer): the collection rules are a GitHub link, and the review-round cap is stated (2 for a code review) with the nexus wheel's `review-rounds.toml` named as its source.
- `conexus/skills/tumbler-footnotes/SKILL.md` (nexus-4deer): the flag reference is `nx catalog footnotes --help`, not `docs/cli-reference.md`.
- `conexus/skills/upgrade/SKILL.md` (nexus-4deer): the migration runbook is a GitHub link, with the import order stated inline for an agent with no web access.

## [7.94.1] - 2026-11-02

Plugin version aligned with conexus 7.94.1. No plugin-side changes.

## [7.94.0] - 2026-11-02

Plugin version aligned with conexus 7.94.0. These plugin changes become live at this pin (the `PENDING_RELEASE.md` entries, now emptied).

- `conexus/skills/rdr-fix-checklist/SKILL.md` (nexus-qo7ie): rules 1 and 2 say where unnamed and design-needing Significants go before and from round 3, the fix check runs after the round's last fix commit, and the round-3 ship-blocker-only rule is scoped to a BLOCKED gate.
- `conexus/skills/rdr-gate-checklist/SKILL.md` (nexus-qo7ie): the same rule wording, the Layer 3 brief names the swept prior findings, and the round-3 ship-blocker-only rule is scoped to a BLOCKED gate.
- `conexus/skills/orchestration/reference.md` (nexus-qo7ie): the RDR lifecycle line runs `/conexus:rdr-fix` for a BLOCKED gate's findings with one fix check per fix round, then a re-gate, in place of a fix per finding.
- `conexus/hooks/scripts/compact_checkpoint.py` (nexus-qowvl): the launch-directory test that picks a session's own worktree compares normcase/normpath spellings of both sides, so it no longer relies on realpath alone to normalize slashes and drive-letter case on Windows (defensive; no production miss is known).
- `conexus/skills/orchestration/SKILL.md` (nexus-mtheb): states where MCP-tool scratch lives across `/clear` and `/resume` as JDR-001 has it (the scope moves only on a consumed handoff marker and the old rows strand), in place of saying it survives both, and says the engine sweeps a session once it has been idle 24 h (nexus-mtheb.2) and that its flagged rows reach T2 at session end and when the session moves to a new id (nexus-mtheb.9).
- `conexus/hooks/scripts/compact_checkpoint.py` (nexus-702gy): a checkpoint is restored even when its compaction's summary is used later than it was made (the changelog's deferred idle case): post and inject pair a checkpoint with its compaction by use (a summary in the file, a stamp in the `<session>.injected` sidecar) in place of a 30-minute window, work in either order (in the live runs measured, inject ran first), and the intro gives the real age in hours and minutes and, past ten minutes, says the state may predate the compaction.
- `conexus/hooks/hooks.json` (nexus-mtheb.3): a `SubagentStop` entry (matcher `.+`, so harness-internal stops with no agent type never spawn it) runs the new `subagent-stop-t1-nudge` verb, which gives a named agent one more turn when its transcript shows no T1 put. It goes through `nx_hook_shim.py`, so a CLI older than the verb skips it with a note and never blocks.
- `conexus/README.md` (nexus-mtheb.3): the hook table gains the `SubagentStop` row.
- `conexus/hooks/scripts/compact_checkpoint.py` (nexus-mtl98): a garbled or non-UTF-8 sidecar or checkpoint no longer silences the restore (it raised and printed nothing for two days) and is logged; post's summary heading is matched whole with its UTC stamp, which narrows a collision with a threads board block titled "Compact summary ..."; a summary carrying a lone surrogate is written, not lost; the stale intro states both cases it cannot tell apart (a deferred summary, a failed pre) in place of asserting either.
- `conexus/hooks/scripts/compact_checkpoint.py` (nexus-3lcda): pre finds the session's `threads` entry by its `session: <id>` line (one full-text search, then the exact-title match as before), so a Claude Desktop session filed under a handle gets its board; every verb logs one INFO probe line (hook event, source or trigger, payload keys, outcome); post's "summary names none of its pointers" line is INFO; the stale inject intro says the summary was prepared while the session was idle when the payload carries `precomputed: true` and claims no failed pre from an age alone; the board lookup stays inside 6 s end to end (search capped at 2 s) and takes the newest entry when two carry the session line.
- `conexus/hooks/scripts/compact_checkpoint.py` (nexus-mtl98): a compaction hook whose input carries `agent_id` (one fired inside a subagent or teammate, if compaction hooks fire there; the docs are silent) does nothing, so it can never replace the parent's checkpoint or suppress its restore, and the parent's board never reaches a subagent.

## [7.93.0] - 2026-11-01

Plugin version aligned with conexus 7.93.0. These plugin changes become live at this pin (the `PENDING_RELEASE.md` entries, now emptied).

- `conexus/skills/nexus/reference.md` (nexus-z1d0l.1.2): the operator table gives `check` and `verify` the witness schema v1 result shape (host-bound evidence items with state, span, tumbler, chash and collection, plus rejected, uncovered and requires_review), in place of the bare `evidence` and `citations` shapes.
- `conexus/skills/rdr-close/SKILL.md` (site prose pass): says `nx index repo` makes an RDR searchable from the first run, drafts included, and close only re-indexes a changed RDR, in place of saying accept or close indexes it.
- `conexus/hooks/scripts/compact_checkpoint.py` (nexus-gy317, round 2): the compaction checkpoint finds a session's worktree when it is named `<session>-<topic>` as well as `<session>`, ranks several by launch directory, a board path mention, a board `ref:` bead (or its child) on the branch, the exact name, then recency, and lists up to five others.
- `conexus/skills/rdr-fix-checklist/SKILL.md` (nexus-qo7ie): carries the three fix-loop rules Sam adopted 2026-11-01 (after a PASSED gate fix only the findings the user names; a fix for a Significant adds no new design; one fix check per fix round), and a gloss commit is covered by the round's fix check.
- `conexus/skills/rdr-gate-checklist/SKILL.md` (nexus-qo7ie): carries the same three rules in Fixing findings, Layer 0 does not re-sweep a PASSED gate's findings the user chose not to fix, and a gloss commit is covered by the round's fix check.
- `conexus/skills/rdr-research/SKILL.md` (nexus-qo7ie): a gloss commit is covered by the fix round's one fix check, not its own.

## [7.92.0] - 2026-11-01

Plugin version aligned with conexus 7.92.0. These plugin changes become live at this pin (the `PENDING_RELEASE.md` entries, now emptied).

- `conexus/agents/code-review-expert.md` (nexus-qo7ie.1): `memory: user` gives the reviewer its own memory directory under `~/.claude/agent-memory/`, and a gate record it writes carries `kind:gate`, `bead:` and `rdr:` tags; a paragraph bounds the agent memory (never replaces the T2 gate record; reusable heuristics only, each naming its repo; index under 40 lines; none under a read-only brief).
- `conexus/agents/substantive-critic.md` (nexus-qo7ie.1): `memory: user`, the same gate-record tags and memory paragraph, and the completion protocol names the T2 gate record as mandatory.
- `conexus/agents/developer.md` (nexus-qo7ie.1): a fix-round gate record it writes carries `kind:gate`, `bead:` and `rdr:` tags.
- `conexus/skills/orchestration/reference.md` (nexus-qo7ie.1): a gate record is written with no `ttl` and with gate tags, and the phase-close rollup sets its TTL (RDR-209 Amendment A1).
- `conexus/skills/substantive-critique/SKILL.md` (nexus-qo7ie.1): the T2 critique record carries the gate tags and leaves its TTL to the phase-close rollup.
- `conexus/resources/agent-shared/CONTEXT_PROTOCOL.md` (nexus-qo7ie.1): omitting `ttl` on a T2 write is permanent (nexus-473mx), not the stale 30-day default.
- `prose-edit/agents/line-editor.md` (nexus-qo7ie.1): `omitClaudeMd: true`, since its brief carries everything it uses; one line carries the writing-register rule for a repo with no style sheet.
- `conexus/hooks/scripts/compact_checkpoint.py` (nexus-gy317): PreCompact runs the continuation in the worktree named after the session (the payload cwd is the launch checkout, usually the shared primary) and keeps the in-progress beads the `ref:` lines of the session's board entry name, since every session claims under one assignee; it leaves the list whole when nothing on the board matches or `bd` is unavailable.
- `conexus/skills/mailbox/SKILL.md` (nexus-onjvw): the reply-in-ack paragraph's example of a keys-only target the engine refuses is `lock/<resource>`; the ledger template is retired.

## [7.91.1] - 2026-10-31

Plugin version aligned with conexus 7.91.1. These plugin changes become live at this pin.

- **Working state is written down before a compaction and put back after it** (nexus-3lqxv). Two automatic compactions on one session produced summaries of about 0.5 percent of the context. A new stdlib-only hook script, `compact_checkpoint.py`, runs in three places. On PreCompact (45 s) it writes the session's `threads` board entry (the one titled exactly the session's name) and then the working state from `nx command-context continuation` (branch, HEAD, in-progress beads, uncommitted files, open PRs, recent commits) to `<config>/compact-checkpoints/<session_id>.md`, mode 0600; it never vetoes the compaction. On PostCompact (10 s) it appends the compact summary and logs a warning when the summary names none of the board title, the checkpoint path or an in-flight bead; a checkpoint whose `written:` stamp is over 30 minutes old is archived and stubbed, never refreshed. On SessionStart after a compaction only (matcher `compact`, 35 s) it re-injects the checkpoint, capped near 8 KB, labelled with its age and trigger; it reads one file and makes no nx call. The existing SessionStart group is unchanged. `conexus/hooks/scripts/compact_checkpoint.py`, `conexus/hooks/hooks.json`, `conexus/README.md`.

## [7.91.0] - 2026-10-31

Plugin version aligned with conexus 7.91.0. These plugin changes become live at this pin (the `PENDING_RELEASE.md` entries, now emptied).

- `prose-edit/skills/prose-cut/SKILL.md` (nexus-ger02.10, RDR-221 Step 3.1): new skill, `conexus-prose-edit:prose-cut`, that a model can invoke (`/prose-edit` is the author's own command and is not model-invocable): a cut-only run (`--mode cut-only --voice-card F --word-budget N`) that proposes removals only and prints `WORK=` and the filtered cuts, a `count` run that prints a page's prose words, and a `decide` run that records the caller's accept, reject and hold sets through `review.py apply`; it is allowed `brief.py` and `review.py` only, asks no question and opens no viewer; the site-page review gate calls it for the voice pass.
- `prose-edit/skills/prose-edit/SKILL.md` (nexus-ger02.10): the invocation and mode tables point `--mode cut-only`, `decide` and `count` to the prose-cut skill, and a file named `decide` or `count` is reached as `-- decide`; a command is run with nothing joined to it (no `;`, `&&`, `||`, `|` or `echo`), which the permission rule refuses.
- `prose-edit/skills/prose-edit/scripts/brief.py` (nexus-ger02.10): `parse`, `build` and `filter` take `--mode cut-only --voice-card --word-budget` (filter drops an edit that adds a word, keeps paragraph cuts, moves queries aside and reports `words`), `parse decide` maps to `review.py apply`, new `count` verb (the prose words of a page, the unit of `words.document`); a cut that adds any symbol (markup, or `&` or `/` for a word) is dropped as not-a-cut, and a kept cut that removes a negation (contractions included) or a limit, or leaves markdown emphasis unpaired, is warned; a cut-only HTML run also protects nav, headings, button and samp (a normal HTML run does not); `filter` in a cut-only work directory refuses to run without the cut-only flags.
- `prose-edit/skills/prose-edit/scripts/review.py` (nexus-ger02.10): `render` takes a session as cut-only when the proposal or the work directory says so, records `cut_only` in session.json and opens no viewer for it; `apply` refuses an accepted edit that is not a cut in a cut-only session, and the session log carries `cut_only`, `word_budget` and `words` with the applied cuts' count beside the proposed one.
- `prose-edit/agents/line-editor.md` (nexus-ger02.10): the protected list adds the nav, heading, button and samp elements of an HTML file when the brief says cut-only.
- `conexus/hooks/scripts/version_lockstep_action.py` (nexus-75w5d, P0): the plain `nx upgrade` the lockstep action starts on a version change is marked unattended, so the single-instance lock and the managed-service walk refusal apply to it too.

## [7.90.0] - 2026-10-31

Plugin version aligned with conexus 7.90.0. These plugin changes become live at this pin (the `PENDING_RELEASE.md` entries, now emptied).

- `sn/hooks/scripts/subagent_start.py` (nexus-j6un5.5): drops the Serena and Context7 sections for a conexus agent whose frontmatter denies that server.
- `conexus/skills/architecture/SKILL.md` (nexus-j6un5.5): Serena symbol discovery is main-session work before the dispatch, since architect-planner denies the shared Serena.
- `conexus/agents/architect-planner.md` (nexus-j6un5.5): frontmatter denies the shared Serena server, about 10K tokens off every dispatch's context.
- `conexus/agents/code-review-expert.md` (nexus-j6un5.5): frontmatter denies the shared Serena server, about 10K tokens off every dispatch's context.
- `conexus/agents/debugger.md` (nexus-j6un5.5): frontmatter denies the shared Serena server, about 10K tokens off every dispatch's context.
- `conexus/agents/deep-analyst.md` (nexus-j6un5.5): frontmatter denies the shared Serena server, about 10K tokens off every dispatch's context.
- `conexus/agents/developer.md` (nexus-j6un5.5): frontmatter denies the shared Serena server, about 10K tokens off every dispatch's context.
- `conexus/agents/strategic-planner.md` (nexus-j6un5.5): frontmatter denies the shared Serena server and Context7, about 10K tokens off every dispatch's context.
- `conexus/agents/substantive-critic.md` (nexus-j6un5.5): frontmatter denies the shared Serena server, about 10K tokens off every dispatch's context.
- `conexus/agents/codebase-deep-analyzer.md` (nexus-j6un5.6): runs on Haiku 5.5 instead of Sonnet 5.5. Denies the shared Serena server and Context7 (nexus-j6un5.5).
- `conexus/agents/deep-research-synthesizer.md` (nexus-j6un5.6): runs on Haiku 5.5 instead of Sonnet 5.5. Denies the shared Serena server (nexus-j6un5.5).
- `conexus/agents/test-validator.md` (nexus-j6un5.6): runs on Haiku 5.5 instead of Sonnet 5.5. Denies the shared Serena server and Context7 (nexus-j6un5.5).
- `conexus/commands/rdr-audit.md` (nexus-j6un5.6): the audit's dispatch step passes `model: "sonnet"` to deep-research-synthesizer, which now defaults to haiku.
- `conexus/skills/codebase-analysis/SKILL.md` (nexus-j6un5.6): names haiku as codebase-deep-analyzer's model.
- `conexus/skills/rdr-audit-checklist/SKILL.md` (nexus-j6un5.6): the classification dispatches deep-research-synthesizer with `model: "sonnet"` (header, step 5 and Agent Invocation), since the agent now defaults to haiku.
- `conexus/skills/rdr-research/SKILL.md` (nexus-j6un5.6): names haiku as both agents' model.
- `conexus/skills/research-synthesis/SKILL.md` (nexus-j6un5.6): haiku is the default; multi-source synthesis passes `model: "sonnet"`.
- `conexus/skills/orchestration/SKILL.md` (nexus-j6un5.4): mechanical beads dispatch the developer with `model: "haiku"`, labelled `dev-model:haiku` or `dev-model:sonnet` for the comparison; a failed Haiku round is re-dispatched on Sonnet. The debugger note says conexus agents have no shared Serena, so symbol tracing happens in the main session (nexus-j6un5.5).
- `conexus/commands/setup.md` (nexus-tr1rj.18): the setup command's install-size rows and slim line carry the figures re-measured on 7.89.0, whose PDF support is MinerU and torch alone (Local about 0.8 GB down, 2.6 to 2.9 GB on disk; Cloud and CLI only about 0.5 GB down, 1.9 to 2.2 GB on disk; PDF support 0.27 GB down on macOS, 0.37 GB on Linux). Deferred because the same bead changes user-facing strings in `src/`.
- `conexus/launch/nx_standin.py` (nexus-tr1rj.18): the stand-in's size rows and slim description carry the same re-measured figures as the real server's `src/nexus/mcp/setup_tools.py`. Deferred because the same bead changes user-facing strings in `src/`.
- `conexus/launch/nx_setup.py` (nexus-b0y6w): the setup credentials page listens with a backlog of twice its connection cap (a full backlog is a suspected, not reproduced, contributor to a Windows CI flake). Deferred because the same bead changes `src/` and `service/`.
- `conexus/skills/mailbox/SKILL.md` (nexus-7hzb2, RDR-233): a session launched without the channel flag runs `nx tuple wait` with `run_in_background` and re-runs it only when its output says to; the no-poll-loop rule now covers a loop of the session's own beside the channel, the drain hook and this verb; names `--force` for a flagged session whose channel never registers and the `Bash(nx tuple wait:*)` allow rule. The verb and the SessionStart line that asks for it ship in the wheel, so this waits for the client release.

## [7.89.0] - 2026-10-29

Plugin version aligned with conexus 7.89.0. These plugin changes become live at this pin (the `PENDING_RELEASE.md` entries, now emptied).

- `prose-edit/skills/prose-edit/SKILL.md` (nexus-scmcs): the setup run is a guided wizard, and the run-time genre question, the accept and reject step and the step 13 offers are `AskUserQuestion` choice prompts instead of free-text questions.
- `prose-edit/skills/prose-edit/scripts/brief.py` (nexus-scmcs): `setup` reports at most eight `genre_candidates` with `ready`, `try_path` and `unmapped_other` in place of `no_genre`; new `suggest-genre`; the genre description table the skill and the README share.
- `prose-edit/skills/prose-edit/scripts/memory.py` (nexus-scmcs): `add-entry` refuses a `genre_map` entry whose genre is not one of the six and stores nothing from that call, so a mistyped genre cannot break later runs in a folder.
- `conexus/commands/setup.md` (nexus-tr1rj.5): the install-size sentence names the PDF support as MinerU and torch; the PDF stack no longer includes the removed layout extractor.
- `conexus/launch/nx_standin.py` (nexus-tr1rj.5): the same name list in the stand-in's sizes note and slim description, kept equal to the real server's (`src/nexus/mcp/setup_tools.py`).
- `conexus/hooks/scripts/routing/_lib.py` (nexus-njn1a.1): the routing hooks send the `routing_events` write from a detached child, so a guard's deny or `routing-allow` escape is emitted without waiting on the engine; the child has a 5 s total deadline in place of the former 0.25 s per-socket timeout, and a failed write still lands one drop-meter record.

## [7.88.0] - 2026-10-28

Plugin version aligned with conexus 7.88.0. These plugin changes become live at this pin (the `PENDING_RELEASE.md` entries, now emptied).

- **conexus-prose-edit ships as its own opt-in plugin** (nexus-scmcs). `/prose-edit` and its line-editor agent move out of the nexus repo's `.claude/` into `prose-edit/`, with a marketplace entry and a `setup` report; the version-lockstep hook's fallback plugin list names it. `prose-edit/**`, `conexus/hooks/scripts/version_lockstep_hook.py`.
- **The upgrade skill no longer says a note's TTL is lost on an upgrade** (nexus-6pfgb.14); it names `nx store export`. `conexus/skills/upgrade/SKILL.md`.

## [7.87.1] - 2026-10-26

Plugin version aligned with conexus 7.87.1, a plugin-only release off 7.87.0. These plugin changes become live at this pin.

- **conexus-tool-spill keeps its spill directory private on a shared box** (nexus-a9e7j). The spill files hold full command output, and on a Linux box several users share they sat in a world-readable `/tmp` directory. Each spill now first makes the directory owner-only (mode 700) through `/bin/sh`, since the mod's file write takes no mode. A symbolic link, a file, or a directory another user owns in its place turns spilling off for the session with one toast, and output then passes whole. On Windows a drive or UNC temp path runs no process and spills as before. `tool-spill/hooks/register.ts`, `tool-spill/README.md`.
- **conexus-tool-spill no longer re-cuts a Bash read of its own spill file** (nexus-i9a1p). Following the note with `sed -n`, `head` or `grep` on the saved file produced an output over the limit that was cut and saved again, so a long output could take several nested spills to read. A Bash command that names the spill directory (`claude-tool-spill-<user>`, in any spelling: the full path, `$TMPDIR/...`, a `cd` into it, either separator) now passes whole up to 4 times `limit` (16 KB by default); a larger read is cut and saved like any other, so nothing is lost when an unrelated command happens to name the directory. The note now says to read a slice with the Read tool, which the mod never cuts. `tool-spill/hooks/register.ts`, `tool-spill/README.md`.

## [7.87.0] - 2026-10-26

Plugin version aligned with conexus 7.87.0. These plugin changes become live at this pin (the `PENDING_RELEASE.md` entries, now emptied).

- **conexus-tool-spill option titles and install notes say what each setting changes and what a blank field means** (nexus-121ke). `tool-spill/.claude-plugin/plugin.json`, `tool-spill/README.md`.
- **conexus-tool-spill counts the `<persisted-output>` marker only at the start of a Bash result** (nexus-x967v). Output that merely quotes the marker is cut like any other large output. `tool-spill/hooks/register.ts`.
- **The subagent git-integrity check is removed** (nexus-i93tz). `hooks/scripts/routing/subagent_git_integrity_check.py` is deleted, its three `hooks.json` registrations and its `registry.yaml` rule are gone; the git-write guard stays, frozen, and its docstring and the routing README list the routes it does not cover.
- **`rdr-create` confirms the RDR number is free in T2 before using it** (nexus-3piej). `skills/rdr-create/SKILL.md` Step 2.
- **The `nexus` skill says a catalog subtree in `nx_answer(scope=...)` filters and is never a corpus** (nexus-jypmj.1.16). `skills/nexus/SKILL.md`, `skills/nexus/reference.md`.

## [7.86.3] - 2026-10-25

Plugin version aligned with conexus 7.86.3. These plugin changes become live at this pin (the `PENDING_RELEASE.md` entries, now emptied).

- **A third plugin, `conexus-tool-spill`, installs from the marketplace** (nexus-121ke). `tool-spill/`: in the main conversation, a Bash or Read result over the size limit goes to a file and the model sees its head (Bash: head and tail of each stream, with a count of error lines in the cut middle) and the path. Opt-in: `/plugin install conexus-tool-spill@nexus-plugins`; `limit`, `head`, `tail` and `includeHeadless` are its settings.
- **The lockstep hook's fallback plugin set names `conexus-tool-spill`** (nexus-121ke). `hooks/scripts/version_lockstep_hook.py`, used only when no marketplace.json is reachable.
- **The orchestration skill's Working Rules name the decisions that need a sequential-thinking call** (nexus-rkats). `skills/orchestration/reference.md`: a closed list replaces "before every decision".

## [7.86.2] - 2026-10-25

Plugin version aligned with conexus 7.86.2. These plugin changes become live at this pin (the `PENDING_RELEASE.md` entries, now emptied, the deferred one included).

- **The RDR accept checklist and the enrich-plan and composition-probe skills say who writes the enrichment** (nexus-cyztb). `skills/rdr-accept-checklist/SKILL.md` step 7.4 calls `nx_enrich_beads` once per implementation bead and appends each non-empty result to the bead's notes with `bd update --append-notes`; `skills/enrich-plan/SKILL.md` says the tool returns text and writes nothing; `skills/composition-probe/SKILL.md` sets `metadata.coordinator` with `bd update --set-metadata`.
- **The shared error-handling guidance matches MCP error results** (nexus-6b6hq). `resources/agent-shared/ERROR_HANDLING.md`: a memory, store or scratch write error now arrives as an MCP error result (`isError: true`) whose text begins `Error: `, not as a success string.

## [7.86.1] - 2026-10-25

Plugin version aligned with conexus 7.86.1. These plugin changes become live at this pin (the `PENDING_RELEASE.md` entries, now emptied, the deferred ones included).

- **The setup command and the stand-in carry the install sizes re-measured on 7.86.0** (nexus-q04tu). `commands/setup.md` and `launch/nx_standin.py`: Local about 0.8 GB down (1.0 GB on Linux), 2.8 to 3.0 GB on disk; Cloud and CLI only about 0.5 GB down (0.6 GB on Linux), 2.0 to 2.3 GB on disk; the PDF stack is about 285 MB down and 1.0 GB on disk on macOS, 390 MB and 1.3 GB on Linux. The stand-in's `setup` tool description matches the real server's.

## [7.86.0] - 2026-10-25

Plugin version aligned with conexus 7.86.0. These plugin changes become live at this pin (the `PENDING_RELEASE.md` entries, now emptied, the deferred ones included):

- **The plugin setup installs PDF support by default and shows the measured install sizes** (nexus-2k66t.4.2, nexus-2k66t.4.9, nexus-2k66t.4.10, nexus-w8ug5). `launch/nx_setup.py` runs `nx self install --bootstrap --extras pdf`; `start --slim` leaves PDF support out and records the choice, `--no-slim` installs it over an inherited slim run. `commands/setup.md` and the stand-in (`launch/nx_standin.py`) show the full default install with a slim line, and the stand-in's `setup` tool takes the same `slim` argument as the real server.
- **A plugin-setup user hears when PDF support was left out** (nexus-vyy65). On a Windows machine that cannot load the PDF stack, `launch/nx_setup.py` copies the bootstrap's "PDF support will not be installed by this build." line into its done message.
- **The lockstep action no longer kills an upgrade-time rebuild** (nexus-2k66t.4.7, nexus-qytet, nexus-vyy65). `hooks/scripts/version_lockstep_action.py` detaches plain `nx upgrade` instead of running it under the 120 s cap, gives `nx self install` its own 1800 s budget (`NX_LOCKSTEP_SELF_INSTALL_TIMEOUT`), logs the last 500 characters of a failed install's stderr, and records a slim-build line in `lockstep.log` as `lockstep_pdf_slim`.
- **The upgrade skill clears a saved service URL with `nx config unset`** (nexus-t99tw). `skills/upgrade/SKILL.md`, the pre-PG hop's local-engine precondition, on clients 7.81.0 and later; the hand edit stays for older clients.

## [7.85.0] - 2026-10-23

Plugin version aligned with conexus 7.85.0. These plugin changes become live at this pin (the `PENDING_RELEASE.md` entries, now emptied, the deferred ones included):

- **The mailbox and peer-messaging skills say a session's name is armed automatically** (nexus-u839f). `skills/mailbox/SKILL.md` and `skills/peer-messaging/SKILL.md`: the MCP server arms the name from Claude Code's session registry at start and after `/clear` and re-reads it about once a minute, so a `/rename` is followed; `tuple_subscribe("mailbox/<name>")` is the explicit form, for a host without the registry or when peers cannot reach the session by name. Live with the client half in this release.

## [7.84.0] - 2026-10-22

Plugin version aligned with conexus 7.84.0. These plugin changes become live at this pin (the `PENDING_RELEASE.md` entries, now emptied, the deferred ones included):

- **Routing events carry the session id** (nexus-m4lej). `log_routing_event` in `hooks/scripts/routing/_lib.py` defaults to the session id of the payload `run_hook` read, so the credential-print and subagent git-write guards' `routing_events` rows carry a session; the drop meter keeps it too.
- **The mailbox drain hook marks senders the engine's stamp does not confirm** (nexus-ggmg7, nexus-ohvpe, nexus-syylf, JDR-002). `hooks/scripts/mailbox_drain.py` renders `[unverified]` when `from` differs from the engine's `sender_session` stamp, `[unattested]` when the stamp is null, and `[agent mail, sent under session <S>]` for an agent-id `from`; a row with no `sender_session` key (an engine before engine-service-v0.1.163) gets no mark. The predicate is the new stdlib-only `hooks/scripts/_tuple_sender.py`, byte-identical to `nexus.tuple_sender`. No mark is not verification.
- **The mailbox skill states the sender rules** (nexus-zl1jv, nexus-e4kls, nexus-ggmg7, nexus-g2ckl). `from` is a claim and the tenant is the boundary (JDR-002); `mailbox_send` refuses a session id in `from_address` other than this session's own; the skill gives the default `from` order, the subscribe asymmetry, how a non-Claude-Code host reads, and what each mark means.

## [7.83.1] - 2026-10-21

Plugin version aligned with conexus 7.83.1. No plugin-side changes: 7.83.0 was tagged but never published, and 7.83.1 is that tree plus a release record. The 7.83.0 entries below become live at this pin.

## [7.83.0] - 2026-10-21

Plugin version aligned with conexus 7.83.0. These plugin changes become live at this pin (the `PENDING_RELEASE.md` entries, now emptied, the deferred ones included):

- **Subagent git-state integrity check, report only** (nexus-i93tz). A new routing hook snapshots the project repository's shared git state (config, the top level of `hooks/`, `info/*`, `HEAD` and the checked-out branch) before a subagent's Bash call and diffs it after. A change is reported to the subagent and the user; a hook inside a subagent cannot reach the parent conversation, so the orchestrator hears of it at its next Bash call; delivery to a real Claude Code orchestrator has not been measured. Branch-tracking keys and `HEAD` movement are logged only. Not covered: the primary's index and working tree, a linked worktree's own `config.worktree`, `hooks/` below the top level, and a backgrounded Bash command past its start. Cost: the main conversation pays two launches per successful Bash call, about 53 ms. The per-call Bash hook count is now 4, the RDR-121 cap.
- **Subagent git-write guard** (nexus-7mgnd, nexus-0l6zh, nexus-gvg6t, nexus-dsr6a, nexus-13wz1, nexus-k66o5). Read-only `git merge-base` and `merge-tree` shapes pass; `git config` writes, verbs that write `.git/config` as a side effect, unsafe `help.autocorrect` settings and brace-expanded verbs are denied in a shared checkout. A provable linked worktree may run `git push`, `fetch` or `pull` with `-u` for its own branch when the command names no other repository (nexus-k66o5). The guard also arms on `gh` and `hub` commands that move `HEAD` (nexus-0l6zh).
- **Stdlib MCP servers share one stdio loop and survive hostile input** (nexus-rwv5i, nexus-ing7a). `launch/_stdio_loop.py` is new; sequential-thinking and the setup stand-in decode each line as strict UTF-8, answer a bad line with a parse error and a null id, and report an unexpected handler error as `-32603`.
- **Descriptions without angle brackets** (nexus-0nskc). Five skill, agent and command descriptions drop angle-bracket placeholders, which Claude Desktop's plugin sync rejects. The conexus `plugin.json` also drops its `bugs` and `engines` keys, and the sn manifest its `bugs` key, which the same sync did not recognise.
- **Setup and lockstep** (nexus-36qyh, nexus-0ky29, nexus-ehg1y). A missing git no longer fails setup, and only after `nx doctor`'s sweep finished; the lockstep hook's behaviour with a missing or stale marker is documented.
- **Endpoint userinfo refused** (nexus-ujbf8). The plugin's endpoint resolver, the routing telemetry and the mailbox drain refuse a `service_url` carrying `user:password@`, as the CLI does.
- **Docs** (nexus-6g218, nexus-y67n5, nexus-mcfaj, nexus-nt76j). The upgrade skill's 6.18.1-against-managed and RDR-192 census wording; what a hook `ask` does with no human present; `ERROR_HANDLING.md` no longer names the retired `HttpVectorClient.put`.

## [7.82.0] - 2026-10-17

Plugin version aligned with conexus 7.82.0. These plugin changes become live at this pin (the `PENDING_RELEASE.md` entries, now emptied):

- **Six wrapper skills retired** (nexus-dg7i6.6). `code-review`, `debugging`, `development`, `test-validation`, `query` and `using-nx-skills` are gone; their procedure lives in the agents and rules, and the skills, agents and commands that named them now name the agent or tool.
- **Agents carry the skill procedure** (nexus-dg7i6.3). `code-review-expert`, `substantive-critic`, `developer` and `strategic-planner` carry the round rules, confirmation pass, first-live-run hand-back and continuation `ttl` their skills held, since the model dispatches the agents and never loaded the skills.
- **Ten commands hidden from the model** (nexus-dg7i6.2). `debug`, `review-code`, `test-validate`, `create-plan`, `implement`, `research`, `analyze-code`, `plan-audit`, `rdr-list` and `nx-preflight` carry `disable-model-invocation: true`; the `/slash` forms stay, and model-facing text names the skill or tool instead.
- **`bd` commands replace `/beads:` pointers** (nexus-dg7i6.4). Agents, skills and shared resources name `bd <verb>`; the session-start hook prints `bd prime` when the beads plugin is off.
- **SessionStart hook timeouts** (nexus-3ya9d). Every entry in `hooks/hooks.json` gets a 30 s cold-start allowance for `uv tool run`, so a first session on Windows no longer has its hooks cancelled.
- **Desktop restart step** (nexus-93xx0). The stand-in and setup say that Claude Desktop needs the app quit and opened again after setup; a new chat keeps the running stand-in.
- **Measured sizes** (nexus-gxzfq). The four-choice question, `/conexus:setup` and the stand-in give the measured sizes on disk: Local about 2.4 to 3.1 GB, Cloud and CLI only about 2.1 to 2.3 GB.
- **Outcome-graded evals** (nexus-dg7i6.7). `evals/` gains outcome-graded cases on scaffolded projects and the run command's tool grants.

Claude Desktop picks these up only after the marketplace is removed and added again (RDR-228 Discovery 6).

## [7.81.0] - 2026-10-16

Plugin version aligned with conexus 7.81.0. These plugin changes become live at this pin (the `PENDING_RELEASE.md` entries, now emptied), all from RDR-228 Phase 2 unless named:

- **Setup process** (nexus-sv2wx.15, nexus-sv2wx.17, nexus-sv2wx.18, nexus-sv2wx.20). `launch/nx_setup.py` is new: one detached process that builds the CLI (`uv tool run ... nx self install --bootstrap`, CPU torch on Linux), then for mode `local` runs `nx init`, for mode `cloud` serves a one-time loopback page where the user types the service address, token and tenant, and records its stage in `setup/status.json`. It repairs a CLI that is found and cannot start.
- **`setup` and `setup_status` in the stand-in** (nexus-sv2wx.16, nexus-sv2wx.17, nexus-sv2wx.18). `launch/nx_standin.py` gives the two tools their work and puts the one question (local, cloud, CLI only, not now) in its instructions; the launcher hands the setup script to the real server and serves the stand-in for a CLI that cannot start.
- **Session-start hook, eight states** (nexus-sv2wx.17, nexus-sv2wx.18). `hooks/scripts/nx_setup_notice.py` reports the first state that matches, from a live setup run to no service set up, and names the managed service.
- **Found-and-cannot-start** (nexus-sv2wx.17, nexus-sv2wx.20). `hooks/scripts/_cli_lookup.py` gains `cannot_start`, a files-only check that also reads `uv`'s sh polyglot scripts; the hook shim, the launcher and the lockstep hook use it. `hooks/scripts/_endpoint_resolve.py` gains `endpoint_usable`.
- **`/conexus:setup`** (nexus-sv2wx.17, nexus-sv2wx.18, nexus-sv2wx.24). `commands/setup.md` is new: it shows the choices still open, asks first, offers Cloud without ever asking for the token, and starts a stopped local service. `registry.yaml` lists it; `README.md` describes the command and the two tools.
- **Lazy imports for the session-start hook** (nexus-sv2wx.17). `hooks/scripts/_exec_path.py` imports `shutil` only on POSIX.
- **Orchestration skill cites the moved engine rules** (nexus-2ziaz). `skills/orchestration/SKILL.md` names `.claude/rules/releases-and-engine.md`.

Claude Desktop picks these up only after the marketplace is removed and added again (RDR-228 Discovery 6). Desktop offers plugin skills and not plugin commands (T2 `nexus_rdr/228-research-38`), so a Desktop user asks "set up Nexus" instead of typing `/conexus:setup`.

## [7.80.0] - 2026-10-15

Plugin version aligned with conexus 7.80.0. These plugin changes become live at this pin (the `PENDING_RELEASE.md` entries, now emptied):

- **`nexus` tools besides eight core ones load through tool search** (nexus-fbtyl). `.mcp.json` drops the server-level `alwaysLoad: true` on `nexus`; the server flags `search`, `query`, `memory_get`, `memory_put`, `memory_search`, `scratch`, `store_get` and `store_put` as always-loaded in their own tool metadata, so the other 36 no longer sit in every session's first request. Measured on Claude Code 2.1.300: the same tool choice and success as all-eager, a 41% smaller first request.
- **Hook text IO as UTF-8** (nexus-3fme8, nexus-ox0c0). `hooks/scripts/version_lockstep_hook.py`, `version_lockstep_action.py`, `_endpoint_resolve.py`, and the sn plugin's `auto_approve_sn_mcp.py` and `worktree_guard.py` read and write their files as UTF-8, not the locale encoding (cp1252 on Windows).
- **Hook subprocess output as UTF-8** (nexus-ikoqj). The lockstep hook and action and the subagent git-write guard decode the `git`, `uv` and `nx` output they read as UTF-8 with replacement.
- **Subagent ssh to chas** (nexus-yc7fs). `hooks/scripts/routing/subagent_git_write_requires_orchestrator.py` lets a subagent run one `ssh chas-test '<git write>'` command, whose git runs in chas's clone, under a literal-character allowlist.

## [7.79.0] - 2026-10-14

Plugin version aligned with conexus 7.79.0. These plugin changes become live at this pin (the `PENDING_RELEASE.md` entries, now emptied), all from RDR-228 Phase 1 and the Windows work:

- **Servers and hooks through the launcher** (nexus-sv2wx.5, nexus-sv2wx.8). `.mcp.json` starts `nexus` and `nexus-catalog`, and `hooks.json` runs the `nx-hook` session-start entries and the session-end entry, through `launch/nx_launch.py`. The launcher finds the CLI in the install directory's generation, then on `PATH`, and with no CLI a hook exits 0 with one line and a server is answered by the stand-in.
- **Stand-in servers** (nexus-sv2wx.6). `launch/nx_standin.py` answers in place of `nx-mcp` when no CLI is installed and says so in its instructions; its `setup` tool gives the manual install commands. In place of `nx-mcp-catalog` it offers no tools.
- **Setup notice** (nexus-sv2wx.7, nexus-217c3). `hooks/scripts/nx_setup_notice.py` is the first session-start entry: silent when `nx-mcp` resolves or in a cloud session, otherwise it tells the model Nexus is not installed and gives the install commands.
- **One CLI lookup** (nexus-sv2wx.5). `hooks/scripts/_cli_lookup.py` is shared by the launcher and the hook shim, so `nx_hook_shim.py` also finds an install made after the application started.
- **Version lockstep** (nexus-sv2wx.8, nexus-sv2wx.9, nexus-gdllu). The hook does nothing when `nx` does not resolve, its action finds `nx` by the launcher's lookup, and the hook reads the plugin list from the marketplace's own clone when it runs from the cache copy.
- **Hook exec off the working directory on Windows** (nexus-f9bgu.38). `hooks/scripts/_exec_path.py` skips a `PATH` entry that is the working directory, a driveless rooted entry, and a `.cmd` or `.bat` hit.

Claude Desktop picks these up only after the marketplace is removed and added again (RDR-228 Discovery 6).

## [7.78.0] - 2026-10-12

Plugin version aligned with conexus 7.78.0. No plugin-side changes: `PENDING_RELEASE.md` held no entries.

## [7.77.1] - 2026-10-11

Plugin version aligned with conexus 7.77.1. No plugin-side changes: `PENDING_RELEASE.md` held no entries.

## [7.77.0] - 2026-10-10

Plugin version aligned with conexus 7.77.0. No plugin-side changes: `PENDING_RELEASE.md` held no entries.

## [7.76.0] - 2026-10-09

Plugin version aligned with conexus 7.76.0. This plugin change becomes live at this pin (the deferred `PENDING_RELEASE.md` entry, now emptied):

- **Brief checklist for implementer dispatches** (nexus-yjg4v). `conexus/skills/development/SKILL.md` gains a Pre-Dispatch: Brief Checklist section and a Brief Checklist block in the developer relay: five questions (consumers, final display point, local and cloud modes, resource bounds, cache and shared state) a brief answers or marks `UNKNOWN: resolve first`. The SubagentStart hook injects the same questions into every implementer dispatch; both halves ship together in this release.

## [7.75.0] - 2026-10-08

Plugin version aligned with conexus 7.75.0. No plugin-side changes: `PENDING_RELEASE.md` held no entries.

## [7.74.2] - 2026-10-08

Plugin version aligned with conexus 7.74.2. No plugin-side changes: `PENDING_RELEASE.md` held no entries.

## [7.74.1] - 2026-10-08

Plugin version aligned with conexus 7.74.1. No plugin-side changes: `PENDING_RELEASE.md` held no entries.

## [7.74.0] - 2026-10-07

Plugin version aligned with conexus 7.74.0. These plugin changes become live at this pin (the `PENDING_RELEASE.md` entries, now emptied):

- **Hooks never run a `.venv` interpreter** (nexus-f9bgu.36). `conexus/hooks/hooks.json` and `sn/hooks/hooks.json` launch every uv entry as `uv tool run --directory ${CLAUDE_PLUGIN_ROOT} --no-config --quiet --python >=3.12 python <script>`. `uv run --no-project` used a `.venv` Python found in the starting directory or a parent, so a cloned repository, `~/.venv` or a `C:\.venv` could supply the interpreter for every hook.
- **Hooks never execute a binary from the cwd** (nexus-f9bgu.36). The new `_exec_path.which_off_cwd` resolves `nx-hook`, `uv`, `nx`, `git` and `python3.1x` on PATH alone and spawns the absolute path; on Windows a bare name is searched in the cwd first and a hook's cwd is the project. The hook scripts take the project from the payload's `cwd`, else `CLAUDE_PROJECT_DIR`, since their own cwd is now the plugin root. No behaviour change on POSIX.
- **The lockstep markers live in the nexus config dir** (nexus-f9bgu). `cli_lockstep_marker`, `ref_drift_lockstep_marker` and `lockstep.log` follow `NEXUS_CONFIG_DIR` (else `~/.config/nexus`), so the hook, the action and `nx upgrade`'s precondition use one file.
- **The MCP servers need no Node.js** (nexus-f9bgu). sequential-thinking runs from `conexus/mcp/sequential_thinking.py`, a standard-library Python port of the upstream server's one tool with the same schema and result; context7 is declared as the hosted endpoint `https://mcp.context7.com/mcp`. `/nx-preflight` drops its Node.js row.
- **Windows hook output** (nexus-f9bgu). `nx_hook_shim.py` recognises an older CLI's unknown-verb line ending in CRLF, and sn's `session_start.py` writes its section as UTF-8 bytes rather than cp1252 text.
- **A smaller SubagentStart injection** (nexus-wd0at). The Serena and Context7 sections are shorter with every instruction kept, and the stray `CONTEXT7` heredoc line is gone.
- **The shared-tree lock snippet claims by an exclusive pid write** (nexus-bo01z). `resources/agent-shared/CONTEXT_PROTOCOL.md`; uutils `mkdir` on Ubuntu 26.04 reports a lost create race as success. This was deferred to this client release because the bead also changes the generation installer.

## [7.73.0] - 2026-10-07

Plugin version aligned with conexus 7.73.0. No plugin-side changes:
`PENDING_RELEASE.md` held no entries, so nothing becomes live at this pin.

## [7.72.1] - 2026-10-06

Plugin version aligned with conexus 7.72.1. No plugin-side changes.

## [7.72.0] - 2026-10-06

Plugin version aligned with conexus 7.72.0. Everything `PENDING_RELEASE.md` held
since v7.71.0 becomes live at this pin (eleven entries):

- `skills/nexus/reference.md` calls the `store_get_many` cap the "300-record
  read cap (MAX_QUERY_RESULTS)" rather than a ChromaDB one, matching SKILL.md
  (nexus-rf87b). Text only.
- `hooks/scripts/_endpoint_resolve.py` derives the lease file name from a
  stdlib mirror of `service_identity()`: the uid on POSIX (unchanged), the user
  SID on Windows (nexus-f9bgu.16).
- `hooks/scripts/_endpoint_resolve.py` refuses a local-supervisor lease whose
  ACL grants another account on Windows, instead of testing `st_mode` bits that
  Windows reports as `0o666` for every file. POSIX is unchanged (nexus-f9bgu.22).
- `hooks/scripts/_endpoint_resolve.py` retries a Windows sharing violation for
  up to 2 s when it reads the supervisor lease, so a read during the
  supervisor's lease replace no longer resolves to no endpoint (nexus-f9bgu.44).
- `hooks/scripts/_endpoint_resolve.py` resolves "no lease" instead of raising
  when the Windows user SID cannot be read, and caches the SID and the
  advapi32/kernel32 bindings per process (nexus-f9bgu.33).
- `hooks/hooks.json` launches its seven plugin-resident entries as
  `uv run --no-project --no-config --quiet <script>` instead of
  `python3 <script>`. Stock Windows has no `python3` on PATH, so those hooks
  never fired there. A machine with no Python 3.12 or newer has uv fetch one on
  the first hook run (nexus-efk2h).
- `hooks/scripts/version_lockstep_hook.py`, `hooks/scripts/mailbox_drain.py`,
  `hooks/scripts/routing/credential_print_guard.py` and
  `hooks/scripts/routing/subagent_git_write_requires_orchestrator.py` each
  gained a PEP 723 `requires-python = ">=3.12"` block, so uv runs them under a
  3.12+ interpreter (nexus-efk2h). No other behaviour change.
- `hooks/scripts/nx_hook_shim.py` forwards only the signals the platform has.
  It named `signal.SIGHUP` unconditionally, which does not exist on Windows and
  raised AttributeError after `nx-hook` had started (nexus-efk2h). No change on
  POSIX.

## [7.71.0] - 2026-10-04

Plugin version aligned with conexus 7.71.0. Everything `PENDING_RELEASE.md` held
since v7.70.0 becomes live at this pin (four entries):

- `.mcp.json` sets `alwaysLoad: false` on `nexus-catalog` (10 tools, about 3.4k
  tokens of schema), so Claude Code loads those schemas through tool search on
  first use. `nexus` and `sequential-thinking` keep `alwaysLoad: true`
  (nexus-ivi4s).
- `skills/nexus/SKILL.md` drops the ten direct `operator_*` call examples and
  points at `nx_answer`. It ships with this client release because it is the
  one that stops advertising the operators as MCP tools (nexus-ivi4s).
- `skills/nexus/reference.md` replaces the ten per-operator tool sections with
  one table of plan verbs and drops the operators from its core-tool list. Same
  pairing as the entry above (nexus-ivi4s).
- `commands/nx-preflight.md` no longer assumes its preflight output is present;
  when the `!` preamble's output is missing it runs
  `nx command-context nx-preflight` (nexus-0cq5m). Text only.

## [7.70.0] - 2026-10-04

Plugin version aligned with conexus 7.70.0. Everything `PENDING_RELEASE.md` held
since v7.69.0 becomes live at this pin (41 entries, all from the 2026-10-03 process
cleanup, nexus-0r1uz, plus the doc-drift fixes, nexus-aruua):

- `hooks/hooks.json` drops the RDR-184 ledger and RDR-205 projector hooks, the
  behaviour census, the bd-close review gate, the phase-review close gate, Stop
  verification, StopFailure, PostCompact and the divergence-language guard.
  PreToolUse Bash carries two hooks (the subagent git-write guard and the
  credential-print guard); no rule is `fail_closed`. `bd close` is no longer
  gated on a review marker. The deleted scripts go with their entries
  (`behaviour_census.py`, `routing/phase_review_close_requires_gate.py`,
  `divergence-language-scan.py`); `mailbox_drain.py`, `_endpoint_resolve.py`,
  `routing/_lib.py`, `_hook_logging.py` and `_interpreter.py` lose only comments
  and one unused credential-policy helper.
- Skills: `orchestration` drops the Background-Teammate Ledger, the
  ledger-reading wait section and the agent-verify-claims text; `mailbox` drops
  the unacked-request sweep; `rdr-audit-checklist` drops the `schedule` and
  `unschedule` subcommands and their launchd and crontab templates;
  `phase-review-gate` is a short manual checklist; `rdr-close` drops the Problem
  Statement Replay, the force-implemented audit path and the T1 marker;
  `rdr-create`, `using-nx-skills`, `writing-nx-skills` and `code-review` lose the
  text that described deleted verbs or the `review-completed` marker; the
  `nexus` skill no longer attributes the 300-record read cap to ChromaDB.
- Commands: `continuation` drops the two ledger audits; `rdr-audit` drops the
  schedule text; `devonthink-index`, `rdr-list`, `rdr-gate`, `rdr-fix` and
  `rdr-accept` no longer say their data is pre-loaded with no tool calls allowed;
  they name the preamble command to run when the `!` preamble did not.
- Agents: `code-review-expert` and `substantive-critic` drop the
  `review-completed` marker prohibition; `developer` drops the
  `.beads/issues.jsonl` clause (the export is untracked).
- `resources/agent-shared/CONTEXT_PROTOCOL.md`, `resources/rdr/TEMPLATE.md`,
  `registry.yaml` and `README.md` updated to match (the core server registers 2
  internal `hook_*` tools, not 12).

## [7.69.0] - 2026-10-03

Plugin version aligned with conexus 7.69.0. No plugin-side changes: nothing
under `conexus/` or `sn/` differs from `v7.68.0`, and `PENDING_RELEASE.md` held
no entry.

## [7.68.0] - 2026-10-02

Plugin version aligned with conexus 7.68.0. The plugin-side change held since
7.67.0 goes live as `source.ref` advances to `v7.68.0`.

- `skills/upgrade/SKILL.md` drops two sentences the new `rdr192-manifest-backfill`
  ladder rung made false ("never opens the completion store", "neither needs a
  service token") and adds a section on that rung and its deferred failure mode
  (nexus-wbfpw.41).

## [7.67.0] - 2026-09-29

Plugin version aligned with conexus 7.67.0. The plugin-side changes held since
7.66.0 go live as `source.ref` advances to `v7.67.0`.

- The sn plugin's `hooks/scripts/auto_approve_sn_mcp.py` auto-approves only
  Serena's read tools and Context7 (nexus-2lf1v). Serena's writers,
  `jet_brains_debug` (arbitrary Groovy/Java in the IDE's JVM),
  `query_project`, `onboarding` and `restart_language_server` now get no
  decision, so Claude Code prompts or asks its auto-mode classifier, as for
  Edit and Write. Add the writers you use by name to `permissions.allow` to
  keep editing without prompts. `hooks/scripts/serena-section.md` tells
  subagents that Serena writes now prompt and to fall back to Edit or Write
  rather than retry a denied one.
- `hooks/hooks.json` drops the `UserPromptSubmit` entry for
  `nx-hook mcp-connect-check`, the "nx-mcp is not connected" warning, which
  fired on live servers and cost 270 to 300 ms per prompt (nexus-qxyqz). The
  verb stays in the CLI as a silent no-op for older plugins.
- `hooks/scripts/routing/subagent_git_write_requires_orchestrator.py` arms
  only on `git` as the command, not on a path or word that contains it
  (`~/git/nexus`, `.git/hooks`, `git-workflow.md`), so those no longer deny a
  subagent's Bash command (nexus-0r5l8). Every catalogued bypass still denies.
- `hooks/scripts/routing/_lib.py` gains `ask_envelope`/`ask`, the PreToolUse
  decision that forces a permission prompt where an advisory would let the
  auto-mode classifier approve (nexus-nmzsg). The bead-close gate that uses it
  runs from the CLI and takes effect when the CLI is updated.

## [7.66.0] - 2026-09-29

Plugin version aligned with conexus 7.66.0. No plugin-side changes: nothing
under `conexus/` or `sn/` changed since v7.65.0, and the pending-release ledger
had no entries to clear. The background-agent ledger's per-outcome logging
(nexus-uzntx) lives in the CLI's hook code, so it takes effect when the CLI is
updated.

## [7.65.0] - 2026-09-28

Plugin version aligned with conexus 7.65.0. No plugin-side changes: nothing
under `conexus/` or `sn/` changed since v7.64.2, and the pending-release ledger
had no entries to clear. This release's hook fixes (the SubagentStart context
injection, nexus-fow78, nexus-8t9w8, nexus-xn9ut, and the bead-close gate's
stamp budget, nexus-8t9w8) live in the CLI's hook code, so they take effect
when the CLI is updated. The plugin as installed before the rename,
`nx@nexus-plugins`, is now flagged at MCP startup, in `nx upgrade` and in
`nx doctor` (nexus-qocnk). See the root CHANGELOG, including its correction to
the 7.64.2 remedy (GHSA-mc84-6gjq-vm2p).

## [7.64.2] - 2026-09-28

Plugin version aligned with conexus 7.64.2. Security fix (nexus-452oy): the
Bash routing hooks (`hooks/scripts/routing/`) no longer return an explicit
`permissionDecision: "allow"` on pass-through, warn or fail-open, which had
been skipping Claude Code's permission prompt for every Bash command no
permission rule covered. They now return no decision unless they deny. See the
root CHANGELOG's 7.64.2 entry for the full advisory.

## [7.64.1] - 2026-09-28

Plugin version aligned with conexus 7.64.1. No plugin-side changes.

## [7.64.0] - 2026-09-28

Plugin version aligned with conexus 7.64.0. The plugin-side changes held
since 7.63.0 go live as `source.ref` advances to `v7.64.0`: the new
tumbler-footnotes skill (nexus-sxiay); the RDR-184 and RDR-205 ledger hooks
moved to synchronous command-tier `nx-hook` verbs (nexus-5l8i8,
nexus-egm7p); the orchestration skill's resume guidance (nexus-xxvv3); the
mailbox drain claim loop fix (nexus-3lc5s); and the version-lockstep hook
deriving the plugin set from marketplace.json (nexus-smsau).

## [7.63.0] - 2026-09-26

Plugin version aligned with conexus 7.63.0. No plugin-side behaviour change in
this release.

## [7.62.0] - 2026-09-26

Plugin version aligned with conexus 7.62.0. The plugin-side changes go live as
`source.ref` advances to `v7.62.0`.

- `hooks/scripts/routing/credential_print_guard.py`, a new PreToolUse:Bash
  guard, denies printing a Claude Code credential: keychain reads of the
  credential items, `.credentials.json`, the protected token variables
  (`CLAUDE_CODE_OAUTH_TOKEN`, `NX_HARNESS_CLAUDE_OAUTH_TOKEN`) and other
  processes' environments (nexus-wauo1.22, nexus-wauo1.39). Registered in
  `hooks.json` and `routing/registry.yaml`. It runs through `python3`, so it
  does not run on native Windows yet.

## [7.61.0] - 2026-09-24

Plugin version aligned with conexus 7.61.0. The plugin-side changes go live as
`source.ref` advances to `v7.61.0`.

- The `mailbox` skill's low-level cross-session request/ack pattern uses
  `address_kind: session`; engine-service-v0.1.131 refuses `instance`
  (RDR-208 Phase 3, nexus-galkv.24).

## [7.60.0] - 2026-09-24

Plugin version aligned with conexus 7.60.0. The plugin-side changes go live as
`source.ref` advances to `v7.60.0`.

- `hooks/scripts/nx_hook_shim.py` passes SIGTERM, SIGINT and SIGHUP on to its
  `nx-hook` child and exits 128+signal, so a hook killed by its timeout no
  longer leaves the handler running (nexus-rcoze).
- `hooks/scripts/mailbox_drain.py` no longer reads the per-session
  `addresses.d` registry, so an instance-name mailbox is no longer drained
  (RDR-208 Phase 3, nexus-galkv.20). It still drains the session's own
  mailbox and `/clear` cleared-record mailboxes.
- The `mailbox` and `peer-messaging` skills say that subscribing a name only
  lets `mailbox_send` resolve it; mail to a name lands in that session's own
  mailbox (nexus-galkv.20).

## [7.59.0] - 2026-09-24

Plugin version aligned with conexus 7.59.0. The plugin-side changes go live as
`source.ref` advances to `v7.59.0`.

A plugin that updates before its CLI can no longer block a session. `nx-hook`
in conexus 7.55.0 to 7.57.x exits 2 on a hook verb it does not know, and exit 2
blocks prompts, Bash calls and MCP tool calls. Every hook whose verb one of
those CLIs lacks now runs through `hooks/scripts/nx_hook_shim.py`, which skips
it with a notice instead. That includes `auto-approve`, `pre-close-verification`
and `subagent-stop`, which the 7.58.0 plugin ran directly and a 7.55.0 CLI does
not register (nexus-rcoze).

The two MCP connection hooks held back from 7.58.0 are wired, through the shim:
a bounded wait for nx-mcp at session start, and a warning on a mid-session
disconnect (nexus-veh77).

## [7.58.0] - 2026-09-23

Plugin version aligned with conexus 7.58.0. This release carries real
plugin-side changes, which go live as `source.ref` advances to `v7.58.0`.

The conexus hooks keep their plugin scripts this release, deliberately. The
wheel now carries `nx-hook` verbs for the behaviour census, version lockstep,
both routing guards and the mailbox drain (nexus-t9klx), plus two new MCP
connection hooks (nexus-veh77), but `hooks.json` does not name them yet. An
older `nx-hook` exits 2 on a verb it does not know, so a plugin that updated
before its CLI would have blocked every prompt and every Bash call, and the
lockstep hook that repairs that skew was itself one of the new verbs. The
entries move once a CLI that knows them is the norm. Version lockstep stays a
stdlib-only plugin script permanently, so plugin-ahead skew can always repair
itself. Eight plugin scripts nothing ran are deleted (nexus-z9cz2).

The sn hooks launch through `uv run --no-project --no-config` instead of bare
`python3`, which stock Windows lacks, so a Context7-only user now needs uv for
the hooks too (nexus-j4iy0).

The sn worktree guard now denies a Serena write from a session that relocated
into a worktree without starting there. Such a write could succeed against the
primary checkout, and the tool's own dry-run report could say nothing was
applied when it had been. A session that genuinely started inside a worktree
keeps symbol editing there (nexus-ebx0s).

`rdr-close` archives post-mortems into the subject collection
`{repo}-rdr-research` instead of the repo's own owner-id collection, as
docs/collections.md Rule 1 requires (nexus-vupim). The orchestration skill and
the continuation command name the Workflow-tool agent's own ledger bucket, so a
Workflow run no longer reads as an undeclared dispatch (nexus-silj0).

## [7.57.0] - 2026-09-22

Plugin version aligned with conexus 7.57.0. No plugin-side changes: nothing
under `conexus/`, `sn/` or `.claude-plugin/` differs from the v7.56.0 tag except
the deletion of `conexus/hooks/scripts/preflight.py`, which was already unwired in
installed sessions — `hooks.json` has named the `nx-hook preflight` verb since
RDR-215 — so nothing a running session does changes.

Felt through the plugin even so, because both fixes land in tools an agent
reaches for constantly. `store_get` no longer returns duplicated text when it
rebuilds a PDF-derived document — the chunks were always stored correctly and
only the rebuild was wrong, so this repairs every affected document the moment
the release lands, with no re-index. Measured across the live store: 134 of 140
PDF-chunked documents, 30.4% of all knowledge documents.

And the catalog's path-keyed writers stop guessing. `nx dt index` refuses to
stamp a DEVONthink identity when the file path names more than one catalog
document, naming every candidate instead of silently writing to whichever came
first; `nx catalog session-summary` reports every document for a path rather
than one row's links as though they were the path's.

A known limit worth carrying into a session: documents indexed from markdown
(`docs__`, `rdr__`) can still read back with duplicated text at chunk seams.
That is a different cause, tracked separately, and is not fixed here — so
prefer reading an RDR off disk over `store_get` until it is.

## [7.56.0] - 2026-09-21

Plugin version aligned with conexus 7.56.0. No plugin-side changes: nothing
under `conexus/`, `sn/` or `.claude-plugin/` differs from the v7.55.3 tag, so
`PENDING_RELEASE.md` was already empty going into this release.

Felt through the plugin even so: the catalog `update` MCP tool now accepts
`alias_of`, so an agent can point a duplicate catalog entry at its canonical
one instead of choosing between a duplicated search result and deleting an
entry along with the links pointing at it. `show` and `resolve` follow the
chain server-side.

## [7.55.3] - 2026-09-21

Plugin version aligned with conexus 7.55.3. No plugin-side changes: nothing
under `conexus/`, `sn/` or `.claude-plugin/` differs from the v7.55.2 tag, so
`PENDING_RELEASE.md` was already empty going into this release.

Worth noting for plugin users even so, because it is felt through the plugin:
the client-side fix in this release is the one that stops the MCP stdio
connection dying under parallel agent dispatch. The hooks this plugin wires as
MCP tool calls carry 5-10 second timeouts and share one connection with tools
that run for tens of seconds; until 7.55.3 they could be starved past those
timeouts, and the late reply killed the transport. No plugin file changed —
the fix is entirely in the server this plugin talks to.

## [7.55.2] - 2026-09-21

Plugin version aligned with conexus 7.55.2. No plugin-side changes: nothing
under `conexus/`, `sn/` or `.claude-plugin/` differs from the v7.55.1 tag, so
`PENDING_RELEASE.md` was already empty going into this release and the pin
advance carries no behavioural surface with it.

## [7.55.1] - 2026-09-20

Three plugin-surface changes go live with this release, all of them fixes to
hooks that were shipped and inert:

- `hooks.json`: the three DECIDING hooks move off the `mcp_tool` tier onto
  `nx-hook` verbs (`pre-close-verification`, `subagent-stop`, `auto-approve`,
  the last wired twice). An `mcp_tool` hook cannot return a verdict, so the
  `bd close` review gate, the subagent-stop block and MCP auto-approve were
  all inert for the life of 7.55.0.
- `.mcp.json`: the `env` blocks are gone. They set `CLAUDE_PLUGIN_ROOT` to the
  literal `${CLAUDE_PLUGIN_ROOT}`, which Claude Code does not expand, and a
  non-empty literal is truthy — so three more hooks silently found nothing
  where they looked.
- `hooks/scripts/read_verification_config.py`: no longer spawned by the wheel.
  The reader is `nexus.hooks.verification_config` now; the script stays on
  disk only because the plugin-resident layer is not fully retired.

All notable changes to the conexus plugin are documented here.
Format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).
Versioning follows [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [7.55.0] - 2026-09-20

Paired engine: engine-service-v0.1.129, unchanged from 7.54.0. No engine cut.

The pin advance IS this release for the plugin: Claude Code loads it from the
tag `marketplace.json` pins, so all 35 ledger entries below have been on
`develop` and inert in every session until now.

The big one is RDR-215: the bash hook layer is gone. Twelve bash hook scripts
and the shell launcher are deleted, 25 of 25 `hooks.json` entries across both
tiers are re-declared in exec form, and the `expectations_*` ledger moved out
of a sourced bash library into `nexus.hooks.expectations` as `nx-hook` verbs.
A hook that was a shell script wrapping a Python script is now the Python
entry point, declared directly.

Also live with this tag:

- `conexus/skills/architecture/SKILL.md` distinguishes `--lexical` from
  `--hybrid`. It recommends `--hybrid` for discovery in three places, and the
  two flags now have similar-sounding names and different jobs — `--hybrid`
  re-ranks vector results by git frecency, `--lexical` adds exact-text hits
  and changes which rows come back. Without the distinction stated where
  agents read it, the two meanings drift apart in exactly the guidance used to
  choose between them.
- `conexus/skills/git-worktrees/SKILL.md` gains the one-session-one-worktree
  case, which it previously omitted entirely.
- `conexus/hooks/scripts/tuple_ledger_project.py` and the mailbox drain,
  behaviour census, version lockstep and routing guards are all re-declared or
  corrected; see `conexus/PENDING_RELEASE.md` in the release commit for the
  per-file reasons.

## [7.54.0] - 2026-09-19

Paired engine: engine-service-v0.1.129, unchanged from 7.53.0. No engine cut.

The pin advance IS this release. Everything below has been on `develop` and
inert in every session, because Claude Code loads this plugin from the tag
`marketplace.json` names.

- `hooks/hooks.json`: the SessionStart matcher gains `fork`. Claude Code has
  reported `/branch` and `--fork-session` as `source: "fork"` since 2.1.213
  and this matcher excluded it, so a fork fired no hook at all: the session
  marker kept naming the parent and the parent's channel waiter pushed the
  parent's mail into the fork. With the wheel's matching change a fork now
  hands the session off -- marker to the fork, no cleared record, the parent's
  mail left in the parent's mailbox (nexus-kdxyv, RDR-208).
- `hooks/scripts/mailbox_drain.py`: the dead `_session_marker_names` is
  deleted; unused since RDR-211 (nexus-kdxyv).
- Five skills' Model Selection sections named a default their own agent
  contradicts. An agent's frontmatter beats the session default, so each
  stated the wrong default and pointed its escalation advice the wrong way.
  `conexus/skills/research-synthesis`, `strategic-planning`, `architecture`, `debugging` and `deep-analysis` now name the file that pins the model (nexus-3uxbc).
- `nx-hook` is deliberately NOT registered as a console script yet: the
  command tier ships with an empty verb table, so the wheel does not put a
  binary on your PATH that exits with a diagnostic on every invocation
  (nexus-q02nx.2).

## [7.53.0] - 2026-09-18

Paired engine: engine-service-v0.1.129 (`REQUIRED_ENGINE_VERSION` (0, 1, 129),
was engine-service-v0.1.128), RDR-213 boards (bead nexus-q82tk), the
per-document pipeline row (nexus-edjmu) and the run epoch (nexus-8vu8p).
Plugin version aligned with conexus 7.53.0. This pin advance makes live the
nine plugin changes `PENDING_RELEASE.md` held:

- `hooks/scripts/rdr_hook.py`: the SessionStart RDR line reads a file's own
  frontmatter status before defaulting to draft, skips companion notes, and
  names the repo by its git common dir in a linked worktree, so a closed RDR
  is no longer told to run rdr-fix (bead nexus-u1jxt.7).
- `hooks/scripts/subagent-stop-scan.py`: a `SubagentHandback` tool_use counts
  as the completion report alongside `SendMessage`, so a background agent
  that hands back is no longer blocked once and made to re-send (bead
  nexus-4xo3k).
- `hooks/scripts/subagent-stop.sh`: the decision table, the report-check note
  and the block reason name SubagentHandback as a report (bead nexus-4xo3k).
- `hooks/scripts/tuple_ledger_project.py`: the report tuple's text comes from
  the last SendMessage `content` or SubagentHandback `message` (bead
  nexus-4xo3k).
- `hooks/scripts/subagent-start.sh`: the Completion directive names
  SubagentHandback first (bead nexus-4xo3k).
- `hooks/scripts/routing/subagent_git_write_requires_orchestrator.py`: the
  hand-back advice names SubagentHandback or SendMessage (bead nexus-4xo3k).
- `skills/orchestration/SKILL.md`: the completion protocol and HAND-BACK lines
  name SubagentHandback or SendMessage (bead nexus-4xo3k).
- `skills/rdr-audit-checklist/SKILL.md`: the worktree resolution names the
  current checkout as the root after an explicit path, ahead of
  `NEXUS_PROJECT_ROOTS` and the default candidates, as the code has resolved
  it since nexus-u1jxt.6 (bead nexus-mac7t review round).
- `skills/mailbox/SKILL.md`: a board post's notification names the subspace
  and tuple id only, read with `tuple_rd`; a post is announced once per
  session from the engine's per-subscriber stamp, and `tuple_subscriptions`
  lists the set without a cursor (bead nexus-q82tk).

## [7.52.0] - 2026-09-18

Paired engine: engine-service-v0.1.128 (`REQUIRED_ENGINE_VERSION` (0, 1, 128),
was engine-service-v0.1.127), RDR-213 (epic nexus-gomuo, bead nexus-vsipz) and
the intrastate remediation beads. Plugin version aligned with conexus 7.52.0.
This pin advance makes live the thirteen plugin changes `PENDING_RELEASE.md`
held:

- `hooks/scripts/auto-approve-nx-mcp.sh`: `tuple_channel_probe` is dropped
  from the auto-approve allow-list; the tool itself is deleted with RDR-213's
  proof gate (bead nexus-gomuo.1).
- `skills/mailbox/SKILL.md`: the push-delivery rule says the channel
  notification is a wake signal that carries a reference only; with the
  plugin's hooks the drain hook delivers the body at that same prompt,
  already claimed and acked, so the session claims nothing; without them
  the session claims with `tuple_in`, acts, then acks, nacks, or releases
  when only deferring, never nacks (bead nexus-gomuo.2).
- `skills/peer-messaging/SKILL.md`: a claimed mailbox row that is only
  being deferred, not answered, is given back with `tuple_release`, never
  `tuple_nack` (bead nexus-gomuo.2).
- `hooks/scripts/rdr_hook.py`: the SessionStart status loader keeps
  `RDR-NNN`-titled T2 status records, keyed on the bare number and counted
  once per RDR, so an accepted RDR is no longer read as draft for the
  rdr-fix line (bead nexus-nc08w.1); `_collection_exists`'s T3 timeout leg
  runs on a daemon thread, so a hung T3 client can no longer hold the hook
  open past its deadline until the harness's 10 s cap kills it (bead
  nexus-r8643).
- `agents/code-review-expert.md`: a mandated terminal `## Verdict` block
  with the same `- **outcome**:` field and the same three values
  `substantive-critic` emits; a lint checks both definitions carry it
  (bead nexus-4hoc0).
- `agents/substantive-critic.md`: the Recommended Next Step block precedes
  the Verdict block, which is always last (bead nexus-4hoc0).
- `skills/development/SKILL.md`: a new check, gate, census or lint pastes
  its first live run, with examined and skipped counts, into its bead
  before close; the rule is repeated at the commit and close step (bead
  nexus-uuf3w).
- `skills/phase-review-gate/SKILL.md`: the evidence-key note says Pass 1
  renumbers and heading-qualifies items when two §Approach lists each
  restart at 1, so keys are copied from the Pass 1 table (bead nexus-8tpw3).
- `skills/rdr-close/SKILL.md`: the file-flip step names `--reason` for
  closing a never-accepted draft, the lifecycle table's `close-unaccepted`
  edge (bead nexus-nc08w.4).
- `skills/rdr-create/SKILL.md`: the T2 record template writes
  `status: draft`, the lifecycle domain's lower-case value, not `Draft`
  (bead nexus-nc08w.5).
- `skills/rdr-gate-checklist/SKILL.md`: the critique is stored under the
  round-numbered title the preamble prints
  (`{id}-gate-critique-{date}-r{N}`), `{repo}_rdr` is its only home, and
  Layer 2 reads the preamble's computed census, with `Layer 2 VACUOUS` as a
  named non-pass (bead nexus-5r0ho).
- `skills/rdr-research/SKILL.md`: `add` takes `--classification` and
  `--method` from closed sets; the gate's Layer 2 reads them (bead
  nexus-5r0ho).
- `skills/rdr-fix-checklist/SKILL.md`: the fix-check record opens with
  `dispatches: 3` and one `FIX CHECK:` line per run; the gate preamble
  counts them (bead nexus-5r0ho).

## [7.51.1] - 2026-09-17

Paired engine: engine-service-v0.1.127 (unchanged from 7.51.0;
`REQUIRED_ENGINE_VERSION` (0, 1, 127)), bead nexus-tk2cz. Plugin version
aligned with conexus 7.51.1. This pin advance makes live the three
plugin changes `PENDING_RELEASE.md` held:

- `skills/mailbox/SKILL.md`: the board-topic rule and its checklist line
  no longer mention a watcher argument; `tuple_subscribe` is the whole
  call (RDR-211 follow-up, bead nexus-rplay.22).
- `skills/mailbox/SKILL.md`: the push-delivery rule names the
  dialog-free launch form, `--channels plugin:conexus@nexus-plugins`
  with the `allowedChannelPlugins` managed setting, beside the
  development-channels flag (bead nexus-tk2cz).
- `skills/peer-messaging/SKILL.md`: the waiting checklist names the
  channel notification and the drain hook at the next prompt in place
  of the deleted watcher (RDR-211 follow-up, bead nexus-rplay.22).

## [7.51.0] - 2026-09-17

Paired engine: engine-service-v0.1.127 (`REQUIRED_ENGINE_VERSION` (0, 1, 127)),
epic nexus-rplay (RDR-211). Plugin version aligned with conexus 7.51.0. This
pin advance makes live the plugin changes `PENDING_RELEASE.md` held:

- `hooks/scripts/auto-approve-nx-mcp.sh`: `tuple_release`, `tuple_subscribe`,
  `tuple_unsubscribe`, `tuple_subscriptions` and `tuple_channel_probe` join
  the auto-approve allow-list (RDR-211, beads nexus-rplay.9/.10/.11). Until
  this pin, a session on the installed plugin was prompted for permission on
  each new tool.
- `hooks/scripts/mailbox_drain.py`: the per-prompt re-arm (the watcher-lock
  liveness check and its `nx hook mailbox-arm` re-spawn) is deleted; drain,
  claim, render and dead-letter surfacing stay unchanged (nexus-rplay.14).
- `skills/mailbox/SKILL.md`: the Monitor-arm instructions and the 30-minute
  re-arm rule are replaced with the `tuple_subscribe` call and the
  development-channel launch flag/dialog; added the board-topic
  `tuple_subscribe` rule, the once-a-minute board posting convention, and
  the queue/lock claim lifecycle (`in`, `renew`, `ack`/`nack`/`release`,
  `ack` refused on a lock); the push-delivery rule now documents a pushed
  notification as a reference only (subspace, tuple id, claim id) — the
  body is read on purpose with `tuple_rd`, never carried in the
  notification (nexus-rplay.14, .15).
- `skills/peer-messaging/SKILL.md`: the watcher-ping delivery description is
  replaced with the channel + drain-hook floor description; "the armed
  mailbox watcher" becomes "the channel push"; the tuple space's lock
  template (`in`/`renew`/`release`; `ack` refused) is documented alongside
  the local file-based capacity locks that stay out of scope
  (nexus-rplay.14, .15, .19).

## [7.50.0] - 2026-09-16

Paired engine: engine-service-v0.1.126 (`REQUIRED_ENGINE_VERSION` (0, 1, 126)),
bead nexus-bc7ps. Plugin version aligned with conexus 7.50.0. No plugin-side
changes; `PENDING_RELEASE.md` held nothing at this cut.

## [7.49.0] - 2026-09-16

Paired engine: engine-service-v0.1.125 (`REQUIRED_ENGINE_VERSION` (0, 1, 125)),
beads nexus-r0vkh and nexus-a6mon. Plugin version aligned with conexus 7.49.0.
This pin advance makes live the plugin change `PENDING_RELEASE.md` held:

- `hooks/scripts/rdr_hook.py` (nexus-n9xjy): the SessionStart hook's
  path-derived fallback calls `nexus.indexer._conformant_name_for_repo`
  directly. The indexer's resolver wrapper no longer absorbs an unreachable
  catalog, so the previously-installed hook, paired with a 7.49.0 client,
  would have reported the repo as not indexed whenever the engine was down
  at session start.

## [7.48.0] - 2026-09-15

Paired engine: engine-service-v0.1.121 (`REQUIRED_ENGINE_VERSION` (0, 1, 121)),
bead nexus-xapt8. Plugin version aligned with conexus 7.48.0. No plugin-side
changes: `PENDING_RELEASE.md` held no entries at this cut.

## [7.47.0] - 2026-09-15

Paired engine: engine-service-v0.1.120 (`REQUIRED_ENGINE_VERSION` (0, 1, 120)),
RDR-207 Phase 1. Plugin version aligned with conexus 7.47.0. This pin advance
makes live the plugin change `PENDING_RELEASE.md` held:

- `skills/nexus/reference.md` (nexus-umm29): the T3 tier line says local mode
  embeds with bge-768 by default, or with Voyage when the local service is
  keyed, instead of implying Voyage is cloud-only.

## [7.46.2] - 2026-09-15

Paired engine: engine-service-v0.1.119 (`REQUIRED_ENGINE_VERSION` (0, 1, 119)),
unchanged. Plugin version aligned with conexus 7.46.2. This pin advance makes
live the plugin change `PENDING_RELEASE.md` held:

- `skills/mailbox/SKILL.md` (nexus-galkv.19): the push-delivery rule passes
  `persistent: true` only when the Monitor tool has that parameter, and
  re-arms on the 30-minute expiry notice.

## [7.46.1] - 2026-09-14

Paired engine: engine-service-v0.1.119 (`REQUIRED_ENGINE_VERSION` (0, 1, 119)),
unchanged. Plugin version aligned with conexus 7.46.1. This pin advance makes
live the plugin changes `PENDING_RELEASE.md` held:

- `hooks/scripts/mailbox_drain.py` (nexus-galkv.19): after a `/branch`, the
  fork's first prompt re-arms and moves the watcher self-stop marker to the
  fork, which stops the parent's watcher and releases its name lease; the
  watcher-liveness probe passes `ps -ww`.
- `skills/mailbox/SKILL.md` (nexus-galkv.19): a watcher from before a
  `/branch` also stops itself.

## [7.46.0] - 2026-09-14

Paired engine: engine-service-v0.1.119 (`REQUIRED_ENGINE_VERSION` (0, 1, 119)).
Plugin version aligned with conexus 7.46.0. This pin advance makes live the
plugin changes `PENDING_RELEASE.md` held:

- Session-id mail addressing (RDR-208 Phase 2):
  - The mailbox skill sends through the new `mailbox_send` MCP tool. A peer's
    name resolves through the session directory at send time; a name with no
    live holder, or with more than one, is refused with the failure named,
    and `nx tuple directory NAME` shows who holds a name so the sender can
    resend by session id. Raw `tuple_out` stays documented for a
    caller-controlled resend nonce and the cross-instance request/ack shape. A
    subagent passes `from_address` set to its own agent id (nexus-galkv.12).
  - The peer-messaging skill's mailbox-request example sends through
    `mailbox_send` and retires the "look up `ListAgents` right before sending"
    workaround; `ListAgents` is still how a sender learns a peer's name
    (nexus-galkv.12).
  - `auto-approve-nx-mcp.sh` allows `mailbox_send`, so a send does not prompt
    (nexus-galkv.10).
  - The mailbox skill documents `address_kind` as `{agent, instance, session}`,
    with `instance` retired after RDR-208 Phase 3 (nexus-galkv.2).
- `mailbox_drain.py`:
  - After a session's own mailbox, the drain reads
    `<config>/tuple-watch/cleared.<session id>` and empties every mailbox a
    `/clear` stranded. It deletes the record only once every named mailbox's
    claim loop ended empty, a read paged to the end shows no row except
    dead-lettered ones, and its pending file is empty; a record older than 7
    days is pruned. Each pass holds the address's pending-file lock for the
    whole pass, skips the mailbox when the lock is busy, and claims under its
    own claimant, so two processes draining one address cannot both deliver a
    row (nexus-galkv.6).
  - When no live watcher holds this session's own mailbox lock, the
    UserPromptSubmit drain re-issues the arm instruction from
    `nx hook mailbox-arm`, at most once every 10 minutes; the arm name comes
    from a `ListAgents` call at arm time, because a resume changes it
    (nexus-6konb.19, nexus-6konb.20).
- The peer-messaging skill tells senders to look a peer's name up in
  `ListAgents` right before sending tuple mail, since a resume can rename a
  session (nexus-6konb.21); the `mailbox_send` change above supersedes this
  for name-addressed sends.

## [7.45.0] - 2026-09-14

Paired engine: engine-service-v0.1.118 (`REQUIRED_ENGINE_VERSION` (0, 1, 118)).
Plugin version aligned with conexus 7.45.0. This pin advance makes live the
plugin changes `PENDING_RELEASE.md` held:

- One entry point per name (nexus-cnzei.4, nexus-cnzei.6). The plugin now has
  10 agents, 44 skills and 17 commands.
  - Commands removed where the same-named skill is now the only entry point:
    `architecture`, `deep-analysis`, `substantive-critique`, `enrich-plan`,
    `upgrade`, `phase-review-gate`, `rdr-close`, `rdr-create`, `rdr-research`,
    `rdr-show`. `/conexus:<name>` still resolves, to the skill.
  - The `knowledge-tidy` command is merged into the `knowledge-tidying` skill,
    which now carries the `nx_tidy`, `store_put`, verify workflow. Use
    `/conexus:knowledge-tidying`.
  - `rdr-list` keeps its command; its skill, which only formatted the command's
    output, is deleted.
  - The stub agents `knowledge-tidier`, `plan-auditor` and `plan-enricher` are
    deleted. Call `nx_tidy`, `nx_plan_audit` and `nx_enrich_beads` directly.
  - Skills renamed: `debug` to `why-was-this-written`, `research` to
    `design-to-code-trace`, `review` to `decision-drift-review` (the verb each
    passes to `nx_answer` is unchanged); `rdr-gate`, `rdr-fix`, `rdr-accept` and
    `rdr-audit` to `rdr-gate-checklist`, `rdr-fix-checklist`,
    `rdr-accept-checklist` and `rdr-audit-checklist`. `/conexus:debug` and
    `/conexus:research` now reach only the debugger and deep-research-synthesizer
    commands, and `/conexus:review` no longer exists. `/rdr-gate`, `/rdr-fix`,
    `/rdr-accept` and `/rdr-audit` stay commands; the first three now point at
    their checklist skill for the procedure instead of carrying a second copy.
  - `agents/_shared/` moved to `resources/agent-shared/`, so its five reference
    files no longer list as dispatchable `conexus:_shared:*` agents.
  - The `test-authoring` skill moved out of the plugin; it was specific to this
    repository's test suite.
- T2 and tool guidance matches the tools (nexus-cnzei.3, nexus-x5kfm). Agents,
  skills and shared resources teach the nexus-473mx reversal: omit `ttl` on
  `memory_put` for a permanent entry, and pass a positive integer only for
  content that should expire. Every `ttl=0`, `ttl=30`, `ttl="30d"` and
  `ttl="permanent"` example is gone (`memory_put`'s `ttl` is an integer or None).
  `query` examples no longer pass a `topic` parameter it does not have; `nx_tidy`
  is described as read-only, with the T3 write a separate `store_put`; skills no
  longer tell callers to `plan_save` pipeline outcomes; `memory_list` references
  become `memory_get(title="")`.
- Hook guidance is actionable (nexus-cnzei.2, nexus-cnzei.6).
  - `subagent-start.sh` scopes SendMessage-before-idling to background
    dispatches, resolves the project with `git rev-parse --git-common-dir` so a
    worktree dispatch reads the main repo's T2 entries and Knowledge Map, drops
    the global `context_l1.txt` fallback and the machine-wide "Active Bead" line,
    and classifies agent purpose from the dispatch's `agent_type` (the harness
    never sends task text).
  - `rdr_hook.py` and `phase_review_close_requires_gate.py` configure logging
    through the new `_hook_logging.py` before importing nexus, so log lines no
    longer leak into hook stdout.
  - Deny messages from the git-write guard, the phase-review gate and pre-close
    verification no longer offer the `# routing-allow:` or
    `NX_REVIEW_GATE_OVERRIDE` escape to the gated subagent as its own move; the
    pre-close deny tells a subagent to hand the close back to its orchestrator.
- `auto-approve-nx-mcp.sh` no longer auto-approves
  `mcp__plugin_conexus_nexus__daemon_uninstall`; its `confirm=true` is a self-gate
  an agent satisfies, not a human check (nexus-cnzei.5).
- Tuple size limits in the hooks and the mailbox skill (nexus-r7xao). A new
  stdlib-only `_tuple_size_limits.py` mirrors the engine's limits (body 4096
  bytes, key, dim, pattern and subspace values 256, nonce, claimant and claim_id
  128). `tuple_ledger_project.py` and `mailbox_drain.py` check against it and
  skip an oversized field with a log line instead of sending it. The mailbox
  skill states the limits, the `TooLarge` refusal, and that longer content goes
  to T2 or T3 with a reference in the tuple.
- Checkable agent reports (nexus-cnzei.6). The orchestration skill and
  `RELAY_TEMPLATE.md` require a closing VERIFY block (`commit=`, command lines
  with `rc=`, `t2=`), and the skill says what `scripts/check_agent_verify_claims.py`
  can and cannot confirm. `tuple_ledger_project.py` fills the ledger row's
  `commit`, `t2_ref` and `verify` dims from that block; against an engine that
  refuses them as undeclared dims it retries once with the older body, so the row
  is never dropped. `expectations_census` prints a VERIFY_ABSENT_COUNT line when
  the connected engine declares the `verify` dim.
- Pipelines and routing (nexus-cnzei.6). `registry.yaml` is the one pipeline
  table; its feature and bug pipelines gain `substantive-critic` after
  `code-review-expert`, and orchestration's Quick Routing and `reference.md`
  Debug row match it. `using-nx-skills` orders create-plan before architecture.
  The tier-aware discipline checklist moved to `resources/tier-discipline.md`;
  the eight skills that each carried a copy now name the tool calls inline and
  link to it. Orchestration's build-lease paragraph keeps the principle and
  drops this repository's own scripts.
- New `peer-messaging` skill for messaging other sessions and dispatched agents
  and sharing one machine, routed from `using-nx-skills` and orchestration
  (nexus-tacsg).
- `plan-first` and `using-nx-skills` descriptions are under 260 characters, and
  `writing-nx-skills`' checklist names the keywords CI actually checks
  (nexus-cnzei.4).
- `conexus/README.md` states the current MCP tool counts (47 core, 10 catalog)
  and gains a Tuple space row for the nine `tuple_*` tools (nexus-oqh4s).

## [7.44.0] - 2026-09-13

Paired engine: engine-service-v0.1.117 (`REQUIRED_ENGINE_VERSION` (0, 1, 117)).
Plugin version aligned with conexus 7.44.0. This pin advance makes live the
plugin changes `PENDING_RELEASE.md` held:

- `conexus/hooks/hooks.json` gains a `UserPromptSubmit` block that runs
  `conexus/hooks/scripts/mailbox_drain.py` on every prompt: the consumer of record
  for RDR-205 mailbox mail (claims, acks and renders the session-id mailbox and the
  instance mailbox `nx tuple watch --instance` registered for that session), with
  the nexus-1kvk3 starvation fix and the per-session address registry (nexus-6konb.7,
  nexus-6konb.9).
- `conexus/skills/mailbox/SKILL.md`: RDR-206 renew and reply-in-ack rules
  (nexus-h61dl.11) and the push-delivery rule: arm one `Monitor` on
  `nx tuple watch`, a line is a ping to drain with `tuple_in` then ack or nack, a
  watcher from before a `/clear` stops itself (nexus-6konb.11, .10, .12).
- `conexus/hooks/scripts/auto-approve-nx-mcp.sh` auto-approves
  `mcp__plugin_conexus_nexus__tuple_renew` (nexus-h61dl.9).

## [7.43.0] - 2026-09-12

Paired engine: engine-service-v0.1.116 (`REQUIRED_ENGINE_VERSION` (0, 1, 116)).
Plugin version aligned with conexus 7.43.0. `PENDING_RELEASE.md` was empty at
this cut, so no previously-inert plugin behaviour becomes live with this pin
advance.

## [7.42.0] - 2026-09-11

Paired engine: engine-service-v0.1.115 (`REQUIRED_ENGINE_VERSION` (0, 1, 115)).
Live at this pin, from `PENDING_RELEASE.md`:

- `hooks/scripts/version_lockstep_hook.py`, `version_lockstep_action.py`
  (nexus-konsk): the SessionStart hook detects a same-version plugin-only
  ref drift with no network and dispatches the same detached action as a CLI
  version mismatch, routed to `nx upgrade`; `nx upgrade` also drift-checks
  a plugin that is behind the CLI but already the newest published one.
- `hooks/scripts/_endpoint_resolve.py` with `tuple_ledger_project.py`,
  `t2_prefix_scan.py`, `routing/_lib.py` (nexus-aginu): one shared
  stdlib-only endpoint and credential resolver; the private copies are gone.
  The `config.yml` scanner strips a trailing inline comment, and the
  `NX_SERVICE_HOST`/`PORT` leg fills a missing host from a live supervisor
  lease.
- `hooks/scripts/tuple_ledger_project.py`, `subagent-start-tuple-async.sh`
  (nexus-em75s.42): the POST uses a no-redirect, no-proxy opener and is
  bounded as a whole; a report with no `agent_id` projects nothing.
- `hooks/scripts/expectations.sh` (nexus-zn9op): the census's `nx tuple
  list` call is bounded by a wall-clock deadline, default 45 s, with a named
  `SPACE_FALLBACK` on expiry.
- `skills/mailbox/SKILL.md` (nexus-e00lh): the nonce is required for
  `mailbox/<address>` and never echoed on the read wire.
- `skills/phase-review-gate/SKILL.md` (nexus-w5gma): names the three
  phase-structure layouts the parser recognises.

## [7.41.1] - 2026-09-11

Paired engine: engine-service-v0.1.114 (unchanged from 7.41.0; `REQUIRED_ENGINE_VERSION` stays (0, 1, 114)).

### Fixed

- The agent ledger projection hook never wrote to the tuple space on any installed box: on a managed-service (cloud) install it resolved no engine endpoint, and on a local install it presented only a data-token lease that local installs never hold. The projector now resolves the endpoint the way the client does and, on a local supervisor, presents the supervisor lease's own token; a report projection tolerates a missing agent_type (nexus-0zsmg, nexus-g2lln). The plugin-only cut plugin-v7.41.0-1 carried the same fix but a same-version tag move does not refresh an installed plugin (nexus-konsk); this release moves the version so installs pick it up.
- Release gates: the fresh-install MVV and the cloud client-path gate now drive the projection hook wrappers on each install class and read the tuples back before a tag; `tests/e2e/post-publish-dispatch-check.sh` proves a real dispatch reached the ledger after publish.

## [7.41.0] - 2026-09-11

Plugin version aligned with conexus 7.41.0. Live at this pin, from
`PENDING_RELEASE.md`:

- `hooks/scripts/subagent-start.sh` (nexus-em75s.11): RDR-205 "Identity
  and addressing" -- parses `agent_id` from its own SubagentStart
  payload and adds one line to the injected `additionalContext` giving
  the agent its claimant id and mailbox address (`mailbox/<agent_id>`).
  No network I/O.
- `hooks/hooks.json` (nexus-em75s.11): two new `async: true` projection
  entries, each beside its blocking hook -- `subagent-start-tuple-async.sh`
  on `SubagentStart`, `subagent-stop-tuple-async.sh` on `SubagentStop`.
  The three blocking TSV hooks (`agent-dispatch-expect.sh`,
  `subagent-start-stamp.sh`, `subagent-stop.sh`) are untouched.
- `hooks/scripts/subagent-start-tuple-async.sh`, `hooks/scripts/subagent-stop-tuple-async.sh`
  (new; nexus-em75s.11): thin, inert-safe wrappers -- read the hook's own
  stdin payload, then background `tuple_ledger_project.py` with all
  three fds redirected to `/dev/null` before backgrounding, so the
  wrapper returns in milliseconds regardless of whether the installed
  harness honors `async: true` on this hooks.json entry.
- `hooks/scripts/tuple_ledger_project.py` (new; nexus-em75s.11): the
  async projection body. Reads the client's cached storage-service and
  data-token lease files under `~/.config/nexus/`, POSTs the ledger
  start/report tuple to `/v1/tuples/out` with stdlib
  `urllib.request` (bearer in a header, never a subprocess argv), never
  mints, and on a missing or near-expiry data-token lease scoped to the
  resolved tenant skips and appends the reason to
  `<session_id>.tuple-projection.log` beside the session's
  `.expectations` ledger.
- `hooks/scripts/auto-approve-nx-mcp.sh` (nexus-em75s.12): RDR-205 Phase
  2 review fix -- the eight tuple-space MCP tools (`tuple_out`,
  `tuple_rd`, `tuple_in`, `tuple_ack`, `tuple_nack`, `tuple_registry`,
  `tuple_list`, `tuple_stats`) were registered by `nexus.mcp.core`
  without a matching allow-list entry, so every call prompted for
  permission instead of auto-approving.
- `skills/orchestration/SKILL.md` (nexus-em75s.20): RDR-205 Phase 4 --
  one new section, "Waiting for One Agent's Report", telling the
  orchestrator to wait for a named agent's report with a parked
  `tuple_rd` on `ledger/<session_id>` (looping at the 25s cap) instead
  of polling.
- `hooks/scripts/expectations.sh` (nexus-em75s.19): RDR-205 Phase 4.1 --
  `expectations_census` gains a space-backed read path: `nx tuple list
  --prefix ledger/` enumerates ledger subspaces, reports a session's
  ledger tuples present (with an age comparison against the TSV's own
  newest row), absent-and-younger-than-the-90-day-retention as
  `SPACE_NEVER_RAN`, absent-and-older as `SPACE_OUTSIDE_WINDOW`, and
  falls back to the TSV alone with a named `SPACE_FALLBACK` reason when
  the engine is unreachable. A `nx tuple list` call that succeeds with
  zero subspaces at all is `SPACE_BLINDSPOT`, never silently read as
  every session being outside the window. Never changes the function's
  own exit code -- the space lines are additional report lines, not a
  new verdict.
- `skills/mailbox/SKILL.md` (new; nexus-em75s.24, nexus-em75s.28):
  RDR-205 Phases 5 and 6 -- the mailbox convention as rules: send by
  `tuple_out` to the agent id with a sender-minted nonce, drain by
  `tuple_in` before any hand-back, a resent message is one tuple,
  missing `from` is a SchemaViolation, dead-letter after three attempts;
  the instance-addressed form (`address_kind` instance, the ListAgents
  session name, `correlation_id` request/ack pairing, a parked `in` on
  the requester's own mailbox).
- `skills/using-nx-skills/SKILL.md` (nexus-em75s.24): RDR-205 Phase 5 --
  routing line for the new standalone `mailbox` skill.

## [7.40.0] - 2026-09-10

Plugin version aligned with conexus 7.40.0. Live at this pin, from
`PENDING_RELEASE.md`:

- `skills/rdr-gate/SKILL.md`, `commands/rdr-gate.md`, `skills/rdr-fix/SKILL.md`,
  `commands/rdr-fix.md`, `skills/rdr-accept/SKILL.md`, `commands/rdr-accept.md`
  (nexus-dxksa): the fix check is three independent dispatches of one
  brief; a defect counts only when at least two raise it at the same
  site, with the majority class; every row carries a Class and only a
  counted BLOCKS-PLANNING defect fails; a failed check is fixed once and
  checked once more, then its counted defects are residuals for accept.
  Replaces "any FAIL: fix, re-run" in every placement.
- `skills/rdr-gate/SKILL.md`, `commands/rdr-gate.md`, `skills/rdr-accept/SKILL.md`,
  `commands/rdr-accept.md` (nexus-yjf5l.11, .12, .13 and their follow-on
  review): Layer 0 sweeps only the last two rounds' findings and retires
  one absent from both; a gate round appends one Revision History line;
  the `prior:` field names each round's own critique record id; accept
  records one disposition line naming each residual's sha or bead.

## [7.39.0] - 2026-09-10

Plugin version aligned with conexus 7.39.0. Live at this pin, from
`PENDING_RELEASE.md`:

- `hooks/hooks.json`: nexus-xn84f — SessionStart runs `nx self gc` (third,
  after the upgrade and the preflight) so a generation a long-lived session
  held at install time is reaped once that session ends; a box without the
  verb or the layout is silent.
- `skills/rdr-gate/SKILL.md`, `commands/rdr-gate.md`, `skills/rdr-fix/SKILL.md`,
  `commands/rdr-fix.md`, `skills/rdr-accept/SKILL.md`, `commands/rdr-accept.md`,
  `agents/substantive-critic.md` (nexus-yjf5l.1, .2, .3, .5, .7, .8, .14,
  .17): gate findings carry a class (BLOCKS-PLANNING or
  DISCOVER-AT-IMPLEMENTATION) that governs disposition; from round 3 the
  fix closes only ship-blockers and the rest are residuals dispositioned at
  accept (a DISCOVER-AT-IMPLEMENTATION residual by a bead against its
  phase, a BLOCKS-PLANNING one by an explicit author disposition); a
  residual dispositioned by an RDR edit carries a fix check; a recorded
  residual is exempt from the survivor sweep; residuals carry forward
  across rounds; the fix check lists every other occurrence of a changed
  identifier, names what constrains what, names a pair once, and runs
  serially before Layer 1 and Layer 3.

## [7.38.0] - 2026-09-09

Plugin version aligned with conexus 7.38.0. Live at this pin, from
`PENDING_RELEASE.md`:

- `skills/using-nx-skills/SKILL.md` and `skills/knowledge-tidying/SKILL.md`:
  the T2 ttl convention (`ttl=None` for records of record; the 30-day
  default for session findings; omitting `ttl` never means permanent) and
  its row in Common Mistakes (nexus-um2h1).

## [7.37.0] - 2026-09-08

Plugin version aligned with conexus 7.37.0; the pin returns to the client
form from plugin-v7.36.1-1, which shipped the hook-runner fix early.

- `_run_python_hook.sh` prefers `NX_HOOK_PYTHON`, then an active venv whose
  editable `nexus` is this checkout's, then the installed generation's
  python, before the named python3.13/3.12 probes; `rdr_hook.py` names a
  resolution failure on its verdict line and in `<config>/rdr_hook.log`
  (nexus-4ti7e; first live at plugin-v7.36.1-1).
- `skills/nexus/reference.md`: the `store_put` parameter table says
  `collection` is required and names the refused placeholders (nexus-0fw11;
  held back from the plugin cut because its bead also changed wheel code).

## [7.36.1] - 2026-09-08

Plugin version aligned with conexus 7.36.1. Everything below waited in
`PENDING_RELEASE.md` since 7.36.0 and is live at this pin.

- `pre_close_verification_hook.sh`: the close command is tokenized
  quote-aware before it is split on operators, so a `;` or `do` inside a
  quoted `--reason` no longer harvests prose ids (a session name, a peer's
  bead) as close targets; with an unbalanced quote the flag value is
  blanked before the raw-scan fallback (nexus-fv65m).
- `rdr_hook.py` (SessionStart): collection existence is asked of the T3
  client, not substring-matched against `nx collection list`; a resolution
  failure is logged instead of swallowed; the T3 call has a 4 s deadline
  inside the hook's 10 s cap; the summary counts every document the
  indexer walks beside the RDR count (nexus-owna8). The text names
  `nx index repo <root>` alone; `nx catalog setup` is retired.
- Every example that said `collection="knowledge"` now names a subject
  (`collection="<subject>"`) across 27 skills, agents, commands and the
  reference, with the subject rule and a Common Mistakes row in
  `using-nx-skills` (nexus-fjc8v): the placeholder had minted
  `knowledge__knowledge__<model>__v1` with 1464 live chunks.

## [7.36.0] - 2026-09-07

- `rdr-gate` skill and command: the outcome is computed by
  `nx rdr preamble rdr-verdict`, never by hand (nexus-yxo2l); Layer 0 fires
  after PASSED gates too and sweeps the critic's `Sites:` list, a
  diff-scoped Fix check layer runs before Layer 1, and Gate Aggregation
  blocks on any Critical in rounds 1-2 and on `ship_blockers` only from
  round 3, recording the rest as residuals (nexus-g7zgw); the gate record
  gains `ship_blockers:`, `fix_check:`, `residuals:`, `prior:`.
- `rdr-research` skill: pre-edit capture for gate fixes — a research entry
  written before the edit, quote or "inferred, not read" per clause, a
  census for universals; a T3 file:line hit is a lead, re-read from the
  tree before it is cited or quoted (nexus-g7zgw.5).
- `rdr_hook.py` (SessionStart): names `nx index repo <root>` alone now that
  `nx catalog setup` is retired everywhere (nexus-owna8, the hook's false
  NOT-indexed verdict); also names any draft RDR whose file moved past its
  gated commit and points at `/conexus:rdr-fix` (nexus-zbdm0).
- `rdr-accept` skill: residuals in the gate record must be dispositioned
  (commit sha or bead id) before accept; a `fix_check:` sha that differs
  from `commit:` blocks accept (nexus-g7zgw.2).
- `substantive-critic` agent: the canonical Issue format carries a
  `Sites:` line (nexus-g7zgw.4).
- New `rdr-fix` command and skill: the fix step's own surface, wired to
  `nx rdr preamble rdr-fix` (nexus-zbdm0); `rdr-gate`'s Fixing findings
  section points at it.
- `using-nx-skills` skill: `rdr-fix` in the lifecycle line; two Red Flags
  rows for the filing-as-deferral and one-more-pass pathologies (Sam,
  2026-09-07).
- `code-review` skill, `orchestration` skill, `strategic-planner` agent:
  round numbers cite the new `review-rounds.toml` table instead of a
  hardcoded literal (nexus-dv7gw).

## [7.35.0] - 2026-09-07

Plugin version aligned with conexus 7.35.0. No plugin-side changes.

## [7.34.1] - 2026-09-07

- `rdr-gate` command and skill: a Layer 0 re-gate survivor sweep driven by
  the new `nx rdr preamble rdr-gate` Re-gate block; the critique is stored
  in T2 as `{id}-gate-critique-{date}` before the gate result, and the
  result carries `critique:` and `commit:` (nexus-7vdf9).
- `resources/rdr/TEMPLATE.md`: Technical Design guidance to state each
  measured value once and to derive sets at run time rather than list them
  (nexus-7vdf9).

## [7.34.0] - 2026-09-06

- Plugin version aligned with conexus 7.34.0. No plugin-side changes.

## [7.33.0] - 2026-09-06

- Plugin version aligned with conexus 7.33.0.
- conexus: `agents/developer.md`'s Beads Integration section no longer tells
  the agent to close beads or commit the beads file, matching its Completion
  Protocol (nexus-yhcxi); `worktree-developer` inherits it at the next
  `nx agents install`.
- conexus: `hooks/scripts/routing/_lib.py` drops the dead JSONL append and
  rotation machinery; `log_routing_event` writes only to the engine's
  `routing_events` table, as it has since 7.32.0 (nexus-gjv9b PART 3).

## [7.32.0] - 2026-09-05

- Plugin version aligned with conexus 7.32.0.
- sn: Serena write tools are denied inside linked git worktrees and worktree
  agents get a native-LSP section (nexus-ftpk3).
- conexus: the routing hook writes routing events to the engine (lease-file
  discovery, cause-metered drops, 404 while the engine is behind is benign)
  (nexus-gjv9b); agent-dispatch-expect.sh reports every dropped write on
  stderr (nexus-mqnkt); rdr-research add step shells out (nexus-zu1q0).

## [7.31.0] - 2026-09-05

Advancing `source.ref` to `v7.31.0` is what makes the change below live; it
was merged on `develop` after the v7.30.0 tag and inert in every session
until now.

- `hooks/scripts/rdr_hook.py` (nexus-3o4lt): the SessionStart RDR summary
  recommends `nx index repo <root>` rather than `nx index rdr <root>`, so
  RDRs register under the repository owner instead of a curator row.

## [7.30.0] - 2026-09-04

Plugin version aligned with conexus 7.30.0. No plugin-side changes.

## [7.29.0] - 2026-09-04

Plugin version aligned with conexus 7.29.0. Skills `using-nx-skills` and
`orchestration` reworded in plain register (nexus-ht9m5); no behavioural change.

## [7.28.0] - 2026-09-03

Plugin version aligned with conexus 7.28.0. No plugin-side changes.

## [Unreleased]

## [7.29.1] - 2026-09-04

Advancing `source.ref` to `v7.29.1` is what makes the sn plugin change below
live; it was merged on `develop` after the v7.29.0 tag and inert in every
running session until this tag.

- sn plugin (nexus-jbt5x): Serena and Context7 pinned in `sn/.mcp.json`; the
  auto-approve list is generated from the pinned Serena's tool set the way its
  registry discovers tools (22 live tools had been prompting, 4 listed ones no
  longer exist; `remove_project` and `open_dashboard` are refused by a deny set); the injected
  Serena section matches that set per backend; both sections inject for every
  subagent; the unregistered grep-to-Serena routing hook and its vendored
  framework are deleted.

## [7.27.0] - 2026-09-02

Advancing `source.ref` to `v7.27.0` is what makes the eight plugin changes
below live; they were merged on `develop` and inert in every running session
until this tag.

- `rdr_hook.py` (nexus-e19sa): the SessionStart RDR summary prints for the
  first time. Its file filter (`re.match(r"\d+", p.stem)`) matched zero of
  this repo's `rdr-NNN-*.md` files, so the hook exited before any logic on
  every session since it was written; the filter now accepts `rdr-NNN-*`,
  `rdrNNN-*` and `NNN-*` stems. The file↔T2 status **reconciler** is deleted
  rather than switched on — a never-watched two-way writer would have
  resolved nine known file/T2 disagreements by a ranking rule nobody had
  seen run. `nx rdr preamble rdr-audit` now prints a `DRIFT:` line per
  disagreement instead of reconciling anything.
- `commands/rdr-audit.md` (nexus-j9z30.8): documents the `nx rdr preamble
  rdr-audit` closed-vocabulary scan — `FINDING:` lines for on-disk statuses
  outside the packaged `rdr-lifecycle` table's domain, `kind: companion`
  files skipped and counted separately, and a separately-labelled T2 status
  census that is never merged into the file findings.
- `skills/rdr-close/SKILL.md` (nexus-j9z30.4): the Reverted-or-Abandoned flow
  runs `nx rdr set-status NNN abandoned` (`reverted` is retired from the
  status domain); the "reverted" reason is recorded in T2 / the post-mortem
  only. The Superseded flow writes `superseded_by` into the old RDR's
  frontmatter *before* calling `set-status ... superseded`, matching the
  table's `successor` guard.
- `plans/builtin/document-discovery.yml`, `plans/builtin/corpus-coverage-check.yml`
  (nexus-rl59s): `default_bindings.corpus` widened from `knowledge` to
  `knowledge,code,docs,rdr` so the single-step reroute reaches `rdr__`.
- `skills/query/SKILL.md`, `skills/using-nx-skills/SKILL.md`
  (nexus-4e75w.4): describe `nx_answer`'s two possible return shapes now that
  continuation mode exists — a composed answer, or a reduction instruction
  the calling session executes in-context. No routing change.
- `hooks/scripts/auto-approve-nx-mcp.sh` (nexus-4e75w.5): adds
  `nx_answer_report` to the auto-approve list, so the completion-report tool
  does not prompt on every call while every sibling `nx_*` tool
  auto-approves.

## [7.26.0] - 2026-08-31

- Plugin version aligned with conexus 7.26.0. No plugin-side changes
  (zero commits under `conexus/`, `sn/`, or `.claude-plugin/` since
  v7.25.0).

## [7.25.0] - 2026-08-31

- `pre_close_verification_hook.sh` (nexus-fgekf): the bead-close review
  gate's T2 memory leg is retired — T1-only coverage. T1 reachable-and-empty
  denies the close; T1 unreachable is a loud allow with
  `verification=unverified` (the deliberately widened corner is named in the
  hook header and pinned by test). This pin advance makes it live; T2
  markers no longer satisfy the gate.

## [7.24.1] - 2026-08-30

Plugin version aligned with conexus 7.24.1. The `plugin-v7.24.0-1` cut's
content (the SessionStart T2-summary data-token fix, nexus-znvjd) is
included in this tag; both plugin pins return to the client form
(`v7.24.1`). No further plugin-side changes.

## [7.24.0] - 2026-08-30

Plugin version aligned with conexus 7.24.0. No plugin-side changes.

## [7.23.0] - 2026-08-29

### Fixed

- **RDR-184 ledger audits re-keyed for the CC 2.1.251 SubagentStart payload
  (nexus-houpu).** A named background teammate now arrives with an opaque
  `a<hex>` `agent_id` and `agent_type` == its `subagent_type`; the
  `a<name>-<hash>` morphology `expectations_undeclared` and
  `expectations_census` keyed on is gone from the wire. Both audits now pair
  every START by (agent_type, N-of-type EXPECT credit, dispatch_id) and name
  a START with no EXPECT row of its type as UNDECLARED instead of skipping
  it; one blind-spot rule on both surfaces (rc=1 only when EXPECT rows exist
  and zero STARTs were walked; the census is the report and never exits 2).
  `conexus/hooks/scripts/expectations.sh`; the orchestration skill's retro
  step and `/conexus:continuation`'s Gap-1 item state the new contract.

## [7.22.0] - 2026-08-28

### Fixed

- **The MCP auto-approvers now work under `defaultMode: auto` (nexus-qs1g6).**
  Both plugins' approvers (nexus tools, and Serena + Context7 in the `sn`
  plugin) were registered only on `PermissionRequest`, which auto mode's
  classifier never consults — so a directive-mandated tool could be
  classifier-denied with the approver installed. The same scripts, with the
  same explicit allowlists, are now also registered on `PreToolUse`, emitting
  `permissionDecision: allow`, which lands before the classifier. Confirmed
  live by cc-validation scenario 28: allow ran the tool, deny blocked it, with
  no `permissions.allow` rule present.

## [7.21.0] - 2026-08-28

Plugin version aligned with conexus 7.21.0. No plugin-side changes.

## [7.20.0] - 2026-08-28

Plugin version aligned with conexus 7.20.0. This release DOES carry plugin-
surface changes: three ledger entries that were merged but inert become live as
the pin advances. Both are guards against a subagent's own output being mistaken
for evidence about itself.

- **A subagent's failed write is no longer visible only in prose
  (nexus-piqm5).** A dispatched agent's T1/T2/T3 write could fail for its entire
  session with the only signal being whether the agent happened to narrate it.
  On 2026-08-25 two reviewers produced six findings including two critical and
  had every persistence call fail on a 401; the findings survived solely because
  both volunteered the outage. The SubagentStop hook now reads the finished
  agent's own transcript, correlates each storage write to its result, and
  stamps an `UNLANDEDWRITE` row when one came back an error — blocking once, for
  agents already inside the owes-report allowlist, in the
  reported-but-writes-failed case. It reads the TRANSCRIPT rather than the
  tier_writes ledger deliberately: the ledger read goes through the service, so
  when persistence is broken that read fails too and "no rows" is
  indistinguishable from "wrote nothing". The transcript is a local file,
  readable exactly when the store is not.
- **A review marker must name the whole reviewer set (nexus-e3mak).** The close
  gate matched on the literal string `review-completed` plus a bead id, so any
  entry carrying both was coverage — including one written by a reviewer that is
  half of the review being gated. On 2026-08-26 a dispatched code-review-expert
  finished reviewer 1 of 2 and left a handoff note for its sibling; the close
  would have passed with the substantive-critic never dispatched, on a gate
  whose own text says the critic is never optional. A marker now counts only
  when it names both required reviewers, and the remedy the hook prints teaches
  that form.
- **The code-review skill stopped teaching the opposite (nexus-e3mak).** It
  still instructed the reviewer to write the gate's marker — contradicting the
  three agent definitions that already forbid exactly that. The session that
  owns the gate writes the marker, once, after every reviewer has run.

Neither guard makes its gate unforgeable, and the release notes say so rather
than implying otherwise: a reviewer can still name both reviewers, and the
unlanded-write scan cannot see a store that returns success while landing
nothing. Both raise the bar on the failure that was actually observed.

## [7.19.0] - 2026-08-27

Plugin version aligned with conexus 7.19.0. This release DOES carry plugin-
surface changes: ten ledger entries that were merged but inert become live as
the pin advances.

- **Version-lockstep hook rewired for the generation layout (nexus-utpuw.15).**
  Gate 1 accepts a generation layout or a legacy uv receipt; gate 3 runs
  `nx self install` on a generation box and `uv tool upgrade conexus` on a
  uv-tool one. `hooks.json`'s failure message no longer names only the uv verb.
- **Reviewer agents gain three defect classes that survive a green gate
  (nexus-csrto).** A statistic that can exceed its own maximum; a quantity
  obtained by subtracting an assumed constant; an assumption stated in prose
  that nothing enforces. `test-validator` gains a section on tests that measure
  rather than assert. `substantive-critic` puts the premise check first.
- **The `review-completed` marker is reserved to the session that owns the gate
  (nexus-e3mak)** -- no reviewer agent may write the token for a gate it is
  only one half of.
- **Parallel dispatch that mutates needs a mutex (nexus-utpuw.25).** A fan-out
  that changes a shared tree gets a lock at dispatch time, and a mutating agent
  treats an unexpectedly dirty tree as a collision, not a finding.

## [7.18.0] - 2026-08-24

Plugin version aligned with conexus 7.18.0. No plugin-surface changes this
release; the enrich and test-harness work is all client-side. The pin advance
carries the version only, so `conexus/PENDING_RELEASE.md` is empty at this pin.

## [7.17.0] - 2026-08-24

Plugin version aligned with conexus 7.17.0. No plugin-surface changes this
release; the catalog and aspect-worker work is all client-side. The pin
advance carries the version only, so `conexus/PENDING_RELEASE.md` is empty at
this pin.

## [7.16.3] - 2026-08-24

Plugin version aligned with conexus 7.16.3. No plugin-surface changes this
release; the fixes are all client-side. The pin advance carries the version
only, so `conexus/PENDING_RELEASE.md` is empty at this pin.

## [7.16.2] - 2026-08-23

Plugin version aligned with conexus 7.16.2. The pin advance makes three
plugin-surface changes live in installed sessions.

- **`using-nx-skills` no longer opens with a `MUST` imperative.** The
  instruction was already maximal -- "You MUST", "a hard rule, not a hint",
  "skipping a matching skill is a defect" -- and measured 1-in-6 compliance
  across six sandboxed runs, with three runs making zero `Skill` calls. Writing
  it harder is the one remedy known to have failed, so the lead is now
  situational: skills carry accumulated practice, and invoking one is usually
  cheaper than re-deriving the approach. "Starting any turn" is also gone from
  the trigger list -- a trigger that fires always is not a trigger.
  (`nexus-bc292`)
- **`/conexus:rdr-create` scans the prior-art corpus BEFORE drafting.** It ran
  the scan after, which is when it can no longer change what you write. The
  scan also moved into the RDR template itself, where the finalization gate can
  see whether it happened. (`nexus-bc292`)

Nothing else in the plugin surface changed this release; the ledger
(`conexus/PENDING_RELEASE.md`) is empty at this pin.

## [7.16.1] - 2026-08-23

Plugin version aligned with conexus 7.16.1. The pin advance makes two
plugin-surface fixes live in installed sessions.

- **The nine not-triggered eval graders can now observe what they grade.**
  Every negative and disambiguation case (`n01`-`n05`, `p07`-`p10`) was
  `type: llm` with criteria beginning "Fail if the transcript contains a
  Skill tool call". An `llm` grader cannot see tool calls: its `focus`
  field defaults to `last_message`, so the judge receives only the final
  assistant text. All nine now use `tool_used` with `max: 0` -- the
  negation primitive the corpus README said did not exist, read here from
  the runner's own schema rather than guessed. Proven in the corpus's
  first real run: an `llm` grader voted FAIL three times out of three on a
  trace where a `tool_used max: 0` counter on that same trace reported the
  skill was never invoked (`nexus-7zup9`).
- **The README's own open questions corrected**, since one of them is what
  produced the defect above, plus the measured per-run cost it asked the
  first runner to record (~$0.75 per case-run; the DEFAULT flags are 90
  case-runs, not 15).

Not fixed, and stated so the gap is not mistaken for coverage: `p07` and
`p08` cannot pass regardless of grader type, because the eval sandbox runs
in a temporary HOME and never loads the repo-local `release` /
`engine-release` skills. Whether those belong in a plugin-shipped suite is
an open scope decision. Nothing in CI invokes `claude plugin eval` either,
so the corpus remains inert as a behavioural gate; the frontmatter lint
that does run only checks that the YAML parses.

## [7.16.0] - 2026-08-22

The pin advance activates everything accumulated in PENDING_RELEASE.md
since v7.15.0:

- Plan-audit termination guidance (nexus-ll7zm) on four surfaces:
  `agents/strategic-planner.md` (round counting, effort budget, the
  three verdicts, evaluate-the-loop-after-round-2),
  `skills/plan-validation/SKILL.md`, `commands/plan-audit.md`, and a
  pointer in `agents/architect-planner.md`. The wheel half
  (`nx_plan_audit` enforcement) ships in the same release, closing the
  split delivery.
- `hooks/scripts/expectations.sh`: new `expectations_reconcile`
  function (ledger vs the harness's `background_tasks` ground truth;
  STRANDED and UNDECLARED_TASK classes, rc=4), and
  `hooks/scripts/stop_verification_hook.sh` wires it into the Stop
  hook WARN-only, gated on `NX_ORCH_STOP_GUARD`.
- `conexus/evals/` (NEW): the first `claude plugin eval` corpus for the
  skill-triggering surface (15 cases), authored pending early-access
  enablement.

## [7.15.0] - 2026-08-22

Plugin version aligned with conexus 7.15.0. The pin advance activates
everything accumulated in PENDING_RELEASE.md since v7.14.0.

- **Three plan-meta skills are retired**: `plan-author`, `plan-inspect` and
  `plan-promote`, along with their four builtin templates and
  `traverse-then-generate.yml`. They dispatched a `plan_match` MCP tool that
  has never existed, so no invocation ever succeeded -- but they were not
  inert: their templates absorbed any question containing the word "plan"
  and outranked the plan the caller actually wanted. What they described is
  `nx plan list` / `nx plan show` / `nx plan hygiene`, which work. Existing
  installs drop the rows on the next `nx plan reseed` or `nx upgrade`
  (nexus-77cct).
- **The push-time review-coverage gate is deleted.** One true positive in
  its lifetime, against denying correct pushes, and roughly 1.2M tokens
  went into diagnosing and repairing it on its final day alone. `develop`
  is already PR-gated to `main` with required checks, so unreviewed code
  ships to nobody. Push-to-main protection remains, as user-level policy
  rather than plugin behaviour.
- **RDR-184 ledgers are archived before the 7-day sweep reaps them.**
  `expectations_archive` runs immediately before `expectations_sweep`,
  riding the existing sweep site so the ordering holds by construction.
- **A prose register for the RDR lifecycle**, wired into every stage
  surface (nexus-3fab5).
- **`developer.md`'s sequential-thinking directive is re-anchored to the
  edit**, with three escape hatches removed -- the qualifiers measured to
  zero calls in a full session.
- **The auto-approve list no longer grants two deleted MCP tools.** No test
  could have caught this: the permission test asserts registered-tools is a
  subset of the allow-list, one direction only, so a stale entry naming a
  nonexistent tool was undetectable by construction.
- **The routing log resolves `NEXUS_CONFIG_DIR`** instead of hardcoding
  `Path.home()`, in both the conexus and sn copies.

## [7.14.0] - 2026-08-21

Plugin version aligned with conexus 7.14.0. Pin advance activates the
entries accumulated in PENDING_RELEASE.md since v7.13.0: the subagent
git-write guard's structure-agnostic, fail-closed rewrite covering
multi-line, heredoc, continuation, command-substitution, and spliced-
expansion command shapes (nine review rounds; a reviewer subagent had
wiped uncommitted production files via a `git checkout --` placed on a
later line of a multi-line command after a heredoc, which the prior
structural parser missed) plus `git switch` added to the destructive-verb
set (nexus-3c92m); the routing-log fallback path resolved at call time
instead of import time in both plugin copies (conexus and sn `_lib.py`),
so a hook subprocess honors `NX_ROUTING_LOG_PATH`/`HOME` as they are when
the hook runs (nexus-pfuns); and the composition-probe, cli-controller,
and orchestration skill text updated to name `scripts/mvnw-leased.sh` (the
single-builder lease that prevents two concurrent Maven builds from
corrupting `service/target`) in place of a bare `mvn test` (nexus-c00dw).

## [7.13.0] - 2026-08-20

Plugin version aligned with conexus 7.13.0. Pin advance activates the entries
accumulated in PENDING_RELEASE.md since v7.12.0: the using-nx-skills
imperative-first pointer (nexus-h33x8.5), the trimmed session-start hook +
t2_prefix_scan render caps, and routing-log rotation in both plugin copies
(nexus-h33x8.3 rotation pass, conexus + sn `_lib.py`).

## [7.12.0] - 2026-08-19

Plugin version aligned with conexus 7.12.0. Advancing `source.ref` to
`v7.12.0` makes live in installed sessions: the `nx_answer` mandate narrowed
to reduce-from-many-documents shapes with its measured cost (p50 80s), across
`using-nx-skills`, the subagent preflight (`subagent-start.sh`, new
`NX_ANSWER` heredoc), all ten agent pre-flights and the entry-point skills
(query/analyze/research/document/review/debug/plan-first, nexus/SKILL.md +
reference.md, incl. the stale "120s" operator timeout corrected to
300s/600s); sequential-thinking guidance made unconditional ("before every
decision", the scoped wording measured to zero top-level calls); two new
builtin plans (`document-discovery`, `corpus-coverage-check`).

## [7.11.0] - 2026-08-19

Plugin version aligned with conexus 7.11.0. Advancing `source.ref` to
`v7.11.0` makes the previously-pending guard fixes live in installed
sessions: the nexus-2e874 quoting-bypass repairs across the routing guards
(`git_add_all_redirects_to_explicit_paths`,
`subagent_git_write_requires_orchestrator`, `pre_close_verification_hook`)
and their shared `degraded_token_variants()` helper plus its vendored `sn`
copy, and the nexus-ayfxh rdr-audit skill correction (bead sweeps must query
both case forms of RDR tokens and never bare numbers).

## [7.10.0] - 2026-08-18

### Fixed

- **launchd unit no longer sets `ProcessType=Background`** (nexus-rlp0v):
  background QoS confined the engine's ONNX inference to E-cores — a
  measured 15x embedding slowdown on Apple Silicon local installs.
  Existing installs converge via the post-upgrade note,
  `nx daemon restart-stale`, or the new `nx doctor` drift check.
- Reviewer routing: both reviewers (code-review-expert AND
  substantive-critic) route unconditionally in every routing surface —
  the "critic only if critical" wording is gone (nexus-0yeer).
- Guard-evidence hook cluster (nexus-cr4lp, nexus-iwlq4): shell-redirection
  tokens no longer parse as phantom refspecs; inline
  `NX_REVIEW_GATE_OVERRIDE=1` is honored and audited; `--reason`/`--notes`
  option values are never harvested as close targets; a T2 marker whose
  bead id lives only in its title satisfies coverage.

### Changed

- Personal git policy (push-to-main denial, wildcard-add redirect) moved
  out of the plugin to a user-level hook; the plugin hook enforces only
  the review-coverage gate (nexus-ww9fw).

## [7.9.0] - 2026-08-17

### The Prompt Ratchet (nexus-haf6p) — review-flow changes, live with this pin

Synthesized from Anthropic's Opus 5 prompting guidance, adversarially
brainstormed, and hypothesis-tested against ten days of transcript history
before adoption (T2 nexus/prompt-ratchet-history-test-2026-08-17).

- **Bounded review gate**: the relay states a one-line acceptance bar before
  any reviewer runs (never "no criticals"); round 1 reviews in full; round 2
  is a Confirmation Pass over named findings; a ship-blocking defect
  introduced by the fix itself may receive exactly one orchestrator-authorized
  extension pass (`ext=fix-introduced`); round 3+ requires the human to ask by
  name, recorded in `review-round` scratch markers. Test-only fixes are exempt
  UNLESS they weaken or remove an assertion. The recall counter-metric ships
  with the bound: findings-per-round must rise while rounds fall.
- **Ship-blocker axis**: findings carry `Ship-blocker: yes|no`; the critic's
  verdict block gains `ship_blockers: N` (additive; outcome enum, mapping
  rule, and section skeleton unchanged). `not-justified` with
  `ship_blockers: 0` is a valid, shippable result. Reviewers report
  everything evidenced; triage is the orchestrator's, upward-only override.
- **De-compounded chains**: the unconditional "dispatch code-review-expert +
  substantive-critic + test-validator" blocks are gone from developer.md /
  code-review-expert.md (+ the development skill); one conditional-escalation
  rule lives in CONTEXT_PROTOCOL. Ten days of transcripts showed the
  boilerplate never once triggered a dispatch — gating is (and remains)
  the caller's standing policy, mechanically enforced by the push guard.
- **Two-sided scope clause** (CONTEXT_PROTOCOL § Scope): goal-met is a stop;
  a blast radius exploding mid-flight (>~20 tests broken, a repair fleet
  forming) is a stop-and-surface; narrowing without a DEVIATION line remains
  a defect.
- **Delegation split** (orchestration skill): restraint for lookup/exploratory
  dispatch; explicit license for the two-reviewer gate and independent fork
  fleets; more than 3 concurrent agents on one bead is a stop-and-surface.
- **Deliverable-length calibration**: structural contracts exempt; prose
  carries verdict, file:line findings, evidence chain, what was not checked.
  Reviewers falsify tests themselves (FALSIFIED/NOT FALSIFIED).

Defended core untouched: both-reviewers-always, the critic's parsed output
contract, adversarial first-pass briefing, the falsifiability rubric, the
standing dispatch authorization.

## [7.8.0] - 2026-08-17

- T2 context injection (SessionStart/SubagentStart) repointed from the dead
  SQLite `memory.db` to the engine's T2 HTTP endpoints, with a loud two-arm
  freshness assert (unreachable / stale), per-namespace isolation, a
  5-namespace cap and an 8s scan budget. The frozen-injection era ends with
  this pin advance.
- MCP `store_put` gains `agent`/`session` attribution; agent and skill
  guidance passes `agent="<role>"` so contradiction detection can fire on
  MCP-written content.

## [7.7.0] - 2026-08-14

Plugin version aligned with conexus 7.7.0. One plugin-side change goes live
with this pin advance (it was merged 2026-08-12 and inert until now, per the
PENDING_RELEASE ledger):

- `hooks/scripts/stop_failure_hook.py` no longer writes a `bd remember` entry
  per StopFailure event (nexus-0dj7e: per-event keys accumulated unboundedly
  and `bd prime` injected them into every session). The hook now swallows the
  event with debug tracing only. Any keys reaccumulated while 7.6.x was
  installed can be cleaned with `bd forget`.

## [7.6.1] - 2026-08-11

Plugin version aligned with conexus 7.6.1. No plugin-side changes.

The conexus release it ships alongside fixes a data-loss defect that affected
this plugin's own workflow: a `claude -p` operator dispatch could cause a child
process's session cleanup to delete the parent session's entire T1 scratch
scope. Any agent using `nx scratch` as working memory in a session that also
called `operator_*` or `nx_answer` could lose it mid-run, with no error. See the
root changelog for detail.

## [7.6.0] - 2026-08-11

### Changed
- **Regression tests must be FALSIFIED, not merely read.** Two agents gain a
  mandatory output obligation:
  - `test-validator` emits one line per regression test — `FALSIFIED: <test>
    — reverted <change>, failed with <error>` or `NOT FALSIFIED: <test> —
    <why>` — obtained by breaking the PRODUCTION code, never by editing the
    test. `NOT FALSIFIED` is an acceptable answer; emitting neither is not,
    since that reports a test as verified when it was only read. When the
    change under test IS a gate, the obligation extends to its denominator:
    a gate that scanned zero items passes silently.
  - `code-review-expert` rates each added or modified test CAN FAIL /
    CANNOT FAIL with the concrete production edit that would turn it red, and
    names the doubtful ones. It does not run the falsification itself.

  Both name the four shapes that have shipped past green suites: a test
  double accepting a call production rejects, a fixture encoding a value the
  real producer cannot emit, an assertion on the absence of a negative
  signal, and a gate whose failure path returns success.

  Earned 2026-08-10, in one session, by three defects that had each already
  survived being read and judged sound: `nx index pdf --force` silently
  skipping T3 cleanup for ~2 months behind a bare `MagicMock`; a `/clear` T1
  handoff that had NEVER fired, covered by tests patching a process table
  with a `comm` value the kernel cannot report; and an RDR phase gate written
  against a doctor check that returns `ok=True` when the engine is
  unreachable. All three were caught by the same physical act — break it,
  watch the detector — and none by reading.

## [7.5.0] - 2026-08-09

### Activated by this pin advance (from PENDING_RELEASE.md)
- **SessionStart guidance moves off the plugin-release cadence**
  (nexus-h33x8.4): the `cat` of the `using-nx-skills` skill file (under the plugin root)
  entry in `hooks.json` is removed; the same guidance imperative is now
  emitted by `nx hook session-start` (the CLI wheel), so future edits to
  the guidance text ship on the PyPI/reinstall cadence instead of waiting
  for the next plugin release. A machine on a wheel that predates this
  change self-heals within about one session via the existing
  `nx upgrade --auto` + lockstep hook. `writing-nx-skills/SKILL.md` gets
  the matching doc update explaining the split.
- **Lockstep auto-upgrade swaps are now logged, not silent**
  (nexus-otnvr item 4): every `uv tool upgrade` attempt the detached
  version-lockstep hook makes writes an always-on
  `lockstep_upgrade_started`/`lockstep_upgrade_result` line to
  `~/.config/nexus/lockstep.log`, closing the blind spot where a venv
  swap racing an MCP server boot left no trace.
- **Worktree-dispatched agents get a mandatory preflight step**
  (nexus-5kwkf): a new `Preflight` row in the injected Orchestration table
  tells every `isolation:worktree` dispatch to run
  `scripts/agent-worktree-preflight.sh` as its first action and stop on
  any `PREFLIGHT_FAIL` — closes the gap where a fresh worktree could be
  silently stale relative to `develop` (the harness cuts worktrees from
  the default branch's tip, not the dispatching session's own branch).
- **Owes-report credit accounting is now correct under contention**
  (nexus-7z7rj, nexus-plycy, nexus-ols6a): the SubagentStop guard that
  blocks a background agent from stopping without reporting could spend
  the same unit of credit twice under load. Two earlier rounds hardened
  the critical section; the actual defect was in the stale-lock reap that
  runs *before* the lock is taken — `[[ -d ]]`, `find`, `rmdir` are three
  steps, and the lock can be released and legitimately re-acquired
  between them, so the `rmdir` deleted a live holder's lock and let two
  racers in. Safely stealing a name-based lock needs an atomic
  compare-and-delete that POSIX does not offer, so this was never a
  tuning problem. Credit is now claimed by creating a slot symlink, which
  `symlink(2)` makes atomic (`EEXIST`), so the ceiling holds even with no
  mutual exclusion at all. Why it mattered: a spurious credit spend is a
  debit against a shared per-type pool, so it silently absorbed the
  credit of the *next* background agent of that type, which then stopped
  unblocked with no record — work completed and its report never
  delivered. A hook killed between claiming a slot and recording it now
  blocks the next agent with a disclosed `credit-slot-orphan` cause
  instead of waving it through; that kill is routine rather than rare,
  since the SubagentStop hook has a 10-second timeout while the lock
  budget runs longer. Scope, stated precisely: the over-count is closed
  at the source; the orphaned slot itself is disclosed but not yet
  reclaimed (deliberately — a bounded-age reclaim is the same
  check-then-act shape that caused the original bug), and the identical
  reap pattern remains in `agent-dispatch-expect.sh`, where its direction
  is a surplus credit that over-blocks rather than misses (nexus-ma5tg).

## [7.4.0] - 2026-08-08

### Activated by this pin advance (from PENDING_RELEASE.md)
- **Push guard is repo-scoped** (nexus-vscgz, nexus-w3apo): the
  push-to-main deny (nexus-vduer) and the review-coverage gate
  (nexus-4av2n) now apply only in the nexus repo (origin URL basename
  `nexus` OR the conexus plugin marker at toplevel — a true OR, so a nexus
  checkout with a renamed origin keeps its guard) and no-op everywhere
  else — the guard no longer blocks `git push origin master` in unrelated
  repos. The wildcard-`git add` rule stays global. registry.yaml rationale
  updated to match.
- **expectations.sh**: owes-report lock budget env knob
  (`NX_EXPECT_LOCK_TRIES`, base-10 coerced, 600-try clamp) with a stderr
  warning on fail-open (nexus-4b8sz); `expectations_undeclared` exits 3
  with a NOTE when the session has no ledger file instead of the
  indistinguishable-from-clean rc=0 (nexus-ahl9v).
- **orchestration SKILL.md** documents the `expectations_undeclared`
  rc 0/1/2/3 contract (nexus-ahl9v).

## [7.3.0] - 2026-08-07

### Activated by this pin advance (nexus-4av2n — the stacked-reviewer gate goes mechanical)
- **`bd close`/`bd done` BLOCKS on a missing review-completed marker**
  (`pre_close_verification_hook.sh`): advisory-only becomes denying;
  `verification=passed` is stamped only when a marker is actually found
  (previously stamped unconditionally — a false audit record). Marker lookup
  is dual-source (T1 scratch OR T2 memory) so MCP-written markers count when
  the CLI's T1 lease is stale, the close-verb matcher is tokenized, and the
  lookup is bounded by a self-enforced 3.5s wall-clock deadline so the
  harness's 5s PreToolUse timeout can never kill the check mid-flight.
- **`git push` is gated on review coverage**
  (`git_add_all_redirects_to_explicit_paths.py` third check): an outgoing
  range carrying gated-path commits (`src/`, `service/src/main/`, `conexus/`,
  `tests/`) with no review-completed coverage is denied. Tag pushes and
  `release/*` branch pushes are exempt (loudly); merge commits are visible to
  the scan; the 50-commit cap warns instead of silently passing. This is the
  check the 2026-07-31 postmortem says would have caught that day's five
  unreviewed pushed commits.

### Added
- `test-authoring` reference skill: nexus test-suite layer routing
  (-n auto / -m lint / integration / scenario journeys) and the authoring
  directives from the 2026-08-05 compression arc (+ registry entry).

Pin advance activates the subagent-reliability wave merged inert under the
v7.1.2 pin (the full PENDING_RELEASE ledger empties into this release):

- **SubagentStop completion guard fires for the first time ever**
  (nexus-hbr4x): the old named-agent-morphology gate was structurally
  unsatisfiable (18/18 and 19/19 agents `no_terminal`). Now a per-type
  unmixed-ness gate with CONSUMED-verb credit settlement (order-independent,
  zero false-block; nexus-rkigh), a bounded lockdir around the
  read-decide-append (nexus-bk974), and `expectations_undeclared` rc
  contract: 0 clean / 1 recognized==0 blindspot / 2 deficit (nexus-suuja).
- Dispatch hook (`agent-dispatch-expect.sh`): absent/empty `subagent_type`
  defaults to `general-purpose` instead of silently skipping the EXPECT row
  (nexus-a795d — the ledger-blindspot / false-UNDECLARED class).
- Orchestration skill + developer agent: design-of-record brief template
  (nexus-4kp77), idempotent notification-handling rule (nexus-62wt7),
  VERIFY-line convention (nexus-pjzz8), post-suuja rc-contract text,
  parallel-orchestration discipline, and the developer agent's
  foreground-verification rule (nexus-dn9xs candidates a+b).
- Pre-close verification hook exports `NX_T1_ALLOW_SHARED_FALLBACK=1` beside
  its `NX_SESSION_ID` export (nexus-6a19f) so the review-marker advisory
  keeps working under the nx-package fail-loud T1 gate (nexus-f7xyq).
- Doc correction across `_shared/` agent docs + development skill:
  "subagents cannot spawn subagents" was falsified by direct probe
  (T2 [21371]) — nested Agent dispatch works and is ledgered; the
  caller-orchestrates relay convention is unchanged.

## [7.1.2] - 2026-08-03

Version-parity bump only — no plugin-surface changes. Ships alongside the CLI's
MCP-server hotfix (mcp<2 pin + doctor/MVV handshake probes, nexus-l2ku5).

## [7.1.1] - 2026-08-02

Version-parity bump only — no plugin-surface changes. Ships alongside the CLI's
engine-identity release (fresh installs pin engine-service-v0.1.62).

## [7.1.0] - 2026-08-02

Pin advance activates the alignment-wave skill changes that were merged
inert under the v7.0.1 pin:

- brainstorming-gate: HARD-GATE scoped to work with NO design of record —
  a locked T2 memo, accepted RDR, or reviewed bead IS the approval;
  re-gating designed work is the named inverse anti-pattern.
- using-nx-skills: routing + Common Mistakes aligned to the scoped gate.
- code-review: model table corrected to the enforced sonnet default (the
  documented haiku default was unreachable); new "Prompt Rigour" section
  (per-diff-class suspect categories, locked-spec briefing, explicit
  non-goals) — the section phase-review-gate references.
- substantive-critique: model table corrected to sonnet default / opus
  escalation.

## [7.0.1] - 2026-08-02

Plugin version aligned with conexus 7.0.1. No plugin-side changes
(the PENDING_RELEASE ledger is empty; the pin advance carries no new
behavioural surface).

## [7.0.0] - 2026-08-01

The pin advance that empties the PENDING_RELEASE ledger — everything below was
merged-but-inert on develop and goes LIVE with this install:

- Subagent git-write routing guard now denies the destructive verbs
  (checkout/restore/stash/clean/reset/rm) and direct-push-to-main
  (nexus-ays2l, nexus-vduer).
- RDR-184 EXPECT declarations are mechanized: a PreToolUse hook on the Agent
  tool writes the row from the dispatch's own subagent_type +
  run_in_background; the recognizer keys on agent_type and admits
  plugin-qualified names. STOP hand-writing EXPECT rows once installed
  (nexus-qc4p1, nexus-mk3tw, nexus-nu7fo).
- Hook scripts no longer deadlock under bash 5.3 on pipe-degraded macOS:
  large heredoc python bodies extracted to sibling files
  (subagent-stop-scan.py, divergence-language-scan.py); subagent-start's
  phase-gate injection and sn's session-start reminder trimmed under the
  512-byte PIPE_BUF floor (nexus-2gcqk).
- SessionStart drops the deleted `nx daemon t2` invocation; rdr_hook.py
  resolves collections via the service catalog (nexus-i711w).
- Orchestration/continuation/plan-first skill updates; ERROR_HANDLING TTL
  rule corrected (permanent is NULL, never 0) (nexus-cg13x, nexus-0yrjr).

## [6.18.1] - 2026-07-24

Plugin version aligned with conexus 6.18.1. No plugin-side changes.

## [6.18.0] - 2026-07-23
Plugin version aligned with conexus 6.18.0. Plugin-side: release skill gains
the mandatory post-tag back-merge step (11b) that keeps develop's manifests
truthful between releases. No other plugin-side changes.

## [6.17.0] - 2026-07-23
Plugin version aligned with conexus 6.17.0. Plugin-side: SessionStart RDR
reconcile hook now treats `open` as rank-equal to `draft` (GH #1409
follow-through).

## [6.16.0] - 2026-07-21

Plugin version aligned with conexus 6.16.0. No plugin-side changes; the
release carries the fresh-install journey fixes and the new virgin-journey
release gate (see the root CHANGELOG).

## [6.15.0] - 2026-07-21

Plugin version aligned with conexus 6.15.0. No plugin-side changes.

## [6.14.0] - 2026-07-19

- Plugin version aligned with conexus 6.14.0. No plugin-side changes. Root
  CHANGELOG: chash is the full 32-byte SHA-256 (RDR-180); guided migration
  is land-then-transform; engine pair v0.1.49 ANALYZEs rewritten tables in
  the migration pass (BUG-0148).

## [6.13.1] - 2026-07-18

- Plugin version aligned with conexus 6.13.1. No plugin-side changes. Root
  CHANGELOG: CLI T3 verbs and nx doctor no longer demand legacy Chroma
  credentials on migrated/cloud installs (nexus-c7aj3, nexus-nmw3i).

## [6.13.0] - 2026-07-18

- Plugin version aligned with conexus 6.13.0. No plugin-side changes. See the
  root CHANGELOG for the 6.13.0 headline: client persistence fully engine-hosted
  (RDR-186 — no SQLite in any mode) and the cross-era upgrade convergence fix.

## [6.12.0] - 2026-07-17

- `/conexus:upgrade` preamble tolerates the dry-run's by-design BLOCKED exit
  (field incident 2026-07-16), so the guided upgrade path no longer misreports
  a clean preview as a failure.
- Plugin version aligned with conexus 6.12.0. See the root CHANGELOG for the
  6.12.0 headline: the single convergent `nx upgrade` ladder (RDR-185).

## [6.11.0] - 2026-07-16

- SessionEnd hook timeout raised 3 s -> 10 s: the service-mode tier-write
  summary now reads the engine post-fork with a hard 2 s single-attempt cap
  (nexus-ov13k); the budget is parity-tested against the query cap.
- Plugin version aligned with conexus 6.11.0.

## [6.10.2] - 2026-07-15

Plugin version aligned with conexus 6.10.2. No plugin-side changes; see
the root CHANGELOG for the GH #1405 lease-gap retry and stale T2
autostart-unit cleanup in this release.

## [6.10.1] - 2026-07-15

Plugin version aligned with conexus 6.10.1. No plugin-side changes; see
the root CHANGELOG for engine convergence on upgrade (the GH #1402
delivery fix) in this release.

## [6.10.0] - 2026-07-15

Plugin version aligned with conexus 6.10.0. No plugin-side changes; see
the root CHANGELOG for `nx taxonomy review --auto`, catalog bibliographic
metadata surfacing, and the GH #1402 engine boot fix in this release.

## [6.9.0] - 2026-07-14

Plugin version aligned with conexus 6.9.0. No plugin-side changes; see the
root CHANGELOG for the MinerU lifecycle, catalog search, and T1 token
self-heal work in this release.

## [6.8.0] - 2026-07-14

Plugin version aligned with conexus 6.8.0. Plugin-relevant: the MCP servers
now run the finish-the-upgrade version-transition check at startup.

## [6.7.1] - 2026-07-14

Plugin version aligned with conexus 6.7.1. Plugin-relevant fix: the MCP
`search` tool's `where=` metadata filtering works in service mode again.

## [6.7.0] - 2026-07-13

Plugin version aligned with conexus 6.7.0. Plugin-side surface: the
`forensics`/`remediate` MCP tools (RDR-182 Claude-assisted remediation,
consent-gated) ship in this release's MCP server.

## [6.6.1] - 2026-07-11

- Plugin version aligned with conexus 6.6.1 (bug-fix release: T2 `ensure-running` service-mode crash-loop fix, `nx catalog doctor` service-mode crash sweep across five checks, aspect-worker credential-rotation self-heal). No plugin-side changes.

## [6.6.0] - 2026-07-10

- Plugin version aligned with conexus 6.6.0 (clean-5.x-upgrade release: `nx migration-audit`, `nx doctor` chash-conformance probe, GH #1390 legacy-id migration guard + install-binary poison gate, T3 local-model-pin fix, engine pin advanced to v0.1.37). No plugin-side changes.

## [6.5.2] - 2026-07-09

- Plugin version aligned with conexus 6.5.2 (guided-upgrade voyage-gate measured-dim fix, multi-model combined-query grouping, engine pin advanced to v0.1.36). No plugin-side changes.

## [6.5.1] - 2026-07-08

- Plugin version aligned with conexus 6.5.1 (engine pin advanced to v0.1.35 — the combined-query manifest-stamp fix). No plugin-side changes.

## [6.5.0] - 2026-07-08

- Plugin version aligned with conexus 6.5.0. Plugin-side: the SessionStart hook now surfaces a pending Chroma→PostgreSQL substrate migration into the session context (nexus-0rwwv), so the agent points users at `nx guided-upgrade`.

## [Unreleased]

### Added

- **RDR-184 orchestration guard, default-ON** (nexus-ccs9v Phase 1+2): new
  `SubagentStop` hook blocks a NAMED background teammate's idle exactly once
  when it never sent its orchestrator a completion report, consulting a
  session-scoped expectations file the orchestrator writes BEFORE dispatch.
  Fail-open by construction: users who never write EXPECT rows can never be
  blocked. A companion `SubagentStart` stamp records dispatch (START) rows to
  `~/.local/state/nexus/orchestration/<session_id>.expectations` (0600,
  swept after 7 days) — the only new behavior for users not using the
  declaration convention is this small local state write. Opt out per
  session with `NX_ORCH_STOP_GUARD=off`; `observe` mode records
  would-block census rows without blocking. Three orchestration directive
  rows (Completion / Inbox / Git) now ride the SubagentStart context
  injection, and `/conexus:continuation` gained session-retro audits
  (directive-diff, commit-pathspec, declaration-completeness).

## [6.4.0] - 2026-07-07

### Removed

- The `devonthink` MCP server (`nx-mcp-devonthink` proxy) is no longer shipped by the plugin. Its tools forwarded to DEVONthink's own built-in MCP server — configure that server in your client directly. `nx dt incorporate <uuid>` replaces the `dt_incorporate` composite tool; note the official server names the books-metadata tool `resolve_book_metadata` (the proxy called it `resolve_google_books_metadata`).

### Fixed

- **Routing-hook telemetry: phantom escapes eliminated.** The PreToolUse routing hook logged an `escape` row BEFORE rule matching, so every routed call also counted as an escape — inflating escape counts with exact twins of the routed rows (6,130 phantom escapes in the RDR-121 soak window). The escape row is now written only AFTER no rule matches.

## [6.3.8] - 2026-07-07

Plugin version aligned with conexus 6.3.8. No plugin-side changes.

## [6.3.7] - 2026-07-07

Plugin version aligned with conexus 6.3.7. No plugin-side changes.

## [6.3.6] - 2026-07-06

Plugin version aligned with conexus 6.3.6. No plugin-side changes: this
release's work (service-mode export/delete/backup repairs and reconcile
convergence) is entirely in the `nx` CLI.

## [6.3.5] - 2026-07-06

Plugin version aligned with conexus 6.3.5. No plugin-side changes: this
release's work (indexing-throughput batching, the storage-service/T3
supervisor exit-code fix, catalog manifest-write retry + `nx catalog
reconcile`, and pre-migration backup restore) is entirely in the `nx`
CLI/engine.

## [6.3.4] - 2026-07-06

Plugin version aligned with conexus 6.3.4. No plugin-side changes.

## [6.3.3] - 2026-07-06

Plugin version aligned with conexus 6.3.3. No plugin-side changes.

## [6.3.2] - 2026-07-05

### Fixed

- **Plan-library NULL-verb pollution.** The `plan_save` MCP tool now requires a `verb` parameter and refuses a verb-less save (pointing implementation/pipeline plans to beads + T2 instead). Removed the "plan_save your pipeline outcome" post-flight instruction from all 10 agents and corrected 2 skill references — these were the source of 79% NULL-verb pollution (57/72 plans) in the live cloud plan library, where they could false-match unrelated `nx_answer` questions via FTS.

## [6.3.1] - 2026-07-04

Plugin version aligned with conexus 6.3.1. No plugin-side changes.

## [6.3.0] - 2026-07-03

Plugin version aligned with conexus 6.3.0. No plugin-side changes.

## [6.2.0] - 2026-07-02

Plugin version aligned with conexus 6.2.0. No conexus-plugin-side changes —
this release's work (verify-fill delta migration, server-side cloud vector
ingest, doctor migration-health checks) is in the `nx` CLI/engine. The
sibling sn plugin drops its grep-routing PreToolUse hook, which silently
blocked bash greps on code files.

## [6.1.0] - 2026-07-01

Plugin version aligned with conexus 6.1.0. No plugin-side changes — this
release's work (leased aspect-worker daemon, migration batching/
observability/retry, the macOS engine-bundle relocatability fix, and
several catalog/DEVONthink bug fixes) is entirely in the `nx` CLI/engine,
not the plugin surface.

## [6.0.0] - 2026-06-29

Plugin version aligned with conexus 6.0.0 (the migration-capable release:
ChromaDB to Postgres 17 + pgvector behind the native nexus-service, with
`nx guided-upgrade` as the one-command migration path).

### Changed

- **StopFailure hook no longer files issues for transient API failures.** The
  hook previously ran `bd create --type=bug --priority=1` on every `rate_limit`
  stop, dropping P1 bugs into the `bd ready` queue as if they were actionable
  work (32 such beads had accumulated). Rate limits, server errors, and auth
  failures are infra events, not bugs. The hook now records the crash via
  `bd remember` only (unchanged observability log); it never files an issue.

## [5.10.6] - 2026-06-07

Plugin version aligned with conexus 5.10.6 (hotfix: RDR-080
agent-replacement MCP tools work again under Claude Code's tightened
MCP-server approval). No plugin-side changes.

## [5.10.5] - 2026-06-06

Plugin version aligned with conexus 5.10.5 (RDR-151 daemon CPU-peg hardening:
cause-agnostic spin backstop + write-serialization root-cause fix).

## [5.10.4] - 2026-06-06

Plugin version aligned with conexus 5.10.4. No plugin-side changes; the release
is the RDR-151 root-cause fix for the T2 daemon CPU peg (taxonomy writes now route
through the daemon) plus a T1 scratch recovery fix (nexus-gff3g).

## [5.10.3] - 2026-06-05

Plugin version aligned with conexus 5.10.3 (T2 daemon reliability fix: a
client `reclaim_stale` RPC flood from version-skewed <=5.10.0 workers pegged
the daemon and caused `nx memory put` to fail with `database is locked`; the
RPC is now a daemon-owned no-op — nexus-xmohw). No plugin-side changes.

## [5.10.2] - 2026-06-05

Plugin version aligned with conexus 5.10.2 (T1 scratch session-id-divergence
fix: the MCP's `NX_SESSION_ID` lease key vs the SessionStart hook's
`current_session` could diverge on resume / multi-frontend / version skew,
hard-failing `nx scratch`; the Claude-ancestor-pid fallback now recovers it —
nexus-gff3g). No plugin-side changes.

## [5.10.1] - 2026-06-05

Plugin version aligned with conexus 5.10.1 (T2 daemon reliability fixes:
reclaim-contention, lease-takeover zero-daemon gap, bounded socket teardown,
reclaim-on-restart — nexus-we61e/64w50/saigj/nhqll).

## [5.10.0] - 2026-06-05

Plugin version aligned with conexus 5.10.0 (RDR-149 unified daemon-lifecycle
substrate on the nexus package side).

### Fixed

- **phase-review-gate close hook: sentinel-staleness check restored (RDR-149
  P4/P5).** The hook anchored its "sentinel must postdate session start" check
  on the `t1_addr.<claude_pid>` file, which RDR-149 P4 stopped writing (T1 now
  keys its lease on the session-id). The check silently no-opped, accepting
  stale PASSED sentinels from prior sessions. It now anchors on the
  `current_session` pointer, restoring the fail-closed staleness guard.

## [5.9.3] - 2026-06-04

Plugin version aligned with conexus 5.9.3. No plugin-side changes; the release
is the RDR-146 catalog-behind-daemon work (#1046 starvation fix) on the nexus
package side.

## [5.9.2] - 2026-06-03

Plugin version aligned with conexus 5.9.2. The bug-fix batch (#1068 mcpb local
embedder, #1069/#1073 plan scope_tags, #981 `nx index md --collection`, #1049
LaTeX) is server-side / CLI; no plugin-side changes.

## [5.9.1] - 2026-06-02

Plugin version aligned with conexus 5.9.1. The first-run banner delivery fix
(RDR-126 §3 / nexus-vlo2b) is server-side (`nx-mcp`); no plugin-side changes.

## [5.9.0] - 2026-06-02

### Changed

- **`daemon_uninstall` added to the auto-approve allow-list (RDR-126 §4).**
  `hooks/scripts/auto-approve-nx-mcp.sh` now auto-approves the new
  `mcp__plugin_conexus_nexus__daemon_uninstall` tool (its own `confirm=false`
  default + dry run remains the destructive-op safety gate).

Plugin version aligned with conexus 5.9.0. The first-run banner and
`daemon_uninstall` tool are server-side (`nx-mcp`); no other plugin-side changes.

## [5.8.0] - 2026-06-02

### Added

- **Version-lockstep SessionStart hook (RDR-143).** The plugin now ships two
  new hook scripts, `hooks/scripts/version_lockstep_hook.py` and
  `hooks/scripts/version_lockstep_action.py`, wired into a dedicated
  `SessionStart` (matcher `startup`) block in `hooks/hooks.json`. On a detected
  plugin/CLI version skew the hook nudges and runs a detached, extras-preserving
  upgrade that takes effect next session. Fail-safe (never blocks startup), skips
  dev/editable installs, and never strips the `[local]` extra. This closes the
  silent-drift gap between the marketplace-pinned plugin version and the
  independently-updated `nx` CLI.

## [5.7.0] - 2026-06-02

Plugin version aligned with conexus 5.7.0. No plugin-side component changes; the
release ships the `nx`-core RDR-144 guided-onboarding feature (`nx init`,
embedder choice, safe 384 to 768 migration, `nx doctor` advisories). The MCP
server now surfaces the embedder advisory to plugin/Desktop/Cowork users via
its server instructions.

## [5.6.2] - 2026-06-01

Plugin version aligned with conexus 5.6.2. No plugin-side changes; the release
ships the `nx`-core P0 hotfix (#1065) that restores local-mode `search` /
`query` / `store_put` through the T3 daemon by embedding client-side, plus an
all-collections-dimension-skipped diagnostic and a collection-model display fix.

## [5.6.1] - 2026-06-01

Plugin version aligned with conexus 5.6.1. No plugin-side changes; the release
ships `nx`-core bug fixes that restore local-mode search (#1058) and collection
renames (#1057) on the 4.28→5.6.0 upgrade path, the `mineru-api` PATH resolver
(#1059), collection-name overflow guidance (#1060), daemon-unreachable log
de-spam (#1048), the RDR-141 version-skew single-writer fix (#1055), and
`nx doctor` / `nx upgrade --dry-run` / T2-down diagnostics improvements (#1061).

## [5.6.0] - 2026-05-31

Plugin version aligned with conexus 5.6.0. No plugin-side changes; the release
ships the RDR-140 T2 daemon supervisor & ownership model (single-flight
election, loser quiet-attach, ownership-aware reaping, crash-loop guard +
`restarts_in_window` status) and the binary-asset SKIP classifier in the
`nx` core.

## [5.5.1] - 2026-05-31

### Fixed

- **Routing hooks now deliver their deny reason to the model.** The conexus
  routing hooks (`git add` wildcard guard, phase-review-close gate) emitted only
  the legacy `reason` field, which current Claude Code does not read on a deny.
  They now emit `permissionDecisionReason` (full remediation, model-facing) plus
  a short top-level `systemMessage` transcript banner. Plugin version aligned
  with conexus 5.5.1. [nexus-rpvqu]

## [5.5.0] - 2026-05-31

### Added

- **DEVONthink integration (RDR-139).** New `devonthink` MCP server
  (`nx-mcp-devonthink`) ships with the plugin alongside `nexus` and
  `nexus-catalog`. It advertises ~17 curated DEVONthink tools plus the
  `dt_incorporate` composite when DEVONthink is reachable, and only a
  `devonthink_status` stub when it is absent (it always spawns, gating
  internally). Tools surface as `mcp__plugin_conexus_devonthink__*`. Declared
  `alwaysLoad:false` in `conexus/.mcp.json` as a tool-search startup
  optimization. The `nx dt` CLI gains `capture`, `highlights`, and the layered
  `index` flags (`--link-semantic` / `--writeback` / `--enrich` / `--dt-content`
  / `--highlights` / `--extractor`). See the root CHANGELOG for the full layer
  list and `docs/mcp-servers.md` for the tool catalog.

## [5.4.5] - 2026-05-30

### Fixed

- substantive-critic is now wired into the developer review loop across all five
  orchestration surfaces (developer agent, development skill, implement command,
  orchestration reference pipelines, strategic-planner review gates). The
  developer agent previously stopped after code-review, skipping the critic,
  because no surface named it on the ad-hoc OR plan-driven path. Both reviewers
  now run as a non-optional pair; the developer hands back rather than
  self-committing.

## [5.4.4] - 2026-05-30

### Fixed

- sn session-start banner made backend-agnostic (JetBrains + LSP), completing
  the 5.4.3 backend-agnostic work. The banner edit was lost in 5.4.3 (only the
  grep→Serena redirect message landed); a post-release shakeout caught it.

## [5.4.3] - 2026-05-29

### Fixed

- Routing-hook deny messages now reach the model via `permissionDecisionReason`
  + `systemMessage` (previously emitted only under the unread `reason` key, so
  denies arrived as a bare "denied"). The grep→Serena redirect is now
  backend-agnostic (JetBrains + LSP) and lists concrete remedies.

## [5.4.2] - 2026-05-29

### Fixed

- **Shell-quoting safety for all 25 slash commands.** `$ARGUMENTS` is
  substituted textually into the `` !`…` `` preamble line *before* the shell
  parses it (confirmed against Claude Code skills docs), so any prompt
  containing a double-quote, backtick, paren, or `$` broke the command with
  `(eval):1: unmatched "`. Hit in practice by `/conexus:architecture` with a
  prose task description. Fix: the 16 `command-context` commands (which ignore
  their args) and `rdr-create` / `rdr-list` (preamble ignores args; title is
  free-form) drop the arg entirely. The 5 `rdr preamble` commands whose arg is
  a pure token (`rdr-show`, `rdr-gate`, `rdr-accept`, `rdr-research`,
  `rdr-audit` — id / `add N` / project name) switch to single-quoted
  `'$ARGUMENTS'`: behaviourally identical (the preamble re-joins args), immune
  to every metacharacter, and the token form cannot contain the lone
  single-quote residual (a literal apostrophe). The 2 commands that can carry
  free-form text (`rdr-close --reason`, `phase-review-gate` deferral
  justifications) drop the arg from the shell line entirely and instead parse
  the id from `$ARGUMENTS` in the body, then load targeted context by invoking
  the preamble via the Bash tool with the id as a real argv token — closing the
  apostrophe residual completely.
- Verified end-to-end, not just by reasoning: `test_command_shell_quoting_e2e`
  reproduces Claude Code's textual-substitution + shell `eval` against hostile
  inputs (quotes, parens, backticks, `$(…)`, `&&`) in both bash and zsh, and
  asserts dropped-arg commands survive every input while single-quoted commands
  pass injection payloads through INERT (the program receives one intact literal
  token; no subshell/operator executes). A static guard
  (`test_no_command_file_double_quotes_arguments_in_backtick`) locks the safe
  form across every command surface. Hooks were audited and are clean (they
  escape stdin via `python3 … json.dumps`, never splicing untrusted input into a
  shell line).

## [5.4.1] - 2026-05-28

Plugin version aligned with conexus 5.4.1. No plugin-side changes; the
release is a single nx CLI fix (`nx index repo` crash on a never-cataloged
repo with a legacy `repos.json` collection name, nexus-5ut2a).

## [5.4.0] - 2026-05-28

Plugin version aligned with conexus 5.4.0. One plugin-side change; the
release is otherwise nx CLI / library work (RDR-137 `repos.json`
elimination, T2/T3 daemon reliability, `nx enrich aspects` hardening).

### Changed

- SessionStart hook `nx daemon t2 ensure-running` raised from
  `--timeout=5` to `--timeout=10`, and the hook step's wrapper timeout
  from 10s to 15s (nexus-u3mfr). A cold-start T2 daemon runs its one-time
  startup migration before it binds, which can cross 5s on a healthy boot
  and printed a spurious "did not become reachable" warning. The larger
  budget lets a healthy cold start complete; the underlying wait now also
  fails fast if the spawned process actually dies.

## [5.3.1] - 2026-05-28

Plugin SessionStart hook updates only (no agent / skill / command
changes). Two silent-failure bugs fixed and one new strategic-hint
signal added. Activation requires the hosting `nx-mcp` to restart.

### Fixed

- `t2_prefix_scan.py` now uses stdlib `sqlite3` instead of importing `nexus.db.t2`, so the `## T2 Memory (Active Project)` SessionStart section no longer silently disappears on bare-Python wrappers (nexus-vg6d4).
- `generate_context_l1` dedups identical `(collection, label, doc_count)` rows so the `## Knowledge Map` SessionStart section no longer shows the same label five times when a collection is in a degenerate clustering state (nexus-9iw41).

### Added

- `## Hygiene` block in `session_start_hook.py`: emits actionable maintenance signals only when present, silent when healthy. v1 signal: L1 cache age > 7 days (nexus-1if7b).

## [5.3.0] - 2026-05-27

Plugin version aligned with conexus 5.3.0. No plugin-component
(agent/skill/command/hook) files changed; the release is a memory write-path
feature (`nx memory put --merge`) plus a T2 aspect-worker single-writer fix,
both in the `nx` CLI / MCP substrate the plugin consumes.

## [5.2.0] - 2026-05-27

Plugin version aligned with conexus 5.2.0 (RDR-129 T2 daemon write-path
hardening). The user-visible plugin surface gains two `nx doctor` checks and
a softened integrity check; no plugin-component (agent/skill/command/hook)
files changed.

### Added

- **`nx doctor` gains `T2 daemon singleton` (hard error on >1 daemon per db) and `T2 best-effort writes` (soft warning + dropped-write count)** (RDR-129 A3/B4).

### Fixed

- **`nx doctor` reports a transient FTS5 write-lock during active indexing as a soft warning, not a hard failure** (RDR-129 B4).

## [5.1.5] - 2026-05-27

### Changed

- **RDR-130 P2: the 16 agent-relay commands now inject their preamble via `` !`nx command-context <name> -- "$ARGUMENTS"` ``** instead of inlined bash (analyze-code, architecture, create-plan, implement, debug, deep-analysis, enrich-plan, knowledge-tidy, pdf-process, plan-audit, research, review-code, substantive-critique, test-validate, nx-preflight, continuation). With P1 (5.1.4) this completes RDR-130: no command inlines bash, and a static guard locks the single-line form across all 25 commands.

### Fixed

- **MCP operator tools no longer prompt for permission (nexus-k1vr5):** added operator_filter / operator_check / operator_verify / operator_groupby / operator_aggregate to the `PermissionRequest` auto-approve allow-list, plus a drift guard parametrized over the live MCP registry against future omissions.

## [5.1.4] - 2026-05-27

### Changed

- **RDR-130 P1: the 9 RDR-lifecycle commands now inject their preamble via `` !`nx rdr preamble <name> -- "$ARGUMENTS"` ``** instead of inlined bash. rdr-create, rdr-list, rdr-show, rdr-gate, rdr-accept, rdr-close, rdr-research, rdr-audit, and phase-review-gate became single-line invocations; the preamble logic moved into the tested `nx` CLI. Removes the fenced-block truncation brittleness (the 5.1.3 hotfix was interim; this is the structural fix). The 9 dead `resources/rdr_commands/*.py` scripts were deleted and a static guard locks the single-line form.

## [5.1.3] - 2026-05-26

### Fixed

- **Slash-command preambles no longer truncate on a literal triple-backtick (nexus-61fzg).** The 5.1.2 fenced-block conversion broke 17/25 commands because Claude Code closes a fenced-bang block at the first literal triple-backtick in the source. Block sources are now free of literal triple-backticks (shell drops cosmetic fence-echoes; RDR Python builds the fence at runtime), verified through real Claude Code. Durable fix tracked in RDR-130 (move preamble logic into the nx CLI).

## [5.1.2] - 2026-05-26

### Fixed

- **All slash commands execute their context preamble again (nexus-ln9y5).** The 5.1.1 fix (nexus-t1b1k) did not take effect: every command still wrapped its preamble in a `!{ ... }` brace block, which is not a recognized Claude Code bash-injection syntax (only inline backtick `` !`cmd` `` and the fenced ` ```! ` block execute), so the brace form was emitted as raw source and the preamble never ran. Moving heredocs to scripts in 5.1.1 also introduced a by-path failure because `$CLAUDE_PLUGIN_ROOT` is empty in the command-bash context. All 25 commands now use the documented fenced form; the 9 RDR-lifecycle preambles inline their script (byte-synced to `resources/rdr_commands/*.py`). Verified against a real Claude Code by cc-validation scenario 19.
- **Project-type detection in `analyze-code`, `architecture`, `create-plan`, and `implement` now spans ~21 ecosystems (nexus-ln9y5).** The four ad-hoc detectors recognized only Maven, Gradle, and Node, mislabeling Python projects "Unknown". One shared marker-file detector now lists every detected stack.

## [5.1.1] - 2026-05-26

### Fixed

- **RDR-lifecycle commands render their discovery headers again (nexus-t1b1k).** The 9 RDR-lifecycle slash commands (`rdr-create`, `rdr-list`, `rdr-show`, `rdr-gate`, `rdr-accept`, `rdr-audit`, `rdr-close`, `rdr-research`, `phase-review-gate`) wrapped their discovery script in a Python heredoc inside the `!{ }` block, which Claude Code's command runner emits as raw source instead of executing. Each is now an extracted `resources/rdr_commands/*.py` script invoked by path; a plugin-structure test guards against reintroducing the heredoc form.

## [5.1.0] - 2026-05-25

Plugin version aligned with conexus 5.1.0. No plugin-side changes. The
release is RDR-128 (T2 single-writer enforcement), a root-cause fix for
the `database is locked` daemon crash-loop band-aided across 5.0.2 to
5.0.4: the hot and automated writers now route through the T2 daemon, the
daemon's startup migration is lock-tolerant, `ensure-running` aborts a
version-cycle when the DB lock is held, and `nx doctor
--check-storage-boundary` hard-fails any new direct `memory.db` open
without a documented justification. See root `CHANGELOG.md`.

## [5.0.4] - 2026-05-25

Plugin version aligned with conexus 5.0.4. The release wires the
version-aware `nx daemon t2 ensure-running` into install/upgrade paths
(nexus-5ldk1) so a stale T2 daemon is brought to the installed version
without a manual restart; the plugin's session-start hook already calls
`ensure-running`, so it self-heals on install. See root `CHANGELOG.md`
§ 5.0.4.

## [5.0.3] - 2026-05-25

Plugin version aligned with conexus 5.0.3. No plugin-side changes; the
release carries a T2 daemon observability fix (nexus-n8sbw) and an
integration-test corpus skip-guard (nexus-gudwb) in the core package.
See root `CHANGELOG.md` § 5.0.3.

## [5.0.2] - 2026-05-24

Plugin version aligned with conexus 5.0.2. Runtime fixes in the bundled
MCP server (orphan T1 chromadb sweep at startup, aspect-queue WAL
contention tolerance) plus a corrected plugin-rename drift hint. See
root `CHANGELOG.md` § 5.0.2 for details.

### Fix: plugin-rename drift hint requires BOTH install AND reload

`nx doctor`'s plugin-name-drift hint now instructs both
`/plugin install conexus@nexus-plugins` and `/reload-plugins` to
migrate the renamed `nx` plugin. The earlier "reload alone" guidance
was insufficient on a fresh shell.

## [5.0.1] - 2026-05-24

### Feature: tool annotations on all 41 MCP tools

Every MCP tool now carries `title` and `readOnlyHint` annotations via the
MCP `tools/list` response. Tools that mutate state additionally carry
`destructiveHint`. This was the headline Connector Directory submission
prerequisite. See root `CHANGELOG.md` § 5.0.1 for the read-only /
write-non-destructive / destructive classification table.

### Docs: support URL added to plugin manifest

`bugs` URL added to `conexus/.claude-plugin/plugin.json` pointing to
`https://github.com/Hellblazer/nexus/issues`. Surfaced for users seeking
the support channel.

## [5.0.0] - 2026-05-24

### Breaking: plugin renamed `nx` → `conexus` (nexus-mkj6u)

Plugin name changed from `nx` to `conexus`. Skill prefix `/nx:foo` → `/conexus:foo`. MCP tool prefix `mcp__plugin_nx_*` → `mcp__plugin_conexus_*`. Plugin install command: `/plugin install conexus@nexus-plugins`. See root `CHANGELOG.md` § 5.0.0 for full migration notes.

### Docs: four-round `nx → conexus` scrub across plugin internals

Storage-tier prose (`nx T3 store` → `T3 store`), skill cross-references (`nx:serena-code-nav` → `/conexus:serena-code-nav`), agent dispatch values (`subagent_type="nx:strategic-planner"` → `subagent_type="conexus:strategic-planner"`), section headers, and frontmatter descriptions all updated. Directory and file names with `nx` in them (`using-nx-skills/`, `writing-nx-skills/`, `nx-preflight.md`) intentionally kept for slash-command stability.

## [4.34.6] - 2026-05-23

### Fix: `/nx:continuation` chat output ergonomics

Three changes to the slash command shipped in 4.34.5:

- Handoff now written to `/tmp/nexus-continuation-<repo>-<slug>-<date>.md`
  (was `~/.cache/nexus/continuations/`). `/tmp` is purged on reboot;
  `~/.cache` accumulated stale handoffs forever.
- Chat response is plain text on its own line, not a wall of prose. A
  one-line hint, blank separator, then the bare `cat <path>` command on
  its own line. Triple-click selects only the command.
- Auto-priming the system clipboard was prototyped (pbcopy, `launchctl
  asuser pbcopy`, OSC 52 plain and DCS-wrapped) and abandoned. Remote tmux
  over mosh drops every clipboard escape between Bash and the local
  NSPasteboard. Plain text on its own line is the only portable affordance;
  the skill body documents the dead-end.

## [4.34.5] - 2026-05-23

### New utility command: `/conexus:continuation`

Session-close handoff prompt generator. Captures branch, beads,
PRs, T2 memory, and Claude Code auto-memory (if present) into a
10-section continuation document under
`~/.cache/nexus/continuations/`. Emits a paste-ready compressed
prompt in chat for the next session's bootstrap.

Argument optional; defaults to a slug derived from the current
branch. Same-day re-runs append HHMM so nothing is overwritten.

Registry entry: `utility_commands.continuation` in
`conexus/registry.yaml`.

### Fix: `phase_review_close_requires_gate` hook trigger tightened (GH #931)

The PreToolUse hook (`conexus/hooks/scripts/routing/phase_review_close_requires_gate.py`)
previously matched `\b(phase|review)\b` anywhere in the full `bd show`
output and false-positived on implementation beads in phased plans
whose description, parent epic, or rationale mentioned "phase" or
"review". The trigger now matches against the title line only with a
narrow regex requiring `Phase N review gate` or `PN phase-review-gate`.
Four regression tests added.

## [4.34.4] - 2026-05-23

### Restored tool/skill invocation discipline

Tuning for Claude Code v2.1.69+ (built-in tool deferral) and Opus 4.7
(literal instruction-following + reduced default tool calls). Without
these changes, plugin-heavy users were seeing Serena, sequential-thinking,
and nexus only fire when explicitly told.

- `conexus/.mcp.json`: added `"alwaysLoad": true` to `sequential-thinking`,
  `nexus`, and `nexus-catalog`. Claude Code v2.1.121+ honours this per
  server to skip tool-search deferral so schemas load eagerly.
- `conexus/skills/using-nx-skills/SKILL.md` and `conexus/skills/plan-first/SKILL.md`:
  rewrote descriptions and opening rules as MUST-form imperatives.
  Opus 4.7 reads soft hints as suggestions; explicit "MUST" / "defect"
  language survives the literalism shift. The `"Use when"` prefix
  required by `tests/test_plugin_structure.py::TestSkillDescriptionCSO`
  is preserved.

References: [anthropics/claude-code#31002](https://github.com/anthropics/claude-code/issues/31002),
[Opus 4.7 model card](https://platform.claude.com/docs/en/about-claude/models/whats-new-claude-4-7).

## [4.34.3] - 2026-05-22

Plugin version aligned with conexus 4.34.3 — documentation-only
release. ``conexus/README.md`` gains a SessionStart-hook explainer
showing how the plugin auto-spawns the T2 daemon on every Claude
Code session start, plus a cross-link to ``docs/container-integration.md``
for the full multi-process / Claude Cowork integration story.

No agent / skill / hook / MCP-server changes. See the conexus
4.34.3 entry in the root CHANGELOG for the full doc-sweep details.

## [4.34.2] - 2026-05-22

Plugin SessionStart hook now runs
`nx daemon t2 ensure-running --quiet --timeout=5` so the T2 daemon
auto-spawns on every Claude Code session start. Closes the
daemon-not-running cliff 4.34.1 introduced: fresh
`pip install conexus` + `/plugin install conexus-plugins` produces a working
substrate on first session without any manual incantation.

The hook is idempotent — when the daemon is already running (from
`nx daemon t2 install --autostart` or a manual start) it's a
silent no-op (~5ms).

## [4.34.1] - 2026-05-22

Plugin version aligned with conexus 4.34.1. No plugin-side changes;
this is a substrate patch release fixing the CLI-vs-daemon gap
that 4.34.0 left open. See the conexus 4.34.1 entry in the root
CHANGELOG for the full RDR-120 P6 follow-up details.
## [4.34.0] - 2026-05-22

Plugin version aligned with conexus 4.34.0. No plugin-side changes
in this release — RDR-120 is a substrate-only arc. The substrate
ships behind a daemon model; the conexus plugin's MCP tools and skills
continue to work unchanged because they call through the same
``T2Database`` / ``T3Database`` factories that now route to the
daemons automatically.

See the conexus 4.34.0 entry in the root CHANGELOG for the full
RDR-120 P0 → P6 details.

## [4.33.1] - 2026-05-21

Plugin version aligned with conexus 4.33.1. RDR-125 routing-hook
ownership migration: `grep_for_symbols_redirects_to_serena.py`
moved out of nx into the sn plugin (its rightful home — it
redirects to Serena MCP tools that sn ships).

### Removed (RDR-125 P1)

- `conexus/hooks/scripts/routing/grep_for_symbols_redirects_to_serena.py`
  (moved to sn — see sn/CHANGELOG.md if it exists)
- Corresponding entry in `conexus/hooks/scripts/routing/registry.yaml`
- Corresponding PreToolUse:Bash entry in `conexus/hooks/hooks.json`

### Updated (RDR-125 P2)

- `conexus/hooks/scripts/routing/README.md` documents the ownership
  rule (each plugin owns rules whose deny message redirects to its
  own tools) and the cross-plugin aggregate-cap accounting.

### Notes

- Two new monorepo-level CI lints landed under `tests/`:
  `test_routing_lib_drift.py` (byte-equality between vendored
  framework copies) and `test_routing_registry_aggregate_cap.py`
  (cross-plugin 4-hook cap + no-duplicate-names enforcement).

## [4.33.0] - 2026-05-20

Plugin version aligned with conexus 4.33.0. RDR-121 lands the routing-
hook substrate in `conexus/hooks/scripts/routing/` plus three PreToolUse
hooks and a sentinel writer in `conexus/skills/phase-review-gate/`. See
the top-level CHANGELOG for the full list.

### Added (RDR-121)

- `conexus/hooks/scripts/routing/_lib.py` and `registry.yaml`: framework
  for Python-native PreToolUse routing hooks.
- `conexus/hooks/scripts/routing/grep_for_symbols_redirects_to_serena.py`:
  redirects `grep` / `rg` of symbol-shaped patterns on code files to
  the Serena `find_symbol` / `find_referencing_symbols` MCP tools.
- `conexus/hooks/scripts/routing/git_add_all_redirects_to_explicit_paths.py`:
  blocks `git add -A` / `git add .` / `git add --all`.
- `conexus/hooks/scripts/routing/phase_review_close_requires_gate.py`
  (fail-closed): blocks `bd close` on phase-review beads unless
  `/conexus:phase-review-gate` has written a PASSED sentinel for the
  bead's `(rdr-id, phase)`.
- `conexus/skills/phase-review-gate/SKILL.md` and the command preamble
  now write the PASSED sentinel that the routing hook reads.

### Notes

- All three routing hooks honor the `# routing-allow: <reason>=8 chars>`
  escape token. The escape is logged for audit.

## [4.32.14] - 2026-05-20

Plugin version aligned with conexus 4.32.14. One repo-local skill
discovery fix; otherwise no plugin-side behavior changes.

### Fixed

- Repo-local skill discovery: `.claude/skills/release.md` moved to
  `.claude/skills/release/SKILL.md` so the `Skill` tool can find it
  by name. This is the repo-local equivalent of the standard
  `conexus/skills/<name>/SKILL.md` plugin layout. Flat `.md` files in the
  parent directory are invisible to auto-discovery.

## [4.32.13] - 2026-05-19

### Added: phase-review-gate (restored from archive/develop-2026-05-19)

- **`/conexus:phase-review-gate` slash command**: two-pass cross-walk gate
  for RDR §Approach items at phase boundaries. Pass 1 enumerates all
  numbered §Approach items; Pass 2 validates each has a bead-shaped
  evidence pointer. Blocks phase close when any approach item is
  unaccounted for. Modeled on the RDR-065 Problem Statement Replay
  gate (same Pass-1/Pass-2 preamble shape).
- **Regression test**: `tests/test_phase_review_gate.py` includes a
  direct regression against the actual RDR-112 Phase 1 (nexus-52lb,
  2026-05-15) closing-bead set; the gate blocks because §Approach
  item 2 (T3 daemon) had no closing bead, which is exactly the silent
  scope reduction that was discovered three phases later. Six tests
  in `TestRDR112Regression` skip with an explicit reason when the
  RDR-112 file is absent from `main` (e.g. before the companion
  tombstone PR merges); they auto-reactivate once the file is present.
- **`conexus/skills/using-nx-skills/SKILL.md`** updated with a phase-
  boundary paragraph in the RDR-lifecycle section, catted at
  SessionStart by `conexus/hooks/hooks.json`.
- **`conexus/hooks/scripts/subagent-start.sh`** updated with a conditional
  injection that fires on tasks matching phase/close/review-gate/
  cross-walk patterns, surfacing the gate to subagents doing phase-
  adjacent work.
- Originally built as bead `nexus-j327` on the (now scrapped) RDR-112
  arc (commit `122feaff`, 2026-05-17). Skill itself is substrate-
  agnostic and applies to any RDR. Restored to `main` as a P0
  prerequisite of RDR-120 (storage substrate split with co-shipped-
  consumer moratorium); RDR-120 §Enforcement Backstops cites this
  skill as a load-bearing per-phase cross-walk mechanism.

## [4.32.12] - 2026-05-13

Plugin version aligned with conexus 4.32.12. No plugin-side changes
in this release — root-package work is CI fixes (collection-cascade
lint, JSON-parse hardening) and the RDR-111/112/113 architecture
cycle. See root `CHANGELOG.md`.

## [4.32.3] - 2026-05-11

Plugin version aligned with conexus 4.32.3. No plugin-side changes;
the release closes the MinerU config-drift root cause (nexus-oa7r) —
PID file is now canonical, persistent config is no longer touched
by ephemeral auto-restarts. See root ``CHANGELOG.md``.

## [4.32.2] - 2026-05-11

Plugin version aligned with conexus 4.32.2. No plugin-side changes;
the release surfaces MinerU server unreachable state in ``nx doctor``
+ warn-on-fallback in pdf_extractor (nexus-h1jk). See root
``CHANGELOG.md``.

## [4.32.1] - 2026-05-11

Plugin version aligned with conexus 4.32.1. No plugin-side changes;
the release fixes a 4.32.0 migration-registration bug (nexus-m3dp)
that left the RDR-109 Phase 5 ``salient_sentences`` column missing
for users upgrading from 4.31.7. See root ``CHANGELOG.md``.

## [4.32.0] - 2026-05-11

Plugin version aligned with conexus 4.32.0. No plugin-side changes;
the release ships RDR-109 (Honest Local-Mode Naming + Cross-Encoder
Salience, 5 phases), RDR-108 Phase 1c PK migration reland +
``source_path`` column drop + je0b doc_id backfill, an AST chunker
mid-identifier fix, and two CI flake fixes. See root ``CHANGELOG.md``
for the full deltas.

## [4.31.7] - 2026-05-10

Plugin version aligned with conexus 4.31.7. No plugin-side changes;
the release ships a Linux-race fix in
``nx catalog synthesize-log --force`` (skip ``*.db-shm`` during
snapshot copytree). See root ``CHANGELOG.md``.

## [4.31.6] - 2026-05-10

Plugin version aligned with conexus 4.31.6. No plugin-side changes;
the release ships a test-assertion patch that 4.31.5 missed (mirror
of the 4.31.3 deferral flip for je0b). See root ``CHANGELOG.md``.

## [4.31.5] - 2026-05-10

Plugin version aligned with conexus 4.31.5. No plugin-side changes;
the release re-defers the RDR-108 Phase 1c PK migrations that 4.31.4
attempted to reland, but ships the ``_resolve_doc_id`` substrate so
the next reland is a one-line registry change. See root
``CHANGELOG.md``.

## [4.31.4] - 2026-05-10

Plugin version aligned with conexus 4.31.4. No plugin-side changes;
the release re-lands the RDR-108 Phase 1c PK migrations
(``nexus-je0b``) with a companion ``DocumentAspects.upsert``
doc_id resolver that auto-derives doc_id when callers pass empty.
``nexus-ocu9.11`` stays deferred pending a wider refactor of
DocumentAspects read/write methods. See root ``CHANGELOG.md``.

## [4.31.3] - 2026-05-10

Plugin version aligned with conexus 4.31.3. No plugin-side changes;
the release defers ``nexus-ocu9.11`` from the migration registry
pending companion fixes to the runtime upsert + enrich paths. See
root ``CHANGELOG.md``.

## [4.31.2] - 2026-05-10

Plugin version aligned with conexus 4.31.2. No plugin-side changes;
the release ships a migration-ordering fix in the conexus package
that makes ``nexus-ocu9.11`` defer (``MigrationRetry``) when its
prerequisite ``je0b`` hasn't run yet. See root ``CHANGELOG.md``.

## [4.31.0] - 2026-05-10

Plugin version aligned with conexus 4.31.0. No plugin-side changes;
the release ships in the conexus package: RDR-108 Phase 4 read-path
remediation, RDR-096 Phase 5.2 source_path retirement, operator
dispatch qwen-routing promotion, 3 new catalog doctor checks, prose
+ PDF auto-link generators, lazy T3 collection creation, aspects
write-side confidence floor, default-exclude implements-heuristic
from graph traversal, classifier skips minified bundles, and the
Windows winget hint block in ``nx doctor``. See root
``CHANGELOG.md`` for the full breakdown.

## [4.29.2] - 2026-05-09

Plugin version aligned with conexus 4.29.2. No plugin-side changes;
the release ships a Windows-compatibility fix in the conexus
package: every CLI invocation on Windows was failing with
``ModuleNotFoundError: No module named 'fcntl'`` because
``catalog.py``, ``event_log.py``, and ``indexer.py`` each did an
unconditional top-level ``import fcntl`` (Unix-only stdlib module).
Replaced with a cross-platform ``nexus._locking`` shim
(``fcntl.flock`` on POSIX, ``msvcrt.locking`` on Windows). See root
``CHANGELOG.md`` for the full breakdown.

## [4.29.1] - 2026-05-08

Plugin version aligned with conexus 4.29.1. No plugin-side changes;
the release ships in the conexus package: catalog destructive-verb
hardening (cwd bug fix on ``prune-stale``, default-flips on ``gc``
and ``link-bulk-delete``) plus a backup-before-delete safety net
for recovery via the new ``nx catalog undelete`` /
``list-backups`` / ``vacuum-backups`` verbs. RDR-106 filed as the
proper soft-delete architectural answer (follow-up).
See root ``CHANGELOG.md`` for the full breakdown.

## [4.29.0] - 2026-05-08

Plugin version aligned with conexus 4.29.0. No plugin-side changes; the
release ships an internal-architecture refactor in the conexus package:
the 4434-LOC ``catalog.py`` god object is decomposed into a 1683-LOC
facade plus six focused modules (-62% LOC) following the T2Database
domain-store pattern. Public API unchanged. See root ``CHANGELOG.md``
for the full breakdown of the new modules and the supporting test
isolation, regression guard, and shakedown-script fixes.

## [4.28.0] - 2026-05-08

Plugin version aligned with conexus 4.28.0. No plugin-side changes;
the release ships in the conexus package: the new
``nx catalog synthesize-log`` CLI verb (lossless in-place recovery
for catalogs in bootstrap-fallback mode), the ``NX_T1_ISOLATED=1``
precedence fix that lets operators opt into a sealed ephemeral T1
from inside a Claude session, the unified session_id resolution
chain (single source of truth across T1, tier-write telemetry,
and the SessionEnd launcher), and the orphan-multiprocessing-
tracker sweep that closes a chronic POSIX-semaphore-namespace
leak. See root ``CHANGELOG.md`` for the full breakdown.

## [4.27.1] - 2026-05-08

Plugin version aligned with conexus 4.27.1. No plugin-side changes;
the release ships a critical T1 cross-process session_id fix in the
conexus package that restores T1 visibility for every nx-plugin hook
that reads scratch from the shell (`subagent-start.sh`,
`post_compact_hook.sh`, `pre_close_verification_hook.sh`,
`divergence-language-guard.sh`). See root `CHANGELOG.md` for the
full breakdown.

## [4.27.0] - 2026-05-07

Plugin version aligned with conexus 4.27.0. No plugin-side changes;
the release ships the RDR-105 T1 architecture rewrite in the conexus
package: a single hybrid-discovery code path (env passdown for
MCP-dispatched subprocesses + single-writer
`~/.config/nexus/t1_addr.<claude_pid>` for siblings) replacing the
multi-writer session-record machinery that produced six consecutive
bug iterations (#567 / #572 / #574 / #575 / #576 / #579) in seven
days. ~5000 LOC removed from the conexus package. See root
`CHANGELOG.md` for the full breakdown.

## [4.26.8] - 2026-05-07

### Fixed

- **Sequential Thinking imperative in `using-nx-skills/SKILL.md`** — the April 25 trim (PR #320) collapsed the Essential MCP Tools entry from an active imperative to a noun-phrase listing; the May 5 restore (PR #519) targeted `nx_answer` and missed this. Restored the imperative ("use for any non-trivial decision"), the four use-case list (risk assessment back), the workflow recipe (hypothesis → evidence → evaluate → branch or proceed), and the `branchFromThought` param hint. Single line, tighter than pre-trim two-line form. Subagents were unaffected by the regression because `conexus/hooks/scripts/subagent-start.sh` SEQTHINK section was unchanged across the trim. (PR #578)

## [4.26.7] - 2026-05-06

Plugin version aligned with conexus 4.26.7. No plugin-side changes; the release ships a six-phase unified fix in the conexus package that closes the T1 data-loss class escaping three rounds of patches in 4.26.4–4.26.6 (PR #577 closes GH #576 silent data loss + GH #575 watchdog leak), plus an invariant regression scaffold (`tests/test_t1_invariants.py`) so the class cannot re-instantiate silently. See root ``CHANGELOG.md`` for the phase-by-phase breakdown.

## [4.26.6] - 2026-05-06

Plugin version aligned with conexus 4.26.6. No plugin-side changes; the release ships two T1-discovery follow-ups in the conexus package: post-spawn pointer reconciliation when the lifespan races SessionStart (PR #573 closes #572), and watchdog sticky-has-existed flag for the session-file-removed exit (PR #574). See root ``CHANGELOG.md`` for details.

## [4.26.5] - 2026-05-06

Plugin version aligned with conexus 4.26.5. No plugin-side changes; the release ships three fixes in the conexus package: `nx index repo` file-size guard (closes long-deferred #371 OOM + #436 progress halt), T1 raise-loud on missing session file (closes #567 silent write-loss), and `nx catalog list --type` SQL pushdown (#568). See root ``CHANGELOG.md`` for details.

## [4.26.4] - 2026-05-06

Plugin version aligned with conexus 4.26.4. No plugin-side changes; the release ships four fixes in the conexus package: store_list bare-prefix multi-match resolver, plan-matcher verb synonym carve-out, smoke-plan fence-off, and the catalog link-generate deprecation alias. See root ``CHANGELOG.md`` for details.

## [4.26.3] - 2026-05-06

Plugin version aligned with conexus 4.26.3. No plugin-side changes; the release ships twelve fixes in the conexus package, including two load-bearing user-facing fixes: the chromadb 1.5.9 regression that silently disabled session-level plan caching on every ``nx_answer`` call, and the double-JSON-wrapped ``final_text`` on generate-terminal plans that broke every prose-rendering skill. See root ``CHANGELOG.md`` for the full list.

## [4.26.2] - 2026-05-06

Plugin version aligned with conexus 4.26.2. No plugin-side changes; the release ships seven bug fixes plus one prep migration in the conexus package (store_list bare-prefix resolver, catalog list owner-name, search CSV corpus, CLI line-buffering, legacy session.lock cleanup, catalog WAL bound, and a document_aspects.source_uri backfill prerequisite for RDR-096 Phase 5). See root ``CHANGELOG.md`` for details.

## [4.26.1] - 2026-05-06

Plugin version aligned with conexus 4.26.1. No plugin-side changes; the release ships three MCP / runner bug fixes in the conexus package (catalog_search routing, catalog_list filter pushdown, catalog_resolve typed error, plan_run step-progress events). See root ``CHANGELOG.md`` for details.

## [4.26.0] - 2026-05-06

Plugin version aligned with conexus 4.26.0. Ships two plugin-side changes for the tier-discipline observability subsystem:

- **SubagentStart hook AGENT TAG injection**: one line added to the NX_AUTOLINK heredoc reaches every dispatched subagent. The line: ``AGENT TAG: pass agent="<your-role>" to memory_put so nx tier-status slices writes by agent``. Heredoc stays under the 500-byte bash 5.3 deadlock guard (322 → 428 bytes).
- **Per-role agent kwarg in 10 producing-findings agent files**: architect-planner, code-review-expert, codebase-deep-analyzer, debugger, deep-analyst, deep-research-synthesizer, developer, strategic-planner, substantive-critic, test-validator. Each agent's canonical Post-flight ``memory_put`` example now includes its role name baked in.

See root ``CHANGELOG.md`` for the full release notes including the conexus-side telemetry table, CLI surface, and MCP API additions.

## [4.25.4] - 2026-05-06

Plugin version aligned with conexus 4.25.4. No plugin-side changes; the release ships two aspect-worker fixes in the conexus package. See root ``CHANGELOG.md`` for details.

## [4.25.3] - 2026-05-05

Plugin version aligned with conexus 4.25.3. Two prompt-side changes ship with the plugin:

- **10 agent files** + **8 producing skill files**: tightened ``## Pre-flight`` lead now explicitly names the rationalization the using-nx-skills Red Flags table warns about (skipping pre-flight on grounds "the code is the answer / tiers won't help"). ``## Post-flight`` write-back is now audience-aware — T1 ``scratch_put`` added as a first-class write target for sibling agents downstream THIS session (the original 4.25.2 wording omitted T1 entirely from the write-back menu, framing all three tiers as "future sessions"; the live shakeout's sibling-sharing probe confirmed T1 IS the bus for in-session promotion).

The agent / skill changes make rationalizations VISIBLE in the agent's self-report but do NOT prevent them at the prompt-strength tried so far. Honest finding documented in root ``CHANGELOG.md`` for the 4.25.3 release notes; behavioral enforcement is a follow-up.

See root ``CHANGELOG.md`` for the AUTO-LINK observability + nx_answer planner retry fixes that ship in the same release.

## [4.25.2] - 2026-05-05

Plugin version aligned with conexus 4.25.2. Same composed-retrieval guidance from 4.25.1's SubagentStart hook restoration, now reinforced in the agents' and skills' own role descriptions:

- **10 agent files** get ``## Pre-flight (plan reuse + tier check)`` + ``## Post-flight (write-back)`` blocks (architect-planner, code-review-expert, codebase-deep-analyzer, debugger, deep-analyst, deep-research-synthesizer, developer, strategic-planner, substantive-critic, test-validator).
- **8 skill files** get a ``**Tier-aware discipline**`` block (research, research-synthesis, deep-analysis, analyze, query, document, knowledge-tidying, debug).

The 4.25.1 hook signal already drives behavior end-to-end (probes A and B confirmed verb-shape routing → ``nx_answer``, full 3-step AUTO-LINK recipe, and WRITE-BACK persistence). This release ships the same signal in the agents' own voice — redundant by design.

See root ``CHANGELOG.md``.

## [4.25.1] - 2026-05-05

Plugin version aligned with conexus 4.25.1. Two fixes ship together — a catalog-rebuild perf fix (transparent to plugin users) and a plugin-side restoration of behavior-driving signal in the agent-guidance hooks.

The catalog change removes a pre-RDR-104 ``_event_log_covers_legacy()`` O(N) scan from the rebuild dispatch path on catalogs whose event log is already steady-state. Post-write ``Catalog()`` construction on a 460K-event production catalog drops from ~850 ms to ~1 ms; the MCP server's per-tool-call latency floor immediately after any catalog write moves with it. Transparent to plugin users; same MCP surface.

The hook change restores prose that was over-trimmed in commit e2fc2408 (PR #320). Telemetry from 795 session transcripts (10-day pre/post-trim windows) showed agents stopped reaching for composed-retrieval tools after the trim — `nx_answer` use dropped 78%, `plan_search` 90%, `catalog_search` 100%, `store_put` 100% — exactly the tools whose recipes/examples/reasoning had been most condensed. This release restores:

- **``conexus/skills/using-nx-skills/SKILL.md``**: the "ALL analytical questions go through ``nx_answer``" header with verb-shape paragraph and reasoning; tier "when to check" cues; three specific ``search``→``nx_answer`` phrasings in Common Mistakes; the "Findings not stored are findings lost" exhortation; a focused five-row tool-skipping Red Flags table. 5803 chars vs 8681 pre-trim — 33% smaller while restoring the load-bearing content.

- **``conexus/hooks/scripts/subagent-start.sh``**: tier "when to check" cues; verb-shape routing line; WRITE-BACK exhortation; the ``catalog_search → scratch put → store_put`` AUTO-LINK 3-step recipe. Now emits via the documented ``{"hookSpecificOutput": {"hookEventName": "SubagentStart", "additionalContext": "..."}}`` envelope (plain stdout works today per cc-validation scenarios 13a/13b, but the JSON envelope is the explicit contract). All heredoc bodies remain under the 500-byte bash 5.3 deadlock guard. Verified end-to-end via ``tests/cc-validation/scenarios/12_real_nx_subagent.sh``.

See root ``CHANGELOG.md``.

## [4.25.0] - 2026-05-05

Plugin version aligned with conexus 4.25.0. No plugin-specific changes; the underlying conexus library lands RDR-104 (incremental catalog projection rebuild) so steady-state ``Catalog()`` construction after a single write completes in <100 ms instead of ~4 s on a 452K-event log. Transparent to plugin users; same MCP surface. See root ``CHANGELOG.md``.

## [4.24.4] - 2026-05-05

Plugin version aligned with conexus 4.24.4. No plugin-specific changes; the underlying conexus library closes a latent silent-corruption hazard in the catalog consistency-marker write by moving the marker into the rebuild transaction so projection + marker commit atomically. Standalone atomicity fix; the broader incremental-rebuild design (RDR-104, bead nexus-rr0u) builds on this baseline. See root ``CHANGELOG.md``.

## [4.24.3] - 2026-05-05

Plugin version aligned with conexus 4.24.3. No plugin-specific changes; the underlying conexus library closes two per-file ChromaDB-roundtrip blowups in ``nx index repo`` (batched misclassified-chunk prune, pre-built per-collection staleness cache), enriches the catalog-rebuild summary line with trigger file and projection size, and fixes a generator-contextmanager ``finally`` that was swallowing exceptions on the rebuild path. See root ``CHANGELOG.md``.

## [4.24.2] - 2026-05-05

Plugin version aligned with conexus 4.24.2. No plugin-specific changes; the underlying conexus library fixes a slow + silent catalog rebuild path. ``Catalog._ensure_consistent`` now uses FTS5 bulk-load (drops triggers during mass replay, rebuilds the FTS5 index once at the end) and emits a stderr heartbeat every 5 s during long rebuilds. See root ``CHANGELOG.md``.

## [4.24.1] - 2026-05-05

Plugin version aligned with conexus 4.24.1. No plugin-specific changes; the underlying conexus library fixes a silent no-op in ``.nexus.yml`` ``server.ignorePatterns`` matching that caused path-style globs (``docs/papers/**``) to never exclude anything. See root ``CHANGELOG.md`` for the full fix description.

## [4.24.0] - 2026-05-05

Plugin version aligned with conexus 4.24.0. No plugin-specific changes; the underlying conexus library promotes `mineru[all]` from optional to default, replaces silent formula loss with a loud failure, adds `nx doctor --check-mineru`, and cuts CI pytest runtime ~50% per push by marking integration suites and pagination-boundary tests with their existing markers. See root `CHANGELOG.md` for the full release notes.

## [4.23.3] - 2026-05-05

Plugin version aligned with conexus 4.23.3. No plugin-specific changes; the underlying conexus library fixes a misplaced `pipeline_version` stamp gate that was wasting operator embedding budget (`nexus-7yfm`). See root `CHANGELOG.md` for the fix description.

## [4.23.2] - 2026-05-04

Plugin version aligned with conexus 4.23.2. No plugin-specific changes; the underlying conexus library cleans up a misleading `nx doctor` warning against `taxonomy__*` collections (`nexus-l6mz`). See root `CHANGELOG.md` for the fix description.

## [4.23.1] - 2026-05-04

Plugin version aligned with conexus 4.23.1. No plugin-specific changes; the underlying conexus library fixes a release-day SQLite lock contention (`nexus-wehp`) that bit operators running `nx catalog backfill-collections --no-dry-run` while Claude Code was active. See root `CHANGELOG.md` for the full fix description.

## [4.23.0] - 2026-05-04

Plugin version aligned with conexus 4.23.0. Plugin-side updates for the RDR-103 conformant collection-naming arc (`nexus-yqnr.8`): example collection names in `conexus/skills/nexus/SKILL.md` and `conexus/skills/nexus/reference.md` reshaped to the 4-segment form `<content_type>__<owner_id>__<embedding_model>__v<n>` (e.g. `code__nexus-1-1__voyage-code-3__v1`); `conexus/agents/_shared/ERROR_HANDLING.md` carries the same shape for error-recovery surfaces. Operators may still type the short legacy form (`knowledge__topic`) at the `--collection` boundary; `t3_collection_name` auto-promotes before any T3 write. See root `CHANGELOG.md` for the underlying conexus library changes (RDR-101 Phase 4-6 closure, RDR-103 close, chunk-metadata schema reduction, six new operator verbs, five retired migration verbs).

## [4.22.0] - 2026-05-03

Plugin version aligned with conexus 4.22.0. No plugin-specific changes — all of v4.22.0's surface (RDR-101 event-sourced catalog migration through Phase 4, plus the cherry-pick bug-fix tail) is in the underlying conexus library. See root `CHANGELOG.md` for the full release notes.

## [4.21.2] - 2026-04-30

Plugin version aligned with conexus 4.21.2. Refines the v4.21.1 OpenAlex title-validation heuristic after live shakeout: pure Jaccard over-rejected legitimate matches when the source title was a 1-2 token filename derivative. Replaced with an asymmetric rule that accepts short-source single-token matches when the smaller token set is essentially the intersection. Net result on a 15-doc test collection: 6 correct enrichments (up from 3 in 4.21.1) and 1 known false-positive shape (filed as nexus-5cez for follow-up).

## [4.21.1] - 2026-04-30

Plugin version aligned with conexus 4.21.1. Hotfix for the OpenAlex bib enricher citation-DOI poisoning surfaced in v4.21.0 live shakeout (nexus-yy1m). Both DOI / arXiv direct lookup and title-search now validate the returned title against the source title; low-similarity matches return empty (operator audits via the `openalex_title_*_rejected` warnings) instead of stamping a foreign paper's metadata. See root `CHANGELOG.md` for the failure-mode description.

## [4.21.0] - 2026-04-30

Plugin version aligned with conexus 4.21.0. Bib enrichment gains an OpenAlex backend with DOI / arXiv-aware lookup; aspects acquire first-class read verbs; the PDF indexer surfaces silent zero-chunk failures as actionable errors:

- `nx enrich bib --source openalex` adds OpenAlex as an alternative to Semantic Scholar. DOI / arXiv direct-lookup before fuzzy title fallback. Citation links index both `bib_semantic_scholar_id` and `bib_openalex_id`.
- `nx enrich aspects-show <TUMBLER>` and `nx enrich aspects-list <COLLECTION>` are first-class read verbs for inspecting structured aspects. `--missing` inverts to gap detection; `--field` projects a single value.
- `nx index pdf` no longer reports success on zero chunks. PyMuPDF fallback, batch path, and streaming path all raise actionable errors on extraction-or-chunking mismatch.
- `nx dt index` now defaults PDFs to `knowledge__<collection>` (override with `--collection docs__<name>`).
- `nx catalog backfill --from-t3` adds a per-file recovery path; `nx catalog update --source-uri` emits a clean error on unknown scheme instead of leaking a traceback.

See root `CHANGELOG.md` for the full notes.

## [4.20.0] - 2026-04-29

Plugin version aligned with conexus 4.20.0. Closes the cross-project `source_uri` contamination class (nexus-3e4s) and ships an audit-membership sweep tool plus DEVONthink in-app install scripts:

- `nx catalog audit-membership <COLLECTION>` detects per-collection contamination; `--purge-non-canonical` (with `--canonical-home` override) deletes non-canonical entries after a confirmation prompt.
- `nx catalog audit-membership --all-collections` sweeps every physical_collection in one read-only pass and emits a contamination summary, owner-aware so single-home wrong-home collections do not silently pass as clean.
- Register-time and update-time guard against cross-project `source_uri` attribution; relative `file_path` values now anchor on the owning repo's `repo_root` instead of the process CWD. Backfill goes through the same guard.
- `nx dt install-scripts` installs the bundled in-DEVONthink toolbar / menu AppleScript wrappers under `~/Library/Application Scripts/com.devon-technologies.think/Menu/`.
- `NEXUS_CATALOG_ALLOW_CROSS_PROJECT=1` env var as the documented emergency-only escape hatch for the new guard.

See root `CHANGELOG.md` for the full notes.

## [4.19.2] - 2026-04-29

Plugin version aligned with conexus 4.19.2. Bundles six findings from a post-v4.19.1 audit plus the headline #377 fix:

- `nx enrich aspects` now supports `docs__*` collections (Closes #377). `nx catalog update --source-uri` adds a CLI recovery path for stamp failures.
- `nx dt index` forwards `--collection` for `.md` files (was silently dropping the flag), and surfaces stamp failures in the summary line.
- `nx dt open <tumbler>` checks platform before catalog I/O so non-darwin users see `macOS-only` instead of catalog errors.
- `docs/devonthink-smart-rules.md` drift fixed (drift class also addressed in PR #374 for the manual.md sibling), plus an install-path table covering Apple Silicon Homebrew and uv tool install defaults.

See root `CHANGELOG.md` for the full notes.

## [4.19.1] - 2026-04-29

Plugin version aligned with conexus 4.19.1. Two bug fixes from v4.19.0 post-release live shakeout:

- `nx dt index` now stamps `source_uri = x-devonthink-item://<UUID>` and `meta.devonthink_uri` on the catalog entry, restoring RDR-099 AC-1's round-trip promise (PR #376).
- `nx doctor --check-taxonomy` no longer hangs on real-size catalogs: the quadratic `NOT EXISTS` with `OR` query was restructured as `NOT IN (UNION)`, dropping runtime from 30s+ to 0.42s on a 526k-row database (PR #375).

See root `CHANGELOG.md` for the full notes.

## [4.19.0] - 2026-04-29

Plugin version aligned with conexus 4.19.0. RDR-099 ships first-class DEVONthink integration on macOS via a new `nx dt` Click command group (PR #363). Two subcommands: `nx dt index` ingests DT records by selection / tag / group / smart group / UUID, and `nx dt open` round-trips a tumbler or UUID back to DT. New `src/nexus/devonthink.py` selector helpers use sdef-canonical AppleScript dialect (`selected records`, `lookup records with tags`, `parents whose record type is smart group`, `search predicates` PLURAL). Companion docs `docs/devonthink-smart-rules.md` and `tests/e2e/devonthink-manual.md` ship in the same release. Cross-platform CI is unaffected: every test runs on Linux without invoking osascript, and non-darwin invocations refuse with a clear `macOS-only` message. See root `CHANGELOG.md` for the full notes.

## [4.18.2] - 2026-04-29

Plugin version aligned with conexus 4.18.2. Data-loss fix in the underlying CLI: `nx collection reindex` now refuses to delete a store_put-only collection when there's nothing to re-index from (#367); `--force` does not bypass; users are pointed at `nx collection delete` for the explicit-delete path. Plus two CI test-isolation fixes (Python 3.13 attribute strictness + console health template-branch test). See root `CHANGELOG.md` for the full notes.

## [4.18.1] - 2026-04-29

Plugin version aligned with conexus 4.18.1. Internal hardening release: `conexus/hooks/hooks.json` PreToolUse Bash timeout drops 300s → 5s (PR #364), the empty-matcher PostToolUse hook (`hook_telemetry`) is removed entirely (PR #366), and the Python 3.13 multiprocessing flake that hung the v4.18.0 release-job is fixed via spawn start method (PR #365). The `nx doctor --check-hooks` flag is removed (its data source no longer exists). See root `CHANGELOG.md` for the full notes.

## [4.18.0] - 2026-04-29

Plugin version aligned with conexus 4.18.0. Three new builtin plan templates (`hybrid-factual-lookup`, `traverse-then-generate`, `abstract-themes`) ship as `conexus/plans/builtin/*.yml`; the seed loader picks them up on first `nx catalog setup`. New `nx plan disable / enable` admin subcommands plus `nx doctor --check-post-store-hooks` / `--check-aspect-queue` observability flags. Console UI gains an Aspect Queue card on `/health`. RDRs 089, 093, 097, 098 closed. See root `CHANGELOG.md` for the full notes.

## [4.17.0] - 2026-04-28

Plugin version aligned with conexus 4.17.0. No plugin-level functional changes. The catalog backend gains the `x-devonthink-item://` URI scheme (`nexus-bqda`) and DT-aware `nx catalog remediate-paths` (`nexus-srck`) — see root `CHANGELOG.md` for details.

## [4.16.1] - 2026-04-27

Plugin version aligned with conexus 4.16.1. No plugin-level functional changes. Hotfix release for `nx index md` / `nx index pdf` silently returning 0 chunks when credentials were unset — see root `CHANGELOG.md` for the local-embedder fallback (PR #338) + cloud-mode error path (PR #337) details. Closes #336.

## [4.15.1] - 2026-04-26

Plugin version aligned with conexus 4.15.1. No plugin-level functional changes. Documentation-only point release: the root `README.md` now opens with the new Tensegrity blog posts (Post 0 *How I actually use Nexus*, Post 00 *Installing Nexus*) as the recommended on-ramp ahead of Post 1 *Nexus by Example*, and the header image is the series establishing shot. See root `CHANGELOG.md` for full notes.

## [4.15.0] - 2026-04-26

Plugin version aligned with conexus 4.15.0. No plugin-level functional changes. See root `CHANGELOG.md` for the metadata schema rationalisation arc: `make_chunk_metadata` factory unifying every indexer's chunk-metadata write, `section_type` populated on PDFs (was hardcoded empty since the chunker was written), `source_title -> title` collapse, `expires_at -> indexed_at + ttl_days` swap with new `is_expired` helper, the new `nx catalog remediate-paths` command for repairing basename and ghost file_paths in production catalogs, and the cargo cleanup that restored `bib_semantic_scholar_id` to the schema after discovering normalize() had been silently dropping the marker that drives `nx enrich`'s skip-already-enriched logic.

## [4.14.2] - 2026-04-26

Plugin version aligned with conexus 4.14.2. The SessionStart hook output line for the enrichment surface is updated for the new `nx enrich` subcommand structure: `nx enrich bib COLLECTION` (Semantic Scholar) | `nx enrich aspects COLLECTION` (RDR-089 structured aspects). See root `CHANGELOG.md` for the RDR-089 deliverable: document-grain post-store hook chain, async aspect-extraction worker, T2 `document_aspects` + `aspect_extraction_queue` stores, the new `nx enrich aspects` CLI, and the retirement of the RDR-037 four-database migration probe.

## [4.14.1] - 2026-04-25

Plugin version aligned with conexus 4.14.1. No plugin-level functional changes. See root `CHANGELOG.md` for the RDR-095 deliverable: post-store hook framework batch contract, symmetric fire on every storage event, and T2 schema migration adding `batch_doc_ids` + `is_batch` columns to `hook_failures`.

## [4.13.0] - 2026-04-25

Plugin version aligned with conexus 4.13.0. No plugin-level functional changes. See root `CHANGELOG.md` for the RDR-094 Phase F deliverable: the `NEXUS_MCP_OWNS_T1` env-var gate is removed entirely, nx-mcp's lifespan unconditionally owns chroma's lifecycle. Net source diff -283 lines.

## [4.12.1] - 2026-04-25

Plugin version aligned with conexus 4.12.1. No plugin-level functional changes. See root `CHANGELOG.md` for the 4.12.0 shakeout fix: `mcp_server_crashed` events on clean shutdowns were a SystemExit race between stdin EOF and SIGTERM, fixed by switching the signal handler to `os._exit` and adding a sticky in-flight flag that short-circuits re-entrant shutdown calls.

## [4.12.0] - 2026-04-25

Plugin version aligned with conexus 4.12.0. Two SessionEnd changes ship from RDR-094 Phase C: the `nx hook session-end-detach` fallback is dropped from `hooks.json` (it raced the same cold-start window the `nx-session-end-launcher` exists to solve, so falling back to it on launcher failure was a footgun), and the launcher's grandchild now dispatches to `hooks.session_end_flush` instead of `hooks.session_end`. Storage-only flush stays in the hook path; chroma teardown is owned by the t1_watchdog sidecar (dual-watch under the new default `NEXUS_MCP_OWNS_T1=on`). SessionEnd timeout drops from 5s to 3s: sub-second flush means a wedged hook is reaped faster. See root `CHANGELOG.md` for the full RDR-094 Phase 4 surface (default-on flag flip, T1 race retry, watchdog logging, `nx doctor --check-mcp-logs`).

## [4.11.1] - 2026-04-24

Plugin's SessionEnd hook switched from `nx hook session-end-detach` to `nx-session-end-launcher` (with a fallback to the old path for mixed-version installs). The launcher double-forks before any `nexus.*` module loads — cold-start time 256ms vs the 2s `nx hook session-end-detach` took, closing the race against Claude Code's shutdown SIGTERM that surfaced in the 4.11.0 shakeout. Graceful session cleanup now runs on close instead of being deferred to the next SessionStart's sweep. See root `CHANGELOG.md` for the full post-mortem.

## [4.11.0] - 2026-04-24

Plugin version aligned with Nexus CLI 4.11.0. No plugin-level skill or hook changes. See root `CHANGELOG.md` for the three new `operator_*` tools shipped under RDR-088 Phases 1+2 (`filter`, `check`, `verify`) plus the `nx memory get` prefix-match ergonomics fix and the T1 chroma leak fix for session-UUID rollover (nexus-886w) that closes the last gap in the 4.10.3 three-layer defense.

## [4.10.3] - 2026-04-23

Plugin's `SessionEnd` hook now calls `nx hook session-end-detach` (timeout 5s) instead of `nx hook session-end` (timeout 10s). The detach variant double-forks into a daemonized grandchild that survives Claude Code's shutdown SIGTERM, so per-session ChromaDB servers and tmpdirs actually get cleaned up. See root `CHANGELOG.md` for the full three-layer defense (watchdog sidecar + detached SessionEnd + liveness-based SessionStart sweep) that closes the leak, and for the upstream bug context (anthropics/claude-code #41577 / #17885) that motivated userspace daemonization.

## [4.10.2] - 2026-04-23

Plugin version aligned with Nexus CLI 4.10.2. No plugin-level functional changes. See root `CHANGELOG.md` for the 4.10.1 shakeout follow-ups: the operator-input arg rename for pre-hydrated steps and the builtin-bindings backfill migration for upgraded installs.

## [4.10.1] - 2026-04-23

Plugin version aligned with Nexus CLI 4.10.1. No plugin-level functional changes. See root `CHANGELOG.md` for the 4.10.0 shakeout fixes: the `nx_answer_runs` telemetry write path, the seed-loader binding-list gap, and the `_retire_legacy_operation_shape_plans` migration that retires the legacy `operation` / `params` shape rows RDR-092 Phase 0a left in place.

## [4.10.0] - 2026-04-23

Verb-skill wording rewrite: the five verb skills (`/conexus:research`, `/conexus:review`, `/conexus:analyze`, `/conexus:debug`, `/conexus:document`) and `/conexus:query` flip from descriptive ("Routes through `nx_answer`") to imperative ("You MUST call `nx_answer`"), matching the existing `brainstorming-gate` pattern agents already respect. Each skill gains a "When direct `search` is fine" carve-out for single-corpus keyword lookups so the imperative doesn't push retrieval-only questions through the slower path. Anti-patterns in every verb skill now cite composition (not a blanket "analytical") as the deciding factor. `using-nx-skills`'s common-mistakes table adds three mappings from `mcp__plugin_conexus_nexus__search(analytical-question)` anti-patterns to correct `mcp__plugin_conexus_nexus__nx_answer` shapes — full MCP prefix throughout, no short-form syntax. Combined with the operator-bundling latency work shipped in the root `CHANGELOG.md`, `nx_answer` is now fast enough (and loudly enough routed) to close the 6,537:0 usage deficit between direct `search` calls and `nx_answer` invocations observed over the prior 6 days. See root `CHANGELOG.md` for the operator-bundle feature and the `plans.use_count` telemetry wiring.

## [4.9.13] - 2026-04-23

Plugin version aligned with Nexus CLI 4.9.13. No plugin-level functional changes. See root `CHANGELOG.md` for the RDR-092 match-text rollup, the wheel-packaging fix that now ships `conexus/plans/*.yml` as importable package data (so installed CLIs find the YAMLs from any cwd), and the test-suite tightening that cut the unit run from 12:31 to 8:02.

## [4.9.11] - 2026-04-23

Adds a Layer 1 gap-structure pre-check to `/conexus:rdr-gate` so the `#### Gap N: <title>` requirement in Problem Statements is caught at gate time, not at close. Same regex and post-65 grandfathering the close skill already uses. `--skip-gaps` is the audit-trail override. Template and `rdr-create` SKILL both name both enforcement points so authors see "gate will block" during drafting. See root `CHANGELOG.md` for the RDR-091 retrofit that motivated the fix.

## [4.9.10] - 2026-04-23

Plugin version aligned with Nexus CLI 4.9.10. No plugin-level functional changes. See root `CHANGELOG.md` for the post-4.9.9 hardening arc (GitHub #249 / #250 / #251 / #252 / #253) shipped in this release — `nx catalog verify`, the `hook_failures` observability table, `nx doctor --check-taxonomy`, the `split → label` next-step hint, and the catalog-store-hook log fix.

## [4.9.9] - 2026-04-22

Plugin version aligned with Nexus CLI 4.9.9. No plugin-level functional changes. See root `CHANGELOG.md` for the store_put oversized-raise fix (nexus-akof, GH #244), inline-planner `author=` hint (nexus-sgrg), and the kxez / gwhy taxonomy fixes that did not make the 4.9.8 PyPI artifact.

## [4.9.8] - 2026-04-22

No plugin-side changes; version bumped for marketplace parity. See root `CHANGELOG.md` for the three MCP fixes + scratch get diagnostics (nexus-3o3t) and two-sided `operator_compare` for cross-corpus DAGs (nexus-km5i) shipped in this release.

## [4.9.6] - 2026-04-22

Plugin version aligned with Nexus CLI 4.9.6. No plugin-level functional changes. See root `CHANGELOG.md` for the RDR-091 scope-aware plan matching feature and critic / case follow-ups.

## [4.9.5] - 2026-04-21

No plugin-side changes; version bumped for marketplace parity. See root `CHANGELOG.md` for the doctor empty-collection transparency change (nexus-obp2).

## [4.9.4] - 2026-04-20

No plugin-side changes; version bumped for marketplace parity. See root `CHANGELOG.md` for the six CLI fixes (nexus-43pq) shipped in this release.

## [4.9.3] - 2026-04-20

### Added

- **Explicit `CLAUDE_PLUGIN_ROOT` env export in `conexus/.mcp.json`** for the `nexus` and `nexus-catalog` MCP servers. Without this, `${CLAUDE_PLUGIN_ROOT}` is only available for path substitution at config-parse time; the spawned MCP server itself wouldn't see it as an env var. Now `nx-mcp` and `nx-mcp-catalog` can `os.environ.get("CLAUDE_PLUGIN_ROOT")` reliably — used by the new plugin↔CLI version drift check on the Python-package side (see root `CHANGELOG.md`).

## [4.9.2] - 2026-04-20

### Added

- **`engines.python: ">=3.12"`** in `conexus/.claude-plugin/plugin.json` — declares the runtime requirement at the manifest layer (informational; Claude Code itself doesn't enforce, but tools and humans reading the manifest now see it).
- **`conexus/hooks/scripts/_run_python_hook.sh`** — Python launcher that probes `python3.13` then `python3.12` via `command -v` before falling back to plain `python3`. Lets a user with Homebrew Python and an older `/Library/Frameworks/Python.framework/.../python3` still hit the right interpreter without PATH gymnastics.
- **Section 5 in `/conexus:nx-preflight`** — bash check for `npx` with FAIL status if missing. Previously preflight claimed to "verify all plugin dependencies are present" but didn't check Node, so `npx`-spawned MCP servers (`sequential-thinking`, `context7`) silently failed at first tool call.

### Fixed

- **All five Python hook scripts now declare `from __future__ import annotations` and a `sys.version_info < (3, 12)` runtime guard.** Three of them (`session_start_hook.py`, `rdr_hook.py`, `t2_prefix_scan.py`) used PEP 604 union annotations (`str | None`) without the future import, so they refused to parse on system Python <3.10. The runtime guard exits cleanly with brew/apt/uv install hints instead of an opaque parser failure when Python is too old.
- **`hooks/hooks.json` Python-hook command lines route through `_run_python_hook.sh`** instead of bare `python3` — see Added above.
- **Bullet separators in `using-nx-skills/SKILL.md` "Going deeper" section** — minor doc polish.

### Notes

- v4.9.1's "atexit-based fallback in `start_t1_server`" is **withdrawn** as of v4.9.2 (Python-package side; see root `CHANGELOG.md`). The atexit fired in the wrong process and killed every chroma server right after spawn, silently breaking T1 across all conversations on 4.9.1. The `SessionEnd` hook re-registration from v4.9.1 (this changelog) is correct and remains in effect.

## [4.9.1] - 2026-04-20

### Fixed
- **`SessionEnd` hook re-registered in `hooks/hooks.json`** — retracts the
  v1.10.1 removal. The "T1 server stops with process tree" reasoning was
  wrong: chroma is intentionally spawned with `start_new_session=True`
  (so `safe_killpg` reaches its multiprocessing workers and avoids
  POSIX-named-semaphore exhaustion — beads nexus-dc57 / nexus-ze2a),
  which detaches it from the terminal's process group. Removing the
  hook removed the only thing that ever killed it; symptom was up to
  43 leaked `chroma run …nx_t1_*` processes per machine, oldest 2+ days
  old, accreting tmpdirs in `/var/folders/.../T/nx_t1_*` indefinitely.
  The cancellation-during-teardown error noted in v1.10.1 is now
  suppressed via `|| true` on the hook command.
- **`atexit`-based fallback in `start_t1_server`** (`src/nexus/session.py`) —
  registers `stop_t1_server(pid)` so the chroma child is reaped even when
  the SessionEnd hook never fires (harness teardown, OOM, terminal SIGHUP
  swallowed by the new-session boundary). Idempotent against already-dead
  PIDs.

### Changed
- **`using-nx-skills` SKILL.md trimmed by 110 lines** — removed the
  `Process Flow` graphviz block (was rendering as a 13.5KB token wall in
  the SessionStart hook output) and the `Skill Directory` table (was
  re-enumerating skills the harness already dispatches from each skill's
  description metadata, drifting out of sync over time). No behavioural
  change.

## [4.9.0] - 2026-04-19

Plugin version aligned with conexus 4.9.0. No plugin-level functional
changes (no new skills, agents, hooks, or slash commands). The arc
this release covers is entirely in the `nexus` Python package — see
the root CHANGELOG: `nx doctor --check-quotas` pre-flight diagnostic
(nexus-c590), `nx index --debug-timing` per-stage intra-file timing
breakdown (nexus-7niu scaffold + prose/PDF extension), the
`nx collection health` chunk-count-from-T3 data-integrity fix
(nexus-39zi live-shakeout finding), and the E2E tmux harness
remediation PR.

## [4.8.0] - 2026-04-18

Plugin version aligned with conexus 4.8.0. No plugin-level functional
changes (no new skills, agents, hooks, or slash commands). The arc this
release covers is entirely in the `nexus` Python package — see the root
CHANGELOG for the full story: `nexus-vatx` ingest-observability
surfaces (retry visibility, post-processing phase markers, ETA ticker,
retry-time summary), collection-management surfaces (delete cascade,
`nx collection rename`, `source_mtime`, `nx collection audit --live`),
`nx taxonomy validate-refs` proximity fix (nexus-7ay), plus a 17-finding
review-remediation sweep (3 Critical + 14 Important + suggestions)
across the retry, catalog, collection-audit, and safe-killpg surfaces.

## [4.7.0] - 2026-04-18

Plugin version aligned with conexus 4.7.0. No plugin-level functional
changes (no new skills, agents, hooks, or slash commands). See root
CHANGELOG for the full arc: RDR-086 chash span surface (Phases 1–5),
codebase-wide review remediation (29 findings across Critical /
Important / Suggestion tiers), and the `NEXUS_CONFIG_DIR` isolation
refactor that routes every ~/.config/nexus path through a canonical
helper.

## [4.6.5] - 2026-04-18

Plugin version aligned with conexus 4.6.5. No plugin-level functional
changes. See root CHANGELOG for the PDF extractor `on_page` replay
fix in the MinerU-failed fallback path (nexus-7ne1).

## [4.6.4] - 2026-04-18

Plugin version bump alongside conexus 4.6.4. See root CHANGELOG for
the POSIX-semaphore leak root-cause fix (nexus-ze2a + nexus-dc57)
and the new `nx doctor --check-resources` probe.

## [4.6.3] - 2026-04-17

Plugin version bump alongside conexus 4.6.3. See root CHANGELOG for
the dimension-mismatch skip-and-warn guard in `T3Database.search`
(issue #190 follow-up).

## [4.6.2] - 2026-04-17

Plugin version bump alongside conexus 4.6.2. See root CHANGELOG for
the issue #190 `plans(verb)` index crash fix on pre-4.4.0 DBs.

## [4.6.1] - 2026-04-17

Plugin version bump alongside conexus 4.6.1. See root CHANGELOG for
the RDR-087 review follow-ups: typed telemetry accessor on the hot
path and the `search_telemetry.dropped_count` → `kept_count` schema
rename migration.

## [4.6.0] - 2026-04-17

Plugin version bump alongside conexus 4.6.0. See root CHANGELOG for
RDR-087 Phase 2: `search_telemetry` table + migration, hot-path
writes from `search_cross_corpus`, `telemetry.*` opt-out config, and
`nx doctor --trim-telemetry` retention command.

## [4.5.3] - 2026-04-17

Plugin version bump alongside conexus 4.5.3. See root CHANGELOG for
the analytical-tool timeout raise and the T3 bare-constructor
credential fallback.

## [4.5.2] - 2026-04-17

Plugin version bump alongside conexus 4.5.2. See root CHANGELOG for
the nexus-51j case-insensitive RDR-file-glob fix in `{{rdr:…}}`
token resolution.

## [4.5.1] - 2026-04-17

Follow-up bug fix bundled with conexus 4.5.1. See root `CHANGELOG.md`.

## [4.5.0] - 2026-04-17

Plugin version bumped to track the `nx doc` command group shipped with
RDR-082 (doc-build tokens) and RDR-083 (corpus-evidence tokens). See the
root `CHANGELOG.md` for the full release notes covering RDR-082 / 083 /
084 / 085 implementations, RDR-086 draft filing, and the nexus-lub /
nexus-9ji bug fixes.

### Added

- **`nx doc render`** — resolve `{{bd:…}}` / `{{rdr:…}}` tokens in
  markdown against bead DB + RDR frontmatter. Fail-loud default;
  `--allow-unresolved` preserves literal tokens.
- **`nx doc validate`** — same engine, no emit, non-zero on unresolved.
- **`nx doc check-grounding`** — citation-coverage report
  (chash-shaped / prose / bracket counts + ratio).
- **`nx doc check-extensions`** — `[experimental]` — flags doc chunks
  that don't project into a primary-source collection.

### Changed

- `nx collection delete` now reports taxonomy-cascade counts
  (topics / assignments / links / meta).
- `nx index pdf --force` now works end-to-end against a partial prior
  ingest — wipes pipeline.db state + T3 orphan chunks pre-flight.

## [4.4.1] - 2026-04-16

### Fixed

- **Auto-approval allow list** — `conexus/hooks/scripts/auto-approve-nx-mcp.sh` was shipped with the 4.3.x tool surface. Added the 11 MCP tools introduced in 4.4.0 (`nx_answer`, `nx_tidy`, `nx_enrich_beads`, `nx_plan_audit`, `traverse`, `store_get_many`, 5 `operator_*`). Anyone running 4.4.0 from the marketplace saw a permission prompt on every call; 4.4.1 silences them.
- **SubagentStart operators guidance** — the "Analytical Operators" block was still telling subagents to `Agent` tool dispatch to the removed `analytical-operator` agent. Replaced with the 5 `operator_*` MCP tool signatures and a pointer to `nx_answer` for plan-matched multi-step retrieval.
- **`nexus` skill** — `SKILL.md` common-operations block was missing every tool added in 4.4.0. Rewrote to include `nx_answer`, `traverse`, `store_get_many`, the 5 operators, and the 3 hygiene tools, plus a "When to reach for each" guide. `reference.md` gained full entries for the same 11 tools; tool count corrected (15 → 26).
- **`_shared/README.md`** — "All 15 agents" updated to reflect the post-RDR-080 shape (13 agents = 10 active + 3 MCP-tool redirect stubs).

## [4.4.0] - 2026-04-16

### Added

- **9 RDR-078 verb skills** — `research`, `review`, `analyze`, `debug`, `document`, `plan-author`, `plan-inspect`, `plan-promote`, `plan-first`. Each calls `nx_answer(dimensions={"verb": <skill>})` so the plan-match gate narrows to templates of the appropriate verb. Picks up the record step (`nx_answer_runs` T2 table) automatically.
- **`/conexus:query` slash command** — pointer to `mcp__plugin_conexus_nexus__nx_answer`. Replaces the `query-planner` + `analytical-operator` agents from RDR-042.
- **`/conexus:pdf-process` command file** — pointer to `nx index pdf` CLI. Replaces the `pdf-chromadb-processor` agent.
- **Builtin plan templates** — `conexus/plans/builtin/*.yml` (9 scenario templates) + `conexus/plans/dimensions.yml` (dimension registry). Seed on `nx catalog setup`.
- **"Retrieval preference (RDR-080)" block** in all 10 active agents — recommends `nx_answer` for multi-source retrieval; keeps direct `search()` / `query()` appropriate for single-step scoped lookups.
- **Plugin-runtime validation suite** (`scripts/validate/09-plugin-runtime.py`) — runtime exercise of all 43 skills + 13 agents via `claude -p` with schema-aware assertions.

### Changed

- **Three agents are now 40-line stubs** — `knowledge-tidier.md`, `plan-auditor.md`, `plan-enricher.md` direct callers at `nx_tidy` / `nx_plan_audit` / `nx_enrich_beads` MCP tools respectively (RDR-080). Stubs remain in the registry so legacy dispatch references don't break; new code should invoke the MCP tool directly.
- **`registry.yaml`** — `agents:` 16 → 13 (removed `query-planner`, `analytical-operator`, `pdf-chromadb-processor`); `standalone_skills:` 11 → 24 (added 9 verb skills + 4 pointer skills). `model_summary` updated. Pipelines `feature` and `research` replace agent steps with MCP-tool invocations.

### Docs

- Ported from feature branch: `docs/plan-authoring-guide.md`, `docs/catalog-link-types.md`, `docs/catalog-purposes.md`, 3 implementation-plan references under `docs/plans/`.
- RDR index updated with RDR-081 (closed), RDR-082/083/084/085 (drafts).

## [4.3.2] - 2026-04-15

Plugin version aligned with Nexus CLI 4.3.2. No plugin-level functional changes.

## [4.3.1] - 2026-04-15

Plugin version aligned with Nexus CLI 4.3.1. No plugin-level functional changes.

## [4.3.0] - 2026-04-14

Release tracks the conexus CLI 4.3.0 RDR-077 projection-quality work. No new plugin skills, commands, or hooks; the version bump keeps `marketplace.json` aligned with the CLI so users on the matching CLI see the correct plugin version.

## [4.2.2] - 2026-04-14

(v4.2.1 was tagged but never published due to a CLI test failure. v4.2.2 supersedes it.)

### Fixed

- **SessionStart hook fallback for old CLI**: when `nx upgrade --auto` fails (CLI < 4.2.0 doesn't have the upgrade command), the hook now prints `conexus plugin requires conexus >= 4.2.0 — run: uv tool upgrade conexus` to stderr instead of the raw Click error.

## [4.2.0] - 2026-04-14

### Added

- **`nx upgrade --auto` SessionStart hook**: runs T2 schema migrations silently on every Claude Code session start (RDR-076)
- **RDR close gate heading normalization**: the close-time gap gate now accepts both `## Problem` and `## Problem Statement` heading variants; gap regex broadened to `^#{3,5} Gap \d+:` (accepts h3–h5)
- **`nx:rdr-create` skill** documents both heading variants and broadened gap regex format

### Changed

- **`nx:rdr-gate` SKILL.md**: Layer 1 structural validation now lists heading variants with `/` separator (`Problem / Problem Statement`, `Proposed Solution / Proposed Design / Decision`, `Implementation Plan / Approach / Steps / Phases`, `Finalization Gate / Success Criteria`) and includes explicit "do NOT silently skip" instruction

## [4.1.2] - 2026-04-13

### Fixed

- SubagentStart hook now actually injects the L1 knowledge map into subagent context (was emitting raw bash code due to quoted heredoc)

## [4.1.1] - 2026-04-13

Plugin version aligned with Nexus CLI 4.1.1. No plugin-level functional changes.

## [4.1.0] - 2026-04-13

### Added

- SessionStart hook injects L1 project knowledge map (topic summary) at session start
- Subagent start hook injects per-repo L1 context into child agents
- Query sanitizer active on MCP `search` and `query` tools (transparent — no plugin config needed)

## [4.0.3] - 2026-04-13

Plugin version aligned with Nexus CLI 4.0.3. No plugin-level functional changes.

## [4.0.0] - 2026-04-13

### Added

- `topic` parameter on `search` MCP tool for topic-scoped search
- Topic boost and grouping active on both `search` and `query` MCP tools
- `taxonomy_assign_hook` registered at server startup for incremental topic assignment
- Agent context protocol updated with topic-scoped search examples
- Session start hook mentions `topic=` parameter in search description
- Subagent start hook documents `topic=` in search signature
- Query planner skill includes topic-scoped routing option

### Changed

- `search` MCP tool description updated for topic grouping and boost
- `query` MCP tool now passes taxonomy for boosted ranking
- `store_put` triggers post-store hook for automatic topic assignment

## [3.9.3] - 2026-04-11

Agent model defaults restored to v3.9.1 originals after clean eval
showed haiku fails cold on complex tasks. Model Selection tables from
3.9.2 retained for per-task downgrade when appropriate.

### Fixed

- 4 agents restored to opus: debugger, deep-analyst, architect-planner,
  strategic-planner
- 8 agents restored to sonnet: substantive-critic, code-review-expert,
  plan-auditor, plan-enricher, test-validator, codebase-deep-analyzer,
  deep-research-synthesizer, query-planner
- 2 agents unchanged at haiku: knowledge-tidier, pdf-chromadb-processor
- Model Selection tables retained in 7 skills for per-task downgrade

## [3.9.3] - 2026-04-11

Agent model defaults recalibrated. Clean eval (no T2 injection) against
ART RDR-073 showed haiku fails on complex architectural critique. Six
agents restored to sonnet; three mechanical agents stay haiku. Escalation
tables in skills unchanged — opus remains an explicit escalation.

### Fixed

- substantive-critic: haiku → sonnet (can't hold dimensional thread cold)
- plan-auditor: haiku → sonnet (same reasoning class)
- deep-research-synthesizer: haiku → sonnet (multi-source synthesis)
- code-review-expert: haiku → sonnet (needs to understand intent)
- codebase-deep-analyzer: haiku → sonnet (architecture patterns)
- query-planner: haiku → sonnet (plan decomposition)

## [3.9.2] - 2026-04-11

Dynamic model selection: all 16 agents lowered to cheapest viable
default (haiku or sonnet). Skills include Model Selection tables
guiding when to escalate via Agent tool `model` parameter. No opus
defaults remain — opus is an explicit escalation for complex tasks.

### Changed

- 8 agents default haiku (was sonnet): substantive-critic, code-review-expert,
  plan-auditor, test-validator, codebase-deep-analyzer, plan-enricher,
  query-planner, deep-research-synthesizer
- 4 agents default sonnet (was opus): debugger, deep-analyst,
  architect-planner, strategic-planner
- 7 skills gain Model Selection tables: substantive-critique, debugging,
  deep-analysis, research-synthesis, code-review, architecture,
  strategic-planning

## [3.9.1] - 2026-04-11

Patch: code-verification gate for the RDR audit methodology, RDR-066
composition probe catch demonstration, and RDR housekeeping.

### Fixed

- **`skills/rdr-audit/SKILL.md`**: added mandatory code-verification gate
  for PARTIAL and SCOPE-REDUCED audit verdicts. The audit read RDR text
  (success criteria checkboxes) but not code — producing false-positive
  SCOPE-REDUCED on RDR-056 when all 4 features had shipped. The gate
  requires Grep spot-checks against the source before any non-CLEAN
  verdict. Canonical prompt bumped to v1.2 (T2
  `nexus_rdr/067-canonical-prompt-v1`).

### Changed

- **RDR-066 Phase 5a proven**: synthetic composition probe catch test
  demonstrated end-to-end FAIL→catch→attribution cycle (10-dim vs 5-dim
  mismatch correctly attributed to specific dependency beads).
- **RDR-067 CA-1 verified**: two independent audit runs against nexus
  confirmed the canonical prompt generalizes beyond ART. CA-2 partially
  verified (2/4 overlapping verdicts agree, calibration drifts on severity).
- **RDRs closed**: 057 (implemented), 061 (implemented), 062 (implemented),
  065 (status flip), 068 (won't-ship — reduces to formal verification).
  README index updated for 057-069.

## [3.9.0] - 2026-04-11

Plugin release: RDR-067 (Cross-Project RDR Audit Loop) Phase 2 of the
4-RDR silent-scope-reduction remediation. Ships the `nx:rdr-audit`
skill + management subcommands, cross-project incident template,
scheduling asset templates, and softens six research-class agents to
honor relay-specified storage targets.

### Added

- **`skills/rdr-audit/SKILL.md`** new skill: wraps the RDR-067 canonical
  audit prompt (T2-pinned at `nexus_rdr/067-canonical-prompt-v1`) as a
  one-command feedback loop. Dispatches `deep-research-synthesizer`
  with the substituted prompt, parses the verdict (VERIFIED /
  PARTIALLY VERIFIED / INCONCLUSIVE / FALSIFIED), and persists findings
  to T2 `rdr_process/audit-<project>-<date>`. Phase 2a invariants:
  transcript mining is non-delegatable to subagents (main session must
  pre-gather before dispatch); skill body owns `memory_put` persistence;
  current-project derivation via `git remote` → pwd → user-prompt
  precedence chain.
- **Management subcommands** on `rdr-audit`: `list` / `status` /
  `history` / `schedule` / `unschedule` with explicit read-only vs
  print-only safety split. Read-only commands shell out to
  `launchctl list` / `crontab -l` / `memory_search` / `memory_get` only
  with zero state mutation. Print-only commands render platform install
  templates for user review — they never execute `launchctl load`,
  `launchctl unload`, plist file writes, or crontab edits.
- **`commands/rdr-audit.md`** slash command with project-name
  derivation, evidence pre-scoping (worktree + transcript directory
  detection), and subcommand safety classification.
- **`resources/rdr_process/INCIDENT-TEMPLATE.md`** cross-project
  incident filing template: 6 frontmatter fields + 8 narrative
  sections. `drift_class` enum (`unwiring` / `dim-mismatch` /
  `deferred-integration` / `other`) exactly matches the canonical
  audit prompt's sub-pattern taxonomy so sibling project filings
  aggregate without translation.
- **Scheduling templates** (`scripts/cron-rdr-audit.sh` + plist + crontab
  + READMEs) for periodic 90-day audits via local cron/launchd.
- **Tests**: `tests/test_rdr_audit_skill.py` (46 tests),
  `tests/test_rdr_audit_scheduling.py` (29 tests),
  `tests/test_rdr_audit_incident_template.py` (16 tests).

### Changed

- **Research-class agent persistence directives softened to honor relay
  targets.** Six agents (`deep-research-synthesizer`, `deep-analyst`,
  `codebase-deep-analyzer`, `architect-planner`, `debugger`,
  `strategic-planner`) previously enforced "MUST store to T3 via
  `store_put` BEFORE returning" via primary directive + `<HARD-GATE>`
  block. Now: "MUST persist ... unless the dispatching relay specifies
  an alternative storage target (T2 `memory_put` or T1 `scratch`) in
  Input Artifacts, Deliverable, or Operational Notes". Default to T3
  when the relay is silent (preserves auto-linker + catalog graph
  behavior for `/conexus:research`, `/conexus:deep-analysis`, etc.).

## [3.8.5] - 2026-04-11

Plugin release: RDR-066 (Composition Smoke Probe at Coordinator Beads)
Phase 1 of the 4-RDR silent-scope-reduction remediation. Ships the
plan-enricher coordinator detection + the new composition-probe skill.

### Added

- **`agents/plan-enricher.md` coordinator detection**: per-bead walk
  now reads `bd show <id> --json` (was `bd show <id>`) and counts
  blocking dependencies. When `≥ 2`, the bead is tagged
  `metadata.coordinator=true` via `bd update --metadata`, a
  `/conexus:composition-probe <id>` instruction is appended to the enriched
  bead description, and a post-write verification step asserts the
  tag persisted. Verification failure surfaces a WARNING to the user
  explicitly — no silent drops.
- **`skills/composition-probe/SKILL.md`** new skill: reads coordinator
  bead + dependencies, dispatches general-purpose subagent with a
  pinned prompt to generate a 30-50 line composition smoke test,
  runs it via project-native test runner, reports PASS or FAIL with
  bead-level attribution. Read-only tool budget (Read + Grep + Glob
  only) per Phase 1a CA-1 verification — Nexus and ART coordinator
  targets use `Any` at injection boundaries with runtime dict-key
  contracts, so Serena symbol resolution is not required.
- **Coordinator Convention** section added to the plan-enricher
  agent prompt header — documents what a coordinator is, how the
  fallback detection heuristic works, what the tag enables downstream
  (probe dispatch), and why full CA-5 method-ownership lookup is
  deferred (cost + scope: Phase 1b verified CA-5 full would not
  improve catch rate on the historical target set).

### RDR

- RDR-066 Phase 1 shipped. Phase 0 (RDR-069) shipped in 3.8.3. Catch
  ceiling is 3/4 historical ART incidents (RDR-073, RDR-075, RDR-031
  are in-scope inter-bead composition failures; RDR-036 is an
  intra-class failure mode that re-attributes to RDR-068 dimensional
  contracts).

## [3.8.4] - 2026-04-11

Plugin release: surgical close-time reindex for the rdr-close skill,
paired with a CLI extension to `nx index rdr` that enables
single-file scoping. Both fixes ship together because the skill
change depends on the CLI change.

### Added

- **`nx index rdr <file.md>`** — single-file scoping. The command now
  accepts either a repo directory or a single `.md` file. File-mode
  resolves the repo root via `git rev-parse --show-toplevel` and
  writes to the same `rdr__{basename}-{hash8}` collection as the
  directory-mode invocation. This is the form used at rdr-close time
  when only one RDR changed.

### Fixed

- **`skills/rdr-close/SKILL.md` reindex step** — previously ran
  `nx index rdr` (no argument, whole-corpus walk) unconditionally in
  all three close flows (Implemented Step 4.4, Reverted/Abandoned
  Step 5, Superseded Step 3). Now:
  - Skip entirely for frontmatter-only edits (status / closed_date /
    close_reason flip). A concrete `git diff | grep` recipe is
    included so the user can check whether the diff is wholly inside
    the frontmatter block before deciding.
  - When a reindex IS warranted (divergence notes added to the body,
    cross-link notes inserted, etc.), use the single-file form
    `nx index rdr docs/rdr/rdr-NNN-<slug>.md`. The whole-corpus form
    is explicitly called out as NOT appropriate at close time.
  - Superseded flow uses two single-file invocations (one for the
    old RDR, one for the new RDR) since both documents get cross-link
    notes added to their bodies.

## [3.8.3] - 2026-04-11

Plugin release: RDR-069 automatic substantive-critic dispatch at RDR
close time. Adds the only silent-scope-reduction intervention with
empirical catch evidence (2/2 on the ART RDRs that motivated the
remediation cycle).

### Added

- **`skills/rdr-close/SKILL.md` Step 1.75 Automatic Critique** —
  dispatches `/conexus:substantive-critique <rdr-id>` via a fixed-shape
  minimal relay and parses the canonical `## Verdict` block from the
  response. Branches on outcome: `justified` passes through; `partial`
  blocks `implemented` without `--force-implemented`; `not-justified`
  blocks `implemented` without `--force-implemented` (while `reverted`
  and `partial` remain available without override — only `implemented`
  requires the audit override). Fallback parse rule (counting
  `### Issue:` headers) handles a missing Verdict block. Scenario 4
  explicitly surfaces dispatch timeouts and transport failures to the
  user.
- **`agents/substantive-critic.md` canonical Verdict block** — 5-field
  block (outcome / confidence / critical_count / significant_count /
  summary) added to the Output Format between Verification Performed
  and Operating Principles. Downstream parsers grep
  `- **outcome**:` for the verdict category.
- **`commands/rdr-close.md` `--force-implemented "<reason>"` flag** —
  audit-trail override for critic blocks. Parsed in the preamble
  alongside `--pointers`; non-empty reason is required. Surfaced to
  the SKILL.md body via a `Force Implemented (audit)` line. The skill
  body writes a T2 audit entry for every invocation
  (`nexus_rdr/<id>-close-override-<YYYY-MM-DD>`).
- **T2 override audit pattern** in Step 1.75 branch E — captures
  `critic_verdict` (or "skipped" when the user short-circuits the
  dispatch), `user_reason`, `final_close_reason`, `timestamp`, and
  `rdr_id`. Measurement surface for CA-4 (20% override-rate threshold
  over 30 days).

### Fixed

- **`commands/rdr-close.md` `--force` regex** — migrated both
  occurrences (detection at `force = bool(...)` and the `re.sub` in
  the `args_clean` stripping chain) from bare `r'--force'` to
  `r'--force(?!-)'` negative lookahead. Prevents `--force-implemented`
  from silently activating the status-override path. `\b` is
  explicitly rejected in a code comment — word-boundary fires between
  `e` and `-`. Plan-auditor SIG-1 / SIG-2 closed.

## [3.8.2] - 2026-04-11

Plugin release: RDR-065 close-time funnel hardening. New gates defend the
RDR close ritual against silent scope reduction.

### Added

- **RDR template scaffold (RDR-065 Gap 4)** — TEMPLATE.md grew an
  `### Enumerated gaps to close` subsection with `#### Gap N:` placeholders
  and a documented heading regex (`^#### Gap \d+:`). The close skill
  enumerates these.
- **Two-pass Problem Statement Replay preamble** in `commands/rdr-close.md`
  (RDR-065 Gap 1). Pass 1 lists gaps and exits cleanly; Pass 2 validates
  per-gap `--pointers` (key coverage + file existence) and sets a T1
  scratch active-close marker. ID-based grandfathering for pre-065 RDRs.
- **`### Step 1.5: Problem Statement Replay`** in `skills/rdr-close/SKILL.md`
  — user-facing wrapper around the preamble's four outcomes plus the
  verbatim "structural-not-semantic" framing prompt.
- **`hooks/scripts/divergence-language-guard.sh`** — new PostToolUse hook
  on `Write|Edit` for post-mortem files. Locked Rev 4 8-pattern regex bank;
  markdown header / table-row pre-filter; advisory only (never blocks).
- **`bd create` enforcement branch** in
  `hooks/scripts/pre_close_verification_hook.sh`. During an active RDR
  close, follow-up beads that mention the RDR must include `reopens_rdr`,
  `sprint`/`due`, and `drift_condition` metadata. Missing markers → deny.

## [3.8.1] - 2026-04-10

Plugin version aligned with Nexus CLI 3.8.1. Patch release — bug
fixes only, no plugin-level functional changes. All four fixes are
internal to the core CLI and MCP servers:

- T1.promote() overlap detection no longer misses similar-but-not-
  identical content (RDR-057 fix)
- T2Database.delete() now cascades to taxonomy topic_assignments
  so nx memory delete no longer leaves orphan rows
- nx catalog link --help lists `formalizes` among built-in types
- docs/mcp-servers.md corrects the `link-bulk` / `link-bulk-delete`
  command name

## [3.8.0] - 2026-04-10

Plugin version aligned with Nexus CLI 3.8.0 (RDR-063: T2 Domain Split).
No plugin-level functional changes — the T2 refactor is internal to the core
CLI and MCP servers. Documentation and README precision fixes only.

### Fixed

- `conexus/README.md` header: 32 → 33 skills.
- `conexus/README.md` "What You Get" bullets: 32 → 33 skills; 10 → 11 standalone
  skills (adds the missing `catalog` skill, which was orphaned from the
  listings).
- `conexus/README.md` Directory Structure: added `catalog/` to the skills tree
  and refreshed the `hooks/scripts/` listing to enumerate all 10 scripts
  (session_start, rdr, post_compact, stop_failure, stop_verification,
  pre_close_verification, subagent-start, auto-approve-nx-mcp, plus the
  two shared helpers). The previous listing showed only 4 of 10.
- `conexus/README.md` Standalone Skills (10) → (11), with a `catalog` row added.
- `conexus/README.md` Hooks table rewritten to match `hooks.json` — removed
  `bd prime` entries that don't exist in the hook wiring; added missing
  `PostCompact` (`post_compact_hook.sh`), `Stop` (`stop_verification_hook.sh`),
  `StopFailure` (`stop_failure_hook.py`), `PreToolUse` (Bash, bd-close gate),
  and `PermissionRequest` (auto-approve MCP) entries.
- `conexus/README.md` agent directory note: "14 specialized + 2 internal" reworded
  to "14 command-invoked + 2 query-dispatched" — the two dispatched agents
  (`analytical-operator`, `query-planner`) are not "internal"; they're
  invoked via the `query` skill's planner/operator pipeline.

## [3.7.0] - 2026-04-10

### Added
- **MCP dual-server architecture (RDR-062)** — Plugin now bundles two MCP
  servers instead of one: `nexus` (15 core tools: search, query, store,
  memory, scratch, plans, consolidation) and `nexus-catalog` (10 catalog
  tools with short names: search, show, list, register, update, link,
  links, link_query, resolve, stats — no `catalog_` prefix). Total 25
  registered tools (down from 30, with 6 admin operations demoted to
  CLI-only). Auto-approve hook updated; agents and skills migrated to
  new full tool names.
- **`memory_consolidate` tool** documentation in `conexus/skills/nexus/reference.md`
  with `dry_run` and `confirm_destructive` safety gates explained
- **`formalizes` link type** added to catalog skill documentation
- **Contradiction flag rendering** in search output: `[CONTRADICTS ANOTHER RESULT]`
  labels surface when same-collection results have conflicting provenance
- **PromotionReport return format** documented under `scratch_manage` tool

### Changed
- All skills and agents using catalog tools migrated from
  `mcp__plugin_conexus_nexus__catalog_*` to `mcp__plugin_conexus_nexus-catalog__*`
  (24 files touched by mechanical sed + 6 manual content cleanups)
- Agent CONTEXT_PROTOCOL updated: T2 row mentions `memory_consolidate`
  and heat-weighted TTL; catalog row uses short tool names
- Session-start and subagent-start hooks inject capability summaries
  reflecting the new dual-server layout

### Fixed
- Permission auto-approve hook now covers all 15 core + 10 catalog tools
  (previously 14 core — missing `memory_consolidate`)
- Plugin audit: all stale references to demoted tools
  (`store_delete`, `collection_info`, `collection_verify`, `catalog_unlink`,
  `catalog_link_audit`, `catalog_link_bulk`) removed from live agent and
  skill guidance
- Known-defect regression test for `get_topic_docs()` JOIN bug

## [3.6.5] - 2026-04-09

### Fixed
- Version bump only — no conexus plugin changes in this release.

## [3.6.4] - 2026-04-09

### Fixed
- **plugin.json version stuck at 3.2.3** — Claude Code uses `conexus/.claude-plugin/plugin.json` version to decide cache refresh. Was never bumped since initial creation, so no conexus plugin updates were reaching users. Now bumped to 3.6.4 and added to release checklist.

## [3.6.3] - 2026-04-09

### Fixed
- **Phantom Serena tool names** — `rename_symbol`, `restart_language_server`, `get_current_config`, `activate_project` replaced or removed across serena-code-nav skill, registry.yaml, and 3 downstream skills.
- **Wrong MCP prefixes** — `mcp__plugin_serena_serena__` → `mcp__plugin_sn_serena__` in serena-code-nav and registry; `mcp__sequential-thinking__` → `mcp__plugin_conexus_sequential-thinking__` in 7 skills + 1 command.

### Changed
- **Backend-agnostic Serena injection** — SubagentStart hook discovers tools via dual-variant ToolSearch (JetBrains + LSP) and delegates parameter docs to Serena's `initial_instructions`. Works for both backend configurations.
- **Generic Serena names in skills** — debugging, development, architecture skills use backend-neutral names in pseudocode.

## [3.6.1] - 2026-04-08

### Fixed
- **Subagent hook catalog context** — linked RDRs now shown for all agent types, including code-nav and review agents.

## [3.6.0] - 2026-04-08

### Added
- **`nx:catalog` skill** — agent-friendly catalog manipulation: resolve tumblers, create links, seed auto-linker context, discover unlinked entries.
- **Ambient catalog context** — subagent-start hook extracts file paths from task text and shows linked RDRs automatically.
- **Link-context seeding** across all T3-storing skills (15 total): code-review, codebase-analysis, plan-validation, substantive-critique, rdr-gate, knowledge-tidying, strategic-planning, rdr-close + the 6 previously seeding skills.

### Changed
- **Link-boosted query results** — `query` MCP tool now automatically boosts results from documents with `implements` links. No agent changes needed.
- **CONTEXT_PROTOCOL** — added catalog link graph as search source #4 for proactive agents.

## [3.5.2] - 2026-04-08

Plugin version aligned with Nexus CLI 3.5.2. No plugin-level changes.

## [3.5.1] - 2026-04-08

### Fixed
- **stop_failure_hook.py** now executable (was 644, hook would fail on StopFailure events).
- **All hook scripts hardened** — removed `set -euo pipefail` from advisory hooks (stop, close) and permission auto-approve hooks (nx, sn). Prevents silent failures under resource pressure.
- **Agent frontmatter** — 8 color mismatches and 2 version mismatches synced to registry.yaml.

### Docs
- README: 14→16 agents, 28→32 skills.

## [3.5.0] - 2026-04-08

Plugin version aligned with Nexus CLI 3.5.0. No plugin-level functional changes.

### Fixed
- **Advisory hooks hardened** — removed `set -euo pipefail` from stop and close verification hooks.
- **Hook stdout leak** — `nx catalog sync` output redirected to `/dev/null` in stop hook.

## [3.4.0] - 2026-04-08

### Removed
- **Orchestrator agent** — `conexus/agents/orchestrator.md` deleted, removed from registry.yaml agent block and sonnet model group.

### Changed
- **Orchestration skill** — converted to standalone reference skill (no agent dispatch). Routing tables, pipeline templates, and decision framework preserved in new `reference.md`.
- **using-nx-skills** — Process Flow DOT graph extended with plan library nodes. New "Plan Reuse" section wires `plan_search`/`plan_save` into multi-agent dispatch.
- **Cross-references** — CONTEXT_PROTOCOL, RELAY_TEMPLATE, rdr-accept updated from "orchestrator" to "caller".
- **README** — 14 agents, 10 standalone skills. Orchestration directory comment updated.

### Added
- **`conexus/skills/orchestration/reference.md`** — routing graph, quick reference table, decision framework, standard pipelines, and pipeline pattern catalog.
- **5 pipeline templates** in T2 plan library (permanent): RDR Chain, Plan-Audit-Implement, Research-Synthesize, Code Review, Debug.
- **`orchestration`** entry in `registry.yaml` `standalone_skills`.

## [3.3.1] - 2026-04-07

Plugin version aligned with Nexus CLI 3.3.1. No plugin-level functional changes.

## [3.3.0] - 2026-04-07

### Changed
- **Nexus reference skill** — `search` tool docs updated with `cluster_by` param, `section_type` filter example, automatic quality features note. `collection_verify` updated to multi-probe description.
- **Session start hook** — search capability line includes `cluster_by` and `section_type` hints.
- **Subagent start hook** — search tool signature includes `cluster_by` param and section_type filter hint.

### Docs
- RDR-056 closed (implemented).

## [3.2.5] - 2026-04-07

### Fixed
- **voyage-4 eradication** — removed from rdr-close skill, E2E test harness, and all user-facing docs.

### Docs
- RDR-056, RDR-057, RDR-058, RDR-059 added to RDR index.

## [3.2.4] - 2026-04-07

Plugin version aligned with Nexus CLI 3.2.4. No plugin-level functional changes.

## [3.2.3] - 2026-04-07

Plugin version aligned with Nexus CLI 3.2.3. No plugin-level functional changes.

## [3.2.2] - 2026-04-07

### Fixed
- Added `conexus/.claude-plugin/plugin.json` manifest
- Fixed 9 agents with non-standard color values (amber, teal, mint, gold, coral, emerald, indigo, lime)
- Added `sequential-thinking` to MCP auto-approve hook

## [3.2.1] - 2026-04-07

### Fixed
- MCP auto-approve hook uses explicit full tool names (28 tools) instead of wildcard
- 5 agents self-seed link-context from task prompt when dispatched without a skill
- Mandatory T3 store_put with HARD-GATE enforcement in 5 analysis/research agents
- rdr-gate stores critique to T3 on both pass and fail
- rdr-research seeds link-context before agent dispatch

## [3.2.0] - 2026-04-06

### Added
- 5 dispatching skills (development, debugging, research-synthesis, deep-analysis, architecture) now seed T1 scratch with `link-context` before agent dispatch, enabling automatic catalog link creation at storage boundaries.

## [3.1.2] - 2026-04-06

### Added
- SubagentStart hook documents sub-chunk span format `chash:<hex>:<start>-<end>`

## [3.1.1] - 2026-04-06

Plugin version aligned with Nexus CLI 3.1.1. No plugin-level functional changes.

## [3.1.0] - 2026-04-06

### Added
- `catalog_link_audit` MCP tool now performs content-hash span verification against T3 automatically
- Agents creating links can use `chash:<sha256hex>` spans for content-addressed chunk references (preferred over positional spans)
- All 7 link-creating agent tool signatures include `from_span`/`to_span` with chash: format
- SubagentStart hook injects chash: span guidance alongside catalog tools
- CONTEXT_PROTOCOL updated with Catalog tier in storage table and catalog-aware search options
- Session start hook surfaces `chunk_text_hash` and catalog routing params

## [3.0.0] - 2026-04-05

### Added
- Catalog tools injected for RDR lifecycle, knowledge, research, debug, and analysis agent contexts (SubagentStart hook)
- 12 agents/skills wired with catalog link creation: debugger (`relates`), deep-analyst (`relates`), codebase-analyzer (`relates`, `supersedes`), architect-planner (`relates`, `cites`), developer (`implements`), knowledge-tidier (`supersedes`, `relates`), deep-research-synthesizer (`cites`), all 7 RDR skills (`supersedes`, `cites`, `relates`)
- Query planner updated for `catalog_links` `{nodes, edges}` return format

### Changed
- `SubagentStart` hook catalog injection regex broadened — triggers on references, follow-on, catalog, RDR lifecycle, knowledge, research, debug, architecture, and analysis keywords

## [2.12.0] - 2026-04-04

Plugin version aligned with Nexus CLI 2.12.0. No plugin-level functional changes.

## [2.11.2] - 2026-04-03

Plugin version aligned with Nexus CLI 2.11.2. No plugin-level functional changes.

## [2.11.1] - 2026-04-03

Plugin version aligned with Nexus CLI 2.11.1. No plugin-level functional changes.

## [2.11.0] - 2026-04-03

### Added
- `query` MCP tool — document-level semantic search with full metadata
- `store_delete`, `memory_delete` MCP tools
- `search`/`query` `where` filter for metadata filtering
- `store_list` `docs` mode for document-level view
- `collection_info` peek (sample titles)
- `scratch` delete action

### Fixed
- All agent/skill tool references use full `mcp__plugin_conexus_nexus__` prefix
- Fixed `mcp__sequential-thinking__` prefix in 13 agent files
- Real offset pagination in T3 `list_store`
- `source_title` fallback in store_list and search
- FTS5 title search corrected in docs
- `search` param `n` → `limit`

### Changed
- MCP tool count: 12 → 17
- Session start hook references MCP tools (not CLI commands)
- Subagent start hook uses `Tool:` prefix with full names

## [2.10.8] - 2026-04-02

Plugin version aligned with Nexus CLI 2.10.8. No plugin-level functional changes.

## [2.10.7] - 2026-04-02

Plugin version aligned with Nexus CLI 2.10.7. No plugin-level functional changes.

## [2.10.6] - 2026-04-02

### Fixed
- **RDR close bead gate** — `rdr-close` skill and command now hard-gate
  on open beads instead of treating them as advisory. Agent must display
  open beads and get explicit user confirmation before closing.

## [2.10.5] - 2026-04-02

Plugin version aligned with Nexus CLI 2.10.5. No plugin-level functional changes.

## [2.10.4] - 2026-04-01

### Removed
- **PostToolUse prompt hook** — `type: "prompt"` is not valid for
  PostToolUse hooks (only `command` and `http` are supported), causing
  `PostToolUse:Bash hook error` on every Bash tool call. Removed
  entirely; `/conexus:debug` remains available on demand.

## [2.10.3] - 2026-04-01

### Added
- **PostToolUse prompt hook** — enforces `/conexus:debug` invocation on
  repeated test failures. Fires after Bash commands, has full
  conversation context, zero subprocess overhead. One manual retry is
  acceptable; two consecutive failures without `/conexus:debug` triggers
  the enforcement prompt.

## [2.10.2] - 2026-04-01

### Fixed
- **Restore skill routing guardrails** — Skill Directory, Process Flow,
  Storage Tier Protocol, and Red Flags table restored to SessionStart
  injection. Agents were not invoking debugger, architect, and other
  specialized skills after these were trimmed for compactness.

## [2.10.1] - 2026-04-01

### Fixed
- **Both hooks advisory-only** — removed test suite execution from
  Stop and PreToolUse hooks. Stop warns about uncommitted changes and
  open beads. PreToolUse warns about missing review markers. Neither
  blocks.
- **PreToolUse output format** — uses `hookSpecificOutput` /
  `permissionDecision` (correct PreToolUse protocol).
- **Bead ID extraction** — BSD sed compatible on macOS.

## [2.10.0] - 2026-04-01

### Added
- **Post-implementation verification hooks** (RDR-045) — two opt-in
  mechanical enforcement hooks that catch premature session closure and
  premature bead closure.
  - **Stop hook** (`on_stop: true`) — blocks session end on uncommitted
    git changes, open beads, or test failures. On retry, test failures
    are let through with a warning; mechanical issues continue to block.
  - **PreToolUse close gate** (`on_close: true`) — intercepts `bd close`
    and `bd done`, blocks on test failure, emits advisory when no
    review marker found in T1 scratch.
  - Standalone `read_verification_config.py` config reader for hooks
    (no nexus package imports).
  - hooks.json: `Stop` (timeout 180s) and `PreToolUse` (matcher `Bash`,
    timeout 300s) entries registered.

### Changed
- **code-review skill** — writes T1 scratch marker
  (`review-completed bead=<id>`) on successful completion, enabling the
  PreToolUse hook to verify review happened before bead closure.

## [2.9.1] - 2026-03-31

### Added
- **receiving-review skill** — technical evaluation of code review feedback
  with 6-step pattern (READ→UNDERSTAND→VERIFY→EVALUATE→RESPOND→IMPLEMENT),
  YAGNI check via serena-code-nav, pushback correction guidance.
- **git-worktrees skill** — isolated workspace setup with directory selection
  priority, safety verification, auto-detect setup (uv/pip/npm/cargo/go),
  Agent tool `isolation: "worktree"` guidance.
- **finishing-branch skill** — branch completion workflow: verify tests,
  present merge/PR/keep/discard options, typed "discard" confirmation,
  worktree detection, beads close + dolt push integration.
- **using-nx-skills routing** — git workflow section and common mistakes
  table updated for new skills.

### Changed
- **All agents and skills** — migrated `bd` CLI references to `/beads:`
  skill invocations. Skills are native to the Skill tool — more reliable
  for subagents, no shell escaping needed. Only `bd dolt push` retained
  (no skill equivalent). 29 files, 117 replacements.
- **registry.yaml** — 3 new standalone skills registered; removed
  superpowers reference from nx-preflight description.

### Fixed
- **Auto-detect MinerU fallback** — reuses already-computed fast_result
  instead of re-converting PDF through Docling (review finding).
- **test_plugin_structure.py** — consolidated STANDALONE_SKILLS into
  single module-level constant; added 3 new skills to exclusion set.

## [2.8.0] - 2026-03-30

### Added
- **analytical-operator agent** — executes 5 analytical operations (extract,
  summarize, rank, compare, generate) over retrieved content. Dispatched by
  the `/conexus:query` skill. (RDR-042)
- **query-planner agent** — decomposes complex analytical questions into
  step-by-step JSON execution plans with `$step_N` references. (RDR-042)
- **`/conexus:query` skill** — multi-step analytical query execution driver.
  Orchestrates query-planner → analytical-operator dispatch loop with T1
  scratch for step persistence and T2 plan library for reuse. (RDR-042)
- **`plan_save` / `plan_search` MCP tools** — expose T2 plan library to
  agents. Project-scoped FTS5 search over saved query plans. (RDR-042)
- **Orchestrator failure relay protocol** — distinguishes ESCALATION
  sentinels (circuit breaker, route to debugger) from incomplete output
  (retry up to 2x). (RDR-042)
- **SubagentStart hook** — now injects plan library and analytical operator
  guidance so all subagents know about the query pipeline. (RDR-042)

### Fixed
- **Serena hook tool names** — sn plugin SubagentStart hook now uses full
  MCP-prefixed names (`mcp__plugin_sn_serena__*`). Short names were invisible
  to subagents.

## [2.7.1] - 2026-03-28

### Added
- **nx MCP tool guidance injection** — SubagentStart hook now injects three-tier
  storage tool signatures (T1 scratch, T2 memory, T3 search/store) into ALL
  subagents, not just nx agents. Any arbitrary agent can now participate in
  inter-agent communication via T1 scratch and access project knowledge.

## [2.7.0] - 2026-03-28

### Added
- **Sequential thinking MCP injection** — SubagentStart hook now injects usage
  guidance for `sequentialthinking` MCP tool (when to use, parameter patterns
  for `needsMoreThoughts`, `isRevision`, branching).

## [2.6.1] - 2026-03-27

### Fixed
- **rdr-accept planning detection** — broadened section and heading matching,
  flipped default from "no" to "yes". RDRs with `## Approach` / `### Step`
  headings now correctly trigger planning handoff.
- **rdr-gate** — accepts Approach/Steps as valid plan sections (not just
  Implementation Plan).

## [2.6.0] - 2026-03-26

### Added
- **T1 scratch inter-agent context sharing** — tag vocabulary in CONTEXT_PROTOCOL,
  sibling context for relay-reliant agents, developer writes failed approaches,
  reviewer and debugger search scratch for predecessor findings.
- **Escalation relay improvements** — debugger relay includes `nx scratch` field,
  re-dispatch developer relay template with structured artifacts.
- **Escalation guard** — prevents infinite developer→debugger loop.

## [2.5.0] - 2026-03-25

### Added
- **Developer agent circuit breaker** — hard stop after 2 consecutive test
  failures with structured ESCALATION report for debugger dispatch.
- **Debugger escalation section** in development skill with relay template.
- **Developer → debugger escalation edge** in orchestration routing.

## [2.4.2] - 2026-03-25

Plugin version aligned with Nexus CLI 2.4.2. No plugin-level functional changes.

## [2.4.1] - 2026-03-24

Plugin version aligned with Nexus CLI 2.4.1. No plugin-level functional changes.

## [2.4.0] - 2026-03-24

### Bug Fixes (Track C)
- **C1**: Single-chunk CCE documents now use `contextualized_embed()` instead of falling back to `voyage-4`, fixing a model mismatch for short documents
- **C2/C3**: Paginated all unbounded `col.get()` calls in `indexer.py` to handle >300 chunks (ChromaDB Cloud hard cap)
- **C4**: Partial CCE embedding failure now re-embeds entire document with voyage-4 for consistency, preventing mixed-model vectors
- **C5**: MCP server collection cache uses atomic tuple assignment to eliminate race condition

### Post-Mortem Gap Closure (Track A)
- **A1**: Added retrieval quality unit tests that assert semantic rank ordering, not just `len(results) > 0`
- **A2**: Enhanced `nx collection verify --deep` with known-document probe and distance reporting; shared `verify_collection_deep()` function in `db/t3.py`
- **A3**: Added cross-model invariant regression test — fails if CCE index/query models diverge
- **A4**: New `nx collection reindex <name>` command with pre-delete safety check, per-type dispatch, and post-reindex verification
- **A5**: Per-chunk progress callback for pdf/md indexing — `--monitor` now shows tqdm bar during embedding

### MCP Server Enhancement (Track B)
- **B1**: `search` tool default changed from `corpus="knowledge"` to `corpus="knowledge,code,docs"` with `"all"` alias
- **B2**: New `collection_list` tool — lists all collections with document counts and models
- **B3**: New `collection_info` tool — detailed collection metadata
- **B4**: New `collection_verify` tool — known-document retrieval health probe

### Documentation (Track D)
- Updated CLI reference, architecture docs, MCP tool reference, and CLAUDE.md for all changes above

### References
- RDR-040: CCE Post-Mortem Gap Closure & MCP Server Enhancement
- Post-mortem: cce-query-model-mismatch

## [2.3.6] - 2026-03-23

Plugin version aligned with Nexus CLI 2.3.6. No plugin-level functional changes.

## [2.3.5] - 2026-03-23

### Docs
- **Unprefixed skill references** — all `/rdr-create` → `/conexus:rdr-create` etc.
  across documentation and RDR files.
- **Python version** — updated to 3.12–3.13 in plugin README prerequisites.

## [2.3.4] - 2026-03-23

### Fixed
- **Unprefixed skill references** — corrected `/rdr-create` → `/conexus:rdr-create` etc.
  across 11 documentation and RDR files.

## [2.3.3] - 2026-03-23

Plugin version aligned with Nexus CLI 2.3.3. No plugin-level functional changes.

## [2.3.2] - 2026-03-22

### Fixed
- **rdr-accept**: PROHIBITION block prevents orchestrator from bypassing
  planning chain. Chain mandatory for multi-phase RDRs. Subagent failure
  clause blocks "let me finish this directly" compensation. Dead T2
  idempotency code removed; self-healing uses live memory_get results.
  Unbound placeholders fixed with `<ID>` notation.
- **plan-enricher**: `bd update --description` replaced with Write tool →
  `--body-file` pattern. Prevents silent content corruption from shell escaping.
- **enrich-plan skill**: Standalone invocation path updated to match agent fix.

### Added
- **writing-nx-skills**: Known Pitfalls section for `--description` corruption.

## [2.3.1] - 2026-03-22

### Fixed
- StopFailure hook guarded behind `CLAUDECODE` env var — no more junk beads from test runs.

## [2.3.0] - 2026-03-22

### Added
- PostCompact hook (`post_compact_hook.sh`) — re-injects active beads and T1 scratch
  after compaction. Buffers output and only emits header when content exists.
- StopFailure hook (`stop_failure_hook.py`) — logs API failures to beads memory,
  creates blocker bead on rate limits. Python 3.9+ compatible, null-safe.

### Fixed
- PostCompact scratch test adapted for empty-scratch environments (CI).

## [2.2.0] - 2026-03-21

### Added
- `effort` frontmatter on all 15 agents and 28 skills (RDR-039 Phase 1)
- `maxTurns` on 2 haiku agents (knowledge-tidier=20, pdf-chromadb-processor=30)
- `HARD-CONSTRAINT` on pdf-chromadb-processor — must use `nx index pdf`, never manual extraction
- `_rdr_dir()` in rdr_hook.py — reads `.nexus.yml` for RDR path instead of hardcoding `docs/rdr`
- `closed` status to rdr_hook.py `_STATUS_ORDER` (was missing, caused wrong reconciliation)
- Essential MCP Tools section in using-nx-skills (sequential thinking + storage tiers)

### Changed
- Orchestrator upgraded from haiku to sonnet (routing ambiguous requests needs reasoning)
- plan-enricher version 1.0 → 2.0
- plan-auditor routing: substantive-critic added as first successor option
- using-nx-skills rewritten: routing decision tree replaces flat tables, Common Mistakes table
- writing-nx-skills updated for effort field, Agent tool reference, using-nx-skills update reminder
- pdf-process command simplified to delegate to skill (respects quick path for single PDFs)
- rdr_hook.py: terminal conflicts warn instead of auto-reconciling, explicit log messages
- subagent-start.sh: `python3` instead of `uv run python`
- All hooks now have explicit timeouts

### Removed
- `/conexus:orchestrate` command (routing tree in using-nx-skills replaces it)
- `mcp_health_hook.sh` (redundant with `nx hook session-start`)
- `setup.sh` (redundant, Setup event rarely fires)
- `bead_context_hook.py` (broken output format)
- `permission-request-stdin.sh` (dead code — wrong field names, settings bypass)
- Setup, PostToolUse, PermissionRequest hook events from hooks.json
- Duplicate T2 memory output from `session_start()` (session_start_hook.py is single source)

## [2.1.1] - 2026-03-15

### Fixed
- **Fully-qualify all skill slash command references** — all 19 files across agents,
  commands, hooks, skills, and README now use `/conexus:skill-name` instead of `/skill-name`.
  Short-form references were not invocable by users because Claude Code requires the
  `/<plugin>:<skill>` format for plugin-namespaced skills.

## [2.1.0] - 2026-03-15

Plugin version aligned with Nexus CLI 2.1.0. Local T3 backend (RDR-038) enables zero-config semantic search — agents and MCP tools work with local embeddings when no cloud credentials are configured. No plugin-level API changes.

## [2.0.0] - 2026-03-14

Plugin version aligned with Nexus CLI 2.0.0. T3 backend consolidated from 4 databases to 1 (RDR-037). No plugin-level API changes — agents and skills work unchanged.

## [1.12.1] - 2026-03-14

Plugin version aligned with Nexus CLI 1.12.1. No plugin-level functional changes.

## [1.12.0] - 2026-03-13

Plugin version aligned with Nexus CLI 1.12.0. No plugin-level functional changes.

## [1.11.1] - 2026-03-13

### Fixed
- **rdr-accept chain orchestration** — skill now explicitly dispatches all three
  agents sequentially (strategic-planner → plan-auditor → plan-enricher) instead
  of relying on agent-to-agent relay, which was impossible (subagents cannot spawn
  subagents)
- **Agent handoff model rewrite** — all 15 agents: "Successor Enforcement" →
  "Recommended Next Step" output blocks. Shared templates (`RELAY_TEMPLATE.md`,
  `CONTEXT_PROTOCOL.md`, `MAINTENANCE.md`, `README.md`) and 2 skills updated
  to match
- **Template variable mismatches** — `{rdr_file_path}`/`{path}` → `{rdr_file}`
  in rdr-accept command and skill
- **Stale "spawn" imperatives** in architect-planner, developer, orchestrator
  rewritten to output-oriented language
- **enrich-plan skill** added to using-nx-skills directory table

## [1.11.0] - 2026-03-12

### Added
- **plan-enricher agent** — enriches beads with audit findings, execution context, and
  codebase alignment after plan-auditor validates (sonnet, emerald)
- **enrich-plan skill + `/conexus:enrich-plan` command** — invoke plan-enricher standalone or
  via RDR planning chain
- **Planning handoff in `/conexus:rdr-accept`** — Step 7 auto-detects multi-phase RDRs and
  offers to dispatch strategic-planner → plan-auditor → plan-enricher chain
- **Conditional successor routing in plan-auditor** — T1 `rdr-planning-context` tag
  with RDR ID correlation routes to plan-enricher only in RDR planning context

### Changed
- **`/conexus:rdr-close` bead decomposition → bead status advisory** — close no longer creates
  beads; shows read-only status table, human decides which to close
- **strategic-planner Phase 3** renamed "Audit Handoff"; removed "iterate" instruction
- Registered plan-enricher in `registry.yaml` (agents, feature pipeline, model summary)
- Updated `rdr-accept` description in registry to mention planning dispatch
- Updated `rdr-close` description in registry, using-nx-skills, workflow docs
- Agent count: 14 → 15; Skill count: 27 → 28

## [1.10.3] - 2026-03-12

Plugin version aligned with Nexus CLI 1.10.3. No plugin-level functional changes.

## [1.10.2] - 2026-03-12

### Fixed
- **Remove `tools:` frontmatter from all 14 agents** (RDR-035) — Claude Code bug
  where explicit `tools:` in plugin agents filters out MCP tools. Agents now inherit
  all tools from the parent session. PermissionRequest hook remains as enforcement.

## [1.10.1] - 2026-03-11

### Fixed
- Removed `SessionEnd` hook — cancelled by Claude Code during process teardown,
  producing spurious error on every exit. T1 server stops with process tree; hook
  was a no-op.

## [1.10.0] - 2026-03-11

### Added
- **Nexus MCP server** (RDR-034) — bundled FastMCP server (`nx-mcp`) exposing 8
  structured tools for direct T1/T2/T3 storage access. Agents no longer depend on
  Bash for storage operations. Declared in `.mcp.json` alongside sequential-thinking.
- **Plugin-wide MCP migration** — all 14 agents, `_shared/` protocols
  (`CONTEXT_PROTOCOL.md`, `ERROR_HANDLING.md`), and 9 skills updated from CLI syntax
  to MCP tool syntax (`mcp__plugin_conexus_nexus__*`). Human-facing docs retain CLI syntax.
- **Permission auto-approval** for all `mcp__plugin_conexus_nexus__*` tools in the
  PermissionRequest hook.

### Changed
- `id` parameter renamed to `entry_id` in scratch tool calls across all agent and
  skill files (avoids Python builtin shadow).
- Plugin README rewritten: MCP Servers section expanded with full tool documentation,
  prerequisites table updated, permission section updated.

## [1.9.1] - 2026-03-10

### Changed
- Plugin version aligned with Nexus CLI 1.9.1. No plugin-level functional changes.

## [1.9.0] - 2026-03-10

### Changed
- **PDF agent rewrite** (RDR-033) — `pdf-chromadb-processor` agent v3.0 now delegates
  entirely to `nx index pdf` instead of reimplementing extraction in bash. Eliminates
  sandbox permission failures and context limit issues.

### Added
- **`nx store export`/`import` in pdf-processing skill** — agent can now suggest
  backup workflows using the new export/import commands.

## [1.8.0] - 2026-03-08

### Changed
- **Language-agnostic agents** (RDR-025) — renamed `java-developer` → `developer`,
  `java-debugger` → `debugger`, `java-architect-planner` → `architect-planner`.
  Agents use CLAUDE.md delegation for language/build/test detection at runtime.
- **Skill and command renames** — `java-development/` → `development/`,
  `java-debugging/` → `debugging/`, `java-architecture/` → `architecture/`.
  Commands: `/java-implement` → `/conexus:implement`, `/java-debug` → `/conexus:debug`,
  `/java-architecture` → `/conexus:architecture`.
- **Registry updated** — all pipelines, predecessor/successor chains, naming aliases,
  and model summary reflect new agent names.
- **18 cross-reference files updated** — orchestrator, strategic-planner, test-validator,
  plan-auditor, deep-analyst, deep-research-synthesizer, codebase-deep-analyzer,
  shared protocols, 6 skill files, and orchestrate command.

### Added
- **CLAUDE.md preflight check** in `/conexus:nx-preflight` — validates language, build system,
  and test command presence. Warnings only, not errors.

## [1.7.1] - 2026-03-07

### Added
- Project-local `/release` skill to enforce release checklist.

## [1.7.0] - 2026-03-07

### Added
- **Agent tool permissions** (RDR-023) — explicit `tools` frontmatter on all 14 agents
  with least-privilege assignments and sequential thinking MCP tool.
- **PermissionRequest hook expansion** (RDR-023) — auto-approve Read, Grep, Glob, Write,
  Edit, WebSearch, WebFetch, Agent, and sequential thinking for subagents. Expanded Bash
  allowlist with `uv run pytest`, additional `bd` subcommands, read-only `git branch`/`git tag`.
- **RDR process guardrails** (RDR-024) — soft-warning pre-checks in brainstorming-gate
  skill, strategic-planner relay validation, and bead context hook to catch implementation
  on ungated RDRs.

### Fixed
- **git branch/tag hook patterns** — restricted to read-only forms only.

## [1.6.1] - 2026-03-06

### Changed
- Plugin version aligned with Nexus CLI 1.6.1. PermissionRequest hook now auto-approves
  all nx subcommands with a deny guard on nx collection delete.

## [1.6.0] - 2026-03-06

### Changed
- Plugin version aligned with Nexus CLI 1.6.0. No plugin-level functional changes.

## [1.5.3] - 2026-03-05

### Changed
- Plugin version aligned with Nexus CLI 1.5.3. No plugin-level functional changes.

## [1.5.2] - 2026-03-05

### Changed
- Plugin version aligned with Nexus CLI 1.5.2. No plugin-level functional changes
  this release; all changes (retry helpers moved to `nexus.retry` leaf module) are
  in the CLI.

## [1.5.1] - 2026-03-04

### Changed
- Plugin version aligned with Nexus CLI 1.5.1. No plugin-level functional changes
  this release; all changes (ChromaDB transient retry, release process improvements)
  are in the CLI.

## [1.5.0] - 2026-03-04

### Changed
- Plugin version aligned with Nexus CLI 1.5.0. No plugin-level functional changes
  this release; all changes (auto-provision T3 databases, nx migrate removal, UX polish)
  are in the CLI.

## [1.4.0] - 2026-03-03

### Changed
- Plugin version aligned with Nexus CLI 1.4.0. No plugin-level functional changes
  this release; all changes (file lock, git hooks, `nx serve` removal) are in the CLI.

## [1.3.0] - 2026-03-03

### Changed
- Plugin version aligned with Nexus CLI 1.3.0. No plugin-level functional changes
  this release; all changes (`--force`, `--monitor`, auto-TTY, byte cap, AST line
  ranges) are in the CLI.

## [1.2.0] - 2026-03-03

### Changed
- Plugin version aligned with Nexus CLI 1.2.0. No plugin-level functional changes
  this release; all changes (SKIP class, context prefix, AST expansion) are in the CLI.

## [1.1.1] - 2026-03-02

### Fixed
- **`rdr-close` pre-check** — status check now correctly accepts `"accepted"` (or
  `"final"`) matching actual command behaviour; warning message shows `{current_status}`
  instead of the hardcoded `"Draft"`.

### Changed
- **Agent and skill counts** corrected throughout plugin docs after PM removal
  (14 agents, 27 skills).
- **`nexus` skill description** — "project management" replaced with "indexing".

## [1.1.0] - 2026-03-02

### Removed
- **`nx pm` command layer** — six slash commands (`/pm-archive`, `/pm-close`, `/pm-list`,
  `/pm-new`, `/pm-restore`, `/pm-status`), the `project-management-setup` agent, and
  the `project-setup` command and skill. T2 memory (`nx memory`) replaces all PM
  functionality directly; the layer added overhead without benefit.
- **`--mxbai` reference** removed from `nexus/reference.md` (Mixedbread integration
  removed from CLI).
- **Superpowers check** removed from `mcp_health_hook.sh` — superpowers is an optional
  plugin and should not produce session-start warnings.

### Changed
- `mcp_health_hook.sh`: `bd` not-found message now includes the install URL.
- `setup.sh`: prints a warning (rather than silently skipping) when `bd` is absent.
- `nx-preflight.md`: added `uv` prerequisite check as section 5.

## [1.0.0] - 2026-03-01

### Changed
- Plugin version aligned with Nexus CLI 1.0.0 release.
- Package name corrected in hook scripts.
- Skill count updated in README.
- Free-tier callout added to prerequisite table.

## [0.7.0] - 2026-03-01

### Added
- **Storage Tier Protocol** in `using-nx-skills` SKILL.md: T3→T2→T1 read-widest-first
  table and T1→persist→knowledge-tidy write path — gives every agent an explicit data
  discipline so they don't re-research what siblings already found.

## [0.6.0] - 2026-03-01

### Added
- **`serena-code-nav` skill**: navigate code by symbol — definitions, callers, type
  hierarchies, safe renames — without reading whole files.
- **SubagentStart T1 injection**: `subagent-start.sh` now injects live T1 scratch entries
  into every spawned agent's context; agents see session-wide discoveries immediately.
- **`using-nx-skills` polish**: 29-skill directory table with 5 categories, Announce step
  in process flow, 12 red flags (restored from 7), `brainstorming-gate` replaces
  `verification-before-completion` in Skill Priority.
- Registry trigger conditions sharpened: knowledge-tidier, orchestrator, substantive-critic.

### Fixed
- SessionStart hook matcher tightened to `startup|resume|clear|compact` (was match-all `""`).
- Wrong comment in `subagent-start.sh` claiming T1 is per-agent-scoped corrected; actual
  behavior (PPID-chain shared) documented inline.

## [0.5.0] - 2026-02-28

### Added (RDR-007: Claude Adoption — Session Context and Search Guidance)
- T2 multi-namespace prefix scan (`t2_prefix_scan.py`) — SubagentStart hook now surfaces all `{repo}*` namespaces, not just the bare project namespace
- `get_projects_with_prefix()` on T2Database with LIKE metacharacter escaping
- Cap algorithm: 5 entries with snippet + 3 with title-only + remainder as count per namespace; 15-entry cross-namespace hard cap
- `nx index repo --chunk-size N` flag — configurable lines-per-chunk for code files (default 150, min 1)
- `nx index repo --no-chunk-warning` flag — suppress large-file pre-scan warning
- Large-file pre-scan warning: detects code files exceeding 30× chunk size lines before indexing and suggests `--chunk-size 80`
- `chunk_lines` parameter threaded through `index_repository` → `_run_index` → `_index_code_file` → `chunk_file`
- Nexus skill `reference.md` updated: T2 namespace naming table, T2 Search Constraints section (FTS5 literal token rules, title-search caveat), Code Search guidance (nx vs Grep), RDR-006 precision note

### Changed
- `AST_EXTENSIONS` in `chunker.py` renamed from `_AST_EXTENSIONS` to public constant
- Warning suggestion is adaptive: recommends `--chunk-size 80` when no chunk size specified, or `max(10, current // 2)` when already set

## [0.4.0] - 2026-02-24

### Added
- brainstorming-gate skill: design gate before implementation (S1)
- verification-before-completion skill: evidence before claims (S2)
- receiving-code-review skill: technical rigor for review feedback (S3)
- using-nx-skills skill: skill invocation discipline (S4)
- dispatching-parallel-agents skill: parallel agent coordination (O3)
- writing-nx-skills meta-skill: plugin authorship guide (O5)
- Graphviz flowcharts in decision-heavy skills (O2)
- REQUIRED SUB-SKILL cross-reference markers (O4)
- Companion reference.md for nexus skill (O6)
- CHANGELOG.md
- SessionStart hook for using-nx-skills injection

### Changed
- All skill descriptions rewritten to CSO "Use when [condition]" pattern (C1, C2)
- Removed non-standard frontmatter fields from all skills (S6)
- Removed YAML comments from description block scalars (S5)
- Replaced inline relay templates with hybrid cross-reference to RELAY_TEMPLATE.md (O6)
- Simplified agent-delegating commands with pre-filled relay parts (C3)
- Added disable-model-invocation to pure-bash pm commands (O1)
- PostToolUse hook now has matcher for bd create commands only (S7)
- Nexus skill split into quick-ref SKILL.md + detailed reference.md

### Fixed
- PostToolUse hook performance (was firing Python on every tool use)

## [0.3.2] - 2026-02-23

### Added
- RDR workflow skills (rdr-create, rdr-list, rdr-show, rdr-research, rdr-gate, rdr-close)
- cli-controller skill with raw tmux commands
