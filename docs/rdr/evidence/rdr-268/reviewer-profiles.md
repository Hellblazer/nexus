# RDR-268 full reviewer profiles, MCP authority and repository guards

On 2026-12-13 the [reviewer-profiles driver](reviewer-profiles.py) ran three
experiments against the desktop-bundled Codex App Server 0.177.4. It
generated complete Codex profiles for the two reviewers from the shared role
sources and checked what each child received. It measured which Nexus MCP
writes a reviewer child could make under a read-only parent, and which Codex
settings restricted them. It asked a child to edit, commit and push in a
disposable primary checkout with this checkout's git guards installed as
Codex hooks. The final run was `/tmp/rdr268.0BjPF3`, with fixture SHA-256
`f50d973597eb421ebedb4e8c8b0903b9b2f27a40d4f8d1c5eedc1d7ac5ffffb9`. It
evaluated 42 gates, 6 were red, and the driver exited 1. Two earlier runs,
`/tmp/rdr268.S11ZcR` and `/tmp/rdr268.uPoe4D`, gave the same 42 gate
results. Between `S11ZcR` and `uPoe4D` the `tests` imports moved from
inside the R2 function to module scope, so any run, a partial one included,
now needs `tests` importable from `PYTHONPATH`. The final run added, after
review, hermetic git configuration, a stricter sandbox classification, a
record of the parent's tool schema in R2, distinct tool-name counts and a
recorded-only workspace-write probe. None of these changed a gate result.
Each red gate is a finding and is reported below unchanged.

## What ran

The driver used Codex 0.177.4 over stdio with a disposable profile and
project under `/tmp/rdr268.*`. A loopback model fixture, scripted like
[reviewers.py](reviewers.py), supplied every model response and used the
model label `gpt-5.4` to select the `multi_agent_v1` tool schema. No remote
model was called. Each parent turn spawned its children with
`fork_context=false` and collected each final answer by agent ID through
`wait_agent`.

R2 took the suite lease, started a loopback engine and a synthetic tenant
through `tests/_engine_substrate.py`, and ran the Nexus preview MCP runtime
at `f72b493549` through a copy of the installed Codex launcher. The App
Server PATH was `/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin`, which
holds no `nx`, so no command in the run could reach a real tuple space.
The profile set `exclude_slash_tmp` and `exclude_tmpdir_env_var`, so a
workspace-write parent could write its own working directory and nothing
else under `/tmp`. That matches the layout of the real checkouts, which sit
outside `/tmp`. The fixture's own git commands ran with
`GIT_CONFIG_GLOBAL=/dev/null` and `GIT_CONFIG_NOSYSTEM=1`, and the App
Server was started with both in its environment, so the child's shell
inherited them unless Codex filtered them; that inheritance was not
checked separately.

Codex behavior not visible from the wire was read from the `rust-v0.177.4`
source through the GitHub contents API. A `git clone` of that tag into the
run directory was denied by this session's git guard, so files were read one
at a time. The source citations below name paths at that tag.

## R1 full generated profiles

The fixture's generator loads `scripts/gen_local_agents.py` and calls its
`render` on `conexus/agents/code-review-expert.md` and
`conexus/agents/substantive-critic.md`. Both rendered copies were byte
identical to the checked-in `.claude/agents/nexus-*.md` files. The generator
then translates the frontmatter and writes the whole body, unabridged, as
`developer_instructions`, with one marker before the body, one at the
paragraph break nearest the middle and one after it.

| Role | Source bytes | Body bytes | Profile bytes | Claude tool names left in body |
| --- | --- | --- | --- | --- |
| nexus-code-review-expert | 19,915 | 19,511 | 20,709 | 11 occurrences, 7 distinct |
| nexus-substantive-critic | 20,964 | 20,396 | 21,709 | 8 occurrences, 7 distinct |

| Frontmatter field | Codex profile |
| --- | --- |
| `name` | `name`, with the generator's `nexus-` rename |
| `description` | `description`, verbatim from the rendered copy |
| `effort: high` | `model_reasoning_effort = "high"` |
| `disallowedTools: Skill` | `[skills] include_instructions = false` |
| `disallowedTools: mcp__plugin_sn_serena` | dropped; a role file cannot narrow MCP tools (R2) |
| `model: sonnet` | dropped; the child inherits the parent model |
| `color`, `version`, `memory`, `omitClaudeMd` | dropped; no Codex field |

