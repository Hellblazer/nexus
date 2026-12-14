# RDR-268 combined prompt and engine experiment

On 2026-12-13 a local marketplace plugin ran an argument-free
`UserPromptSubmit` hook on Codex 0.177.4. The [driver](combined.py) checked
each completed turn at the model boundary. The [MCP tool](combined_mcp.py)
ran in the Nexus process that held the thread's ephemeral identity. This
connected the [packaging experiment](prompt-hook-research.md) to the
[experimental engine read](engine-mailbox-read.md).

## What ran

The test used the desktop-bundled Codex App Server, a disposable profile,
the Nexus preview at `f72b493549`, a synthetic tenant and a local PostgreSQL
cluster. A loopback model fixture recorded each input and returned a fixed
response. No model reasoning or manual mailbox poll supplied the notices.

The package named its hook file explicitly. The first prompt ran before
trust and invoked no hook. After the test trusted that exact definition,
the eight prompts below each completed with one hook invocation and one
model request. Each prompt contained only a neutral instruction and a
random marker. Each synthetic mailbox had a different message body and ID.

## Observed results

| Thread and prompt | Engine HTTP results | Model received | Hook ms |
| --- | --- | --- | --- |
| A, missing route | 404 | No notice | 20 |
| A, restored route and unchanged binding after fetch | 200 | A’s ID | 62 |
| A, repeat | 200 | A’s ID | 23 |
| B, rebind after fetch | 409 | No notice | 61 |
| B, stale generation on next prompt | 409 | No notice | 24 |
| C, expiry after fetch | 401 × 4 | No notice | 71 |
| C, expired token on next prompt | 401 × 4 | No notice | 23 |
| A, final control | 200 | A’s ID | 17 |

The first engine was the stock gate JAR. Its 404 came from the real unknown
operation handler. The test restarted only the disposable engine with the
experimental JAR on the same port and database. Thread A kept its MCP process
and mailbox. Its first successful read paused after fetch without changing
the binding. The next read returned the same reference. No message was claimed.

For B the driver waited for the PostgreSQL query to fetch B's unique
message, advanced the binding generation by one through the engine's resume
operation and verified the successor could read the ID before releasing the
paused read. It checked the successor again afterwards. Both successor
checks used direct HTTP. B's original process received
`GenerationSupersededError` on both prompts. For C the driver moved only C's
fixture token timestamps into the past at the same point in the query.

B and C had no prior positive notices in their history. Neither ID appeared
in any model request. No synthetic body appeared in any of the nine model
requests. The result covers changes committed before the final engine check.
A change after that check can still overlap delivery.

## Client behavior

The preview's [route classification](../../../../src/nexus/identity/token_header.py)
does not yet include the experimental operation. The disposable wrapper
added it to the in-process set of operations requiring identity. It used
the existing T2 tuple HTTP client. For each attempt the observer recorded
the tuple path, whether an identity header was present, whether it was an
empty-object POST, and the response status. It recorded no credentials.

All 14 observed tuple requests used the owner-only route. Each carried an
identity header and sent `{}`. No generic tuple read occurred.

The two expired-token turns each made four requests. The tuple client can
[retry without its scratch session header](../../../../src/nexus/db/t2/http_tuple_store.py#L717)
on 401, and the [shared client](../../../../src/nexus/db/t2/_refreshable_client.py#L1252)
also retries a 401. The observed count matters for the production prompt
budget. The fixture measured local hook duration with a warm MCP process.
It did not measure remote latency or cold startup.

## Repeat the run

Use the [engine prerequisites](engine-mailbox-read.md#repeat-the-experiment)
and set the three paths to a matching installation. Set
`RDR268_TEST_PYTHON` if the test interpreter is outside the checkout.
From the checkout root run the following commands.

```bash
export RDR268_CODEX=/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex
export RDR268_INSTALLED_LAUNCHER="$HOME/.codex/plugins/cache/nexus-local/conexus/8.7.1/launch/codex_session.py"
export RDR268_MCP_PYTHON="$HOME/.local/share/nexus-codex/f72b493549/runtime/bin/python"
bash docs/rdr/evidence/rdr-268/engine/run.sh combined
```

The runner prints its private temporary directory. Inspect `events.jsonl`
for the MCP checks and `wire.jsonl` for the Codex hook and turn events.
Model inputs stay in memory. The test removes the temporary plugin server
definitions and configuration and stops its engine and database on exit.

The copied launcher loads a research wrapper. The normal desktop UI,
a disconnected service, the sender label, and delivery through claim and
acknowledgment remain separate checks. This test covers an absent route
on a reachable engine.
