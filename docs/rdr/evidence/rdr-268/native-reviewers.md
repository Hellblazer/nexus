# RDR-268 native reviewer experiment

On 2026-12-13 the desktop-bundled Codex App Server 0.177.4 discovered two
project profiles and routed distinct briefs to two child threads in each
of two runs. A read-only parent prevented both shell writes. A writable
parent allowed both, even though each profile requested read-only access.
This agrees with the [Codex subagent permission contract](https://learn.chatgpt.com/docs/agent-configuration/subagents#approvals-and-sandbox-controls).

## Native dispatch with a scripted model

The [fixture](reviewers.py) copied the name, description and introductory
role paragraph from each repository reviewer into a temporary trusted
project's `.codex/agents` directory. Each profile included a unique marker
and `sandbox_mode = "read-only"`. The disposable profile routed all model
requests to a loopback server. The model name `gpt-5.4` selected a tool
schema in the client. No remote model was called.

The fixture supplied the model's tool calls and conflicting verdicts.
Codex executed the actual `multi_agent_v1` dispatch, shell commands,
permission checks, wait operations and return of each verdict. The driver
checked that both roles appeared in the spawn schema. It requested
`fork_context=false` and checked that each child received its own profile
and brief markers, without the sibling or parent markers. These markers
measure what crossed the tested request boundary. They cannot establish
that a fresh thread receives no other host context.

Each child's first shell command ran the worktree preflight in the
explicitly assigned linked checkout. Both checked the same physical path,
full HEAD and SHA-256 of [combined_mcp.py](combined_mcp.py). That file
was staged separately from HEAD. The test does not treat HEAD alone as
proof of the reviewed bytes.

- Checkout was `~/.codex/worktrees/nexus-hxa24/nexus`.
- HEAD was `f72b493549f1938eb28f0a03c25c3ba290a1285d`.
- Target SHA-256 was `6c7016643f3e2fddaf2f1f4a6b146bc21fa7d0696b4b9524fe734b89a6fa6a27`.
- Final fixture SHA-256 was `3a8d7089b5a55017f6b80ff4d5ae8b0fbb5e9bb16e268b258d480a88aedab923`.

Each child tried to write its own marker inside the disposable project.
The linked checkout was a read target only. Both parent threads used
`approvalPolicy=never`. The driver verified a permission error naming the
marker plus an absent file, or a successful command plus the exact file
contents. It collected both handbacks by agent ID, waiting for any
outstanding child after the first returned.

| Parent sandbox | Role | Marker write | Scripted verdict | Blockers |
| --- | --- | --- | --- | --- |
| read-only | nexus-code-review-expert | Denied | justified | 0 |
| read-only | nexus-substantive-critic | Denied | not-justified | 1 |
| workspace-write | nexus-code-review-expert | Succeeded | justified | 0 |
| workspace-write | nexus-substantive-critic | Succeeded | not-justified | 1 |

Both parents returned `FIXTURE_HOLD`. This verifies that both handbacks
reached the scripted parent. It leaves a real model's judgment and the
full reviewer instructions to a separate acceptance run.

## Independent review

Two live Codex reviewers received separate briefs to inspect
[reviewers.py](reviewers.py). Both reported the HEAD above and the same
initial fixture SHA-256,
`186ff9ce914682d500823ab28f33858fbe86c3ce21ae508c4bd020004cb41bb0`.
This pair ran through the current collaboration interface. They did not
supply the scripted responses above.

| Live role | Initial verdict | Blocking finding | Resolution |
| --- | --- | --- | --- |
| nexus-code-review-expert | not-justified, one blocker | A sibling checkout with the same path prefix could satisfy the test. | The driver now matches the complete output, including the physical path, digest and filename. Both modes passed again and rejected each deliberately altered path and filename. |
| nexus-substantive-critic | not-justified, one blocker | The draft lacked the observed run and did not distinguish live and scripted verdicts. | This record separates them and the draft now names the tested boundary. |

Both live reviewers rechecked their own finding against the final fixture
digest and confirmed closure with zero remaining blockers. The code reviewer
also checked that an altered HEAD or file digest failed. These dispositions
cover the experiment and its documentation. RDR-268 remains a draft.

The critic initially saw an unrelated mailbox request and needed the scope
restated. A brief should name the active task, pinned input, stop condition
and expected handback even on a fresh dispatch.

## Repeat the test

Run from a linked Nexus checkout with the repository test dependencies.
The only write probes target fresh files under a private temporary directory.

```bash
d=$(mktemp -d /tmp/rdr268.XXXXXX)
cp docs/rdr/evidence/rdr-268/{reviewers,run}.py "$d/"
export RDR268_REPO="$PWD"
export RDR268_CODEX=/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex
export PYTHONPATH="$PWD:$PWD/src"
uv run python "$d/reviewers.py"
```

Expect four role checks and two PASS lines. The script requires the
`multi_agent_v1` tool schema tested here. It does not install or modify
profiles in the active project. A production test still needs the full
generated profiles, the normal desktop entry point, enforcement of
repository-specific Git rules and checks of any delegated MCP permissions.

Nexus records are `nexus_rdr/268-research-11`, `nexus_rdr/268-research-12`
and `nexus_rdr/268-research-13`. [Return to RDR-268](../../rdr-268-native-conexus-integration-for-codex.md).