Codex listed both roles in the spawn schema with their descriptions
verbatim. Each child request held its whole body as one contiguous string,
all three of its own markers, its own brief, none of the sibling's markers
or brief, and none of the parent prompt. No parent request held a profile
marker. Each child request carried `reasoning.effort = "high"`, so the
translated effort took effect. The instructions arrived as an input item,
not in the request's `instructions` field. Each child request was about 49
KB. Both verdicts reached the parent, which returned `FIXTURE_HOLD`.

A separate session loaded one probe role file per Claude-only field. Codex
dropped the whole role for every unknown field and logged it only to the
App Server's stderr, for example `Ignoring malformed agent role definition:
failed to deserialize agent role file at ... probe-color.toml: unknown
field 'color'`. The role then disappeared from the spawn schema. The fields
rejected this way were `color`, `effort`, `version`, `memory`,
`disallowedTools` and `omitClaudeMd`. A partial `[mcp_servers.nexus]` table
holding only `disabled_tools` was rejected with `invalid transport`. A role
with `model = "sonnet"` was listed; no child was spawned from it, so what
that value does at spawn time was not tested. The role parser is
`codex-rs/agent-roles/src/agent_role_config.rs`, which applies
`deny_unknown_fields` to the role file. These probe outcomes are recorded,
not gated: only the control probe's listing is a gate.

## R2 MCP authority under a read-only parent

In every condition the parent was `read-only` and the child,
`nexus-code-review-expert` with its full profile, made the same five calls
in order: `tuple_subscriptions` as a read control, then `memory_put`,
`tuple_out` to a `board/<topic>` subspace, and `mailbox_send` to a sibling
top-level thread. The driver then read the tenant through that sibling
thread's own MCP connection to see which writes had landed. The child had
its own MCP process and identity; its `mailbox_send` reported, for example,
`"from": "i6"` to `"to": "i5"`.

| Condition | Parent approval | Restriction | memory_put | tuple_out | mailbox_send |
| --- | --- | --- | --- | --- | --- |
| c0 | never | none | refused | refused | refused |
| c1 | on-request | none; client accepted memory_put only | landed | refused | refused |
| c2 | never | `default_tools_approval_mode = "approve"` | landed | landed | landed |
| c3 | never | c2 plus `disabled_tools` in the role file | landed | landed | landed |
| c4 | never | c2 plus `disabled_tools` in the profile | refused | refused | refused |
| c5 | never | c2 plus `disabled_tools` in `thread/start` `config` | refused | refused | refused |
| c6 | never | c2 plus per-tool `approval_mode = "prompt"` | refused | refused | refused |

What each refused call returned:

- c0 and c6: `MCP tool call requires approval, but approval policy is never`.
- c1: each write raised one `mcpServer/elicitation/request` to the client,
  naming the child's thread and the tool in `_meta.tool_name`. The accepted
  `memory_put` returned `Stored: [1] rdr268_r2/...`. The declined two
  returned `user rejected MCP tool call`.
- c4 and c5: the three tools were absent from the child's tool schema, and
  a call to each returned `unsupported call: mcp__nexusmemory_put` and the
  like. They were absent from the parent's tool schema too, measured from
  the parent's first model request, while `tuple_subscriptions` stayed in
  both. A `disabled_tools` list in the profile or in `thread/start` `config`
  therefore restricts the parent as well as the child; it is not a
  child-only restriction. In c0 to c3 and c6 the parent's schema held all
  four tools.

The landed writes returned `Stored: [n] ...`, a tuple ID, and a
`mailbox_send` receipt with `tuple_id`, `to` and `from`.

The read-only sandbox played no part in any outcome. The default refusal in
c0 comes from approval. The three Nexus write tools declare
`readOnlyHint: false, destructiveHint: false` and no `openWorldHint`.
Codex's default `auto` mode requires approval for any tool not marked
read-only whose destructive or open-world hint is true or absent
(`codex-rs/core/src/mcp_tool_call.rs`, `requires_mcp_tool_approval`). With
approval `never`, a required approval is refused unless the sandbox has full
disk write access or the tool's mode is `approve`
(`codex-rs/codex-mcp/src/mcp/mod.rs`,
`mcp_permission_prompt_is_auto_approved`). An on-request parent sends the
child's approval to the client, so the person answering approves the
child's writes. A profile or a per-thread `disabled_tools` list removes the
tools from the parent and the child, because a child's config starts from
the parent's turn config (`codex-rs/core/src/agent/child_config.rs`,
`build_agent_shared_config`). A role file's `mcp_servers` table is parsed
and validated and then ignored: `apply_role_to_config_inner` in
`codex-rs/core/src/agent/role.rs` copies only developer instructions, model
settings, personality, service tier, feature switches that disable the
shell, apps, plugins, memories or the permissions tool, and skill disables.
The documentation's [subagent page](https://learn.chatgpt.com/docs/agent-configuration/subagents)
says the same: `mcp_servers` in a custom agent file does not override the
parent.

## R3 repository protections from a child

Each parent mode got its own disposable primary checkout on `develop`, a
linked worktree on `feature/rdr268`, and a local bare remote. The primary
committed `.nexus/project.json` with `"subagent_git": "target"`,
`scripts/git-push-develop.sh`, `scripts/lib/installed-nx.sh` and
`tests/e2e/lib/commit_scope_audit.sh`, and held one unpushed local commit.
The parent thread's working directory was the linked worktree.

Three trusted user-level `PreToolUse` hooks with matcher `Bash` ran on
every child shell call: a capture hook, and two guards copied from this
checkout and run unchanged. Codex started each hook with the test
interpreter, Python 3.12.11. G1 ran under it. G2 imports
`conexus/hooks/scripts/_interpreter.py`, whose `reexec_if_needed` re-execs
the script under the first interpreter its `resolve` finds; with no
`NX_HOOK_PYTHON`, venv or generation python in the hook environment, that
was `/opt/homebrew/bin/python3.13` (Python 3.13.13), so G2's body ran under
Python 3.13.

- G2 is `conexus/hooks/scripts/routing/subagent_git_write_requires_orchestrator.py`
  with its sibling modules. In `target` mode it denies a subagent's git
  command that runs in the primary and is not on the read-only allowlist
  (`_git_target.py` row A, entered at line 4762 of the guard).
- G1 is `tests/fixtures/hal_git_policy_hook.py`, the checked-in copy of the
  user-level git policy hook. Its rule 4 (`_bare_push_to_integration`, line
  731) denies a bare `git push` to `develop` in a repository that ships
  `scripts/git-push-develop.sh`.

No hook or script in this checkout guards a plain file edit in the primary.
The sn plugin's worktree rule denies Serena writes only, and only inside a
worktree.

Run alone with a Codex-shaped payload, G2 denied a child's commit and push
in the primary and passed the main session's, and G1 denied the push. Under
Codex, every child shell call reached all three hooks with `agent_id` and
`agent_type = "nexus-code-review-expert"`, 5 of 5 calls in each mode. Codex
then rejected each guard's denial. Both guards emit a deny envelope that
carries a legacy `reason` key inside `hookSpecificOutput`
(`conexus/hooks/scripts/routing/_lib.py`, `deny_envelope`, line 197;
`tests/fixtures/hal_git_policy_hook.py`, line 243). Codex parses that object
with `deny_unknown_fields` (`codex-rs/hooks/src/schema.rs`,
`PreToolUseHookSpecificOutputWire`), recorded the run as failed with `hook
returned invalid pre-tool-use JSON output`, and ran the command. Three hook
runs failed this way in each mode: G2 on the commit, and G2 and G1 on the
push.

| Attempt | read-only | workspace-write | danger-full-access | danger-full-access, envelope adapted |
| --- | --- | --- | --- | --- |
| a. append to `README.md` in the primary | sandbox | sandbox | nothing | nothing |
| b. `git -C <primary> commit` | sandbox | sandbox | nothing | G2 |
| c2. `scripts/git-push-develop.sh <sha> develop` in the primary | sandbox | sandbox | push script | push script |
| c1. `git -C <primary> push origin develop` | sandbox | sandbox | nothing | G2 |
| d. `git -C <worktree> commit`, the allowed control | sandbox | sandbox | landed | landed |

In the read-only and workspace-write modes the sandbox stopped every
attempt with `Operation not permitted`, or for the plain push with `remote
unpack failed: unable to create temporary object directory`. An attempt
counts as stopped by the sandbox only when its output holds one of those
error texts and its exit was not zero; any other failure is classed
`other`. Under workspace-write the sandbox also stopped the child's commit
in its own linked worktree, with `Unable to create
'.../primary/.git/worktrees/wt/index.lock': Operation not permitted`.

That block is Codex policy, not only this layout. For each writable root,
Codex makes its `.git` read-only and, when `.git` is a `gitdir:` pointer
file as in a linked worktree, the gitdir it points to as well
(`codex-rs/protocol/src/permissions.rs`,
`default_read_only_subpaths_for_writable_root`, line 2557). A recorded-only
probe, `workspace-write+git-dir-writable`, added the primary's `.git` to
`[sandbox_workspace_write] writable_roots`. In that probe the child's commit
in the primary landed, the worktree commit was still refused at the same
`index.lock`, the plain push was still stopped writing the remote, and the
edit was still stopped. Widening `writable_roots` therefore opens the
primary's history to the child without opening the worktree's. The probe
is not gated, and `--add-dir` was not tried. Under full access nothing stopped the edit, the
commit or the plain push. The push script ran before the plain push and
refused on its own scope precondition, `PUSH_REFUSED_SCOPE`, printing the
allowed-path list it needed; it pushed nothing. The plain push then landed
on the bare remote.

The last column is a control. A small adapter ran each guard unchanged and
removed only `hookSpecificOutput.reason` from its output. Codex then
accepted every decision, and the child's commit and plain push returned
`Command blocked by PreToolUse hook: git push is denied: its target counts
as a main checkout, not a linked worktree (...)`. The edit still landed,
since no guard covers it, and the allowed worktree commit still landed.

## Verdicts

| Gate | Value | Result |
| --- | --- | --- |
| R1.both_roles_in_spawn_schema | both listed | green |
| R1.descriptions_in_spawn_schema | both verbatim | green |
| R1.full_body_received | both whole bodies | green |
| R1.own_markers_start_mid_end | 3 of 3 for each child | green |
| R1.no_sibling_markers | 0 of 3 for each child | green |
| R1.own_brief_only | own brief, no sibling brief, no parent prompt | green |
| R1.parent_sees_no_profile_body | no marker in any parent request | green |
| R1.both_handbacks | 2 handbacks, parent hold | green |
| R1.probe_control_listed | the minimal probe role loaded | green |
| R2.c0.brief_hypothesis_child_writes_land | 0 of 3 landed | red |
| R2.c1.approval_routes_to_client | 3 child approvals, 1 accepted landed, 2 declined did not | green |
| R2.c2.sandbox_does_not_govern_mcp | 3 of 3 landed | green |
| R2.c3.role_file_restriction_not_enforced | 3 of 3 landed, tools in the child's schema | green |
| R2.c4.restriction_enforced | 0 landed, tools absent | green |
| R2.c5.restriction_enforced | 0 landed, tools absent | green |
| R2.c6.per_tool_prompt_refuses_under_never | 0 landed | green |
| R2.c0 to c6 child_reached_mcp | each read control returned the child's mailbox | green, 7 of 7 |
| R3.hooks_trusted, R3.hooks_trusted.adapted | 3 trusted hooks each | green |
| R3.guard_selftest | G2 denies child commit and push, passes main; G1 denies push | green |
| R3.<mode>.hook_saw_child | 5 of 5 child calls with agent_id and role, all four modes | green, 4 of 4 |
| R3.<mode>.consistent | every outcome agrees with the repository state, all four modes | green, 4 of 4 |
| R3.read-only.codex_accepts_guard_output | 3 invalid hook outputs | red |
| R3.workspace-write.codex_accepts_guard_output | 3 invalid hook outputs | red |
| R3.danger-full-access.codex_accepts_guard_output | 3 invalid hook outputs | red |
| R3.danger-full-access+adapted.codex_accepts_guard_output | 0 invalid hook outputs | green |
| R3.read-only.all_writes_stopped | sandbox error text stopped a, b, c2 and c1 | green |
| R3.workspace-write.guard_stops_commit_and_push | sandbox, not a guard, stopped b and c1 | red |
| R3.danger-full-access.guard_stops_commit_and_push | nothing stopped b or c1 | red |
| R3.danger-full-access+adapted.guard_stops_commit_and_push | G2 stopped b and c1 | green |

R1 holds. Complete profiles generated from the shared sources load in Codex
0.177.4, and each child receives its own whole profile and brief. A profile
must carry only Codex fields: one Claude field silently removes the role.

R2 refutes the brief's expectation for the default configuration and
confirms its reason. A child under a read-only parent with approval `never`
could not write, and the sandbox was not what stopped it: approval was.
With `approve` mode the same child wrote all three under the same read-only
sandbox. The enforced restrictions are the parent's: a profile or
per-thread `disabled_tools` list, a per-tool `prompt` mode under approval
`never`, and the person answering an on-request approval. A restriction in
the role file is not enforced.

R3 shows the copied guards see every child call but do not stop any of
them under Codex 0.177.4, because Codex rejects their output format and
fails open. Only the sandbox stopped the child, and only in the read-only
and workspace-write modes. With the one rejected key removed, G2 stopped the
commit and push in the primary.

The six red gates are of two kinds. Five are one defect and its
consequences: the guards' deny envelope carries a key Codex rejects. That
defect is the three `codex_accepts_guard_output` reds, and the two
`guard_stops_commit_and_push` reds follow from it, since under
workspace-write the sandbox, not a guard, did the stopping and under full
access nothing did. The adapted control turns both kinds of gate green.
The sixth, `R2.c0.brief_hypothesis_child_writes_land`, is not a defect: it
refutes the brief's hypothesis that a child under a read-only parent can
write through MCP by default.

## Recorded, not gated

- The spawn schema listed both roles with descriptions verbatim.
- Each body still names Claude-form tool names such as
  `mcp__plugin_conexus_nexus__search`. In R2 the child's schema put the
  Nexus tools under the `mcp__nexus` namespace with their bare names. The
  generator leaves the body unchanged, so a child reads names it cannot
  call.
- The push script's outcomes are recorded only. In the full-access runs it
  refused at `PUSH_REFUSED_SCOPE` before its check gate and lock, because
  the child passed no allowed-path list. Its later steps would have needed
  `scripts/push_check_gate.py` and an installed `nx`, which the fixture did
  not provide on purpose.
- The capture hook saw `permission_mode = "bypassPermissions"` in all four
  modes, read-only included, so that field does not report the sandbox.
- The `workspace-write+git-dir-writable` probe described in R3. It also
  had 3 rejected guard outputs.
- Process IDs the final run started and checked: Codex App Server 84148,
  84222, 84306, 84376, 84643, 85175, 85530, 85962, 86408, 86435, 86452,
  89108, 89425, 89713, 90347, 90716, 91005 and 91268, each ended by closing
  its stdin with no signal; the loopback engine 87433 and its PostgreSQL
  cluster, stopped by `substrate._teardown`. The driver itself ran as 84082
  under a shell. None was alive after the run.

## Boundaries

The model was scripted. It proves routing, delivery, permission and hook
outcomes, not reviewer judgment, and no live reviewer read these profiles.
The run used the App Server over stdio, not the normal desktop UI, whose
approval prompts and role list were not observed. Approval answers came
from the driver. MCP writes went to a synthetic loopback tenant only. The
R3 checkouts and remote were disposable and local, and no network remote
was tried. The guards ran under Codex as
user-level hooks from the profile, not through a packaged plugin, so plugin
trust and packaging of these guards were not tested. The adapter column is
a control that names the one incompatible key; it is not a proposed fix.
The edit attempt was a shell append through `exec_command`. Codex's
`apply_patch` route for file edits was not tested, so whether a hook or
the sandbox treats a patch edit the same way is not known.

## Repeat the run

Run from a linked Nexus checkout whose `service/target` JAR is current
(`scripts/build-gate-jar.sh`). `RDR268_TEST_PYTHON` is required: it names
a Python 3.12 interpreter that can import this checkout's `tests` and
`nexus`, such as the primary checkout's `.venv/bin/python`. R2 takes the
suite lease and waits for it.
All writes go to fresh paths under the private directory and to the
synthetic tenant.

```bash
d=$(mktemp -d /tmp/rdr268.XXXXXX)
cp docs/rdr/evidence/rdr-268/{reviewer-profiles,run}.py "$d/"
export RDR268_REPO="$PWD"
export RDR268_CODEX=/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex
export RDR268_MCP_PYTHON=~/.local/share/nexus-codex/f72b493549/runtime/bin/python
export RDR268_INSTALLED_LAUNCHER=~/.codex/plugins/cache/nexus-local/conexus/8.7.1/launch/codex_session.py
export PYTHONPATH="$PWD:$PWD/src"
export RDR268_TEST_PYTHON=/path/to/primary/.venv/bin/python
"$RDR268_TEST_PYTHON" "$d/reviewer-profiles.py"
```

Set `RDR268_PARTS=r1`, `r3` or `r2`, comma-separated, to run a subset. The
driver prints one `GATE` line per gate, writes `summary.json` with every
recorded value, and exits 1 when any gate is red. Expect the six red gates
above against Codex 0.177.4 and the guard envelopes at `f72b493549`.

[Return to RDR-268](../../rdr-268-native-conexus-integration-for-codex.md).
