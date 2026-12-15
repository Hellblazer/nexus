# RDR-268 research evidence

## What the experiment establishes

Codex can run a prompt-time MCP hook through its owning thread's live Nexus
connection. The tested tool derived the read destination from that
connection's identity. Two simultaneous Codex threads received distinct
canaries, which are synthetic messages with unique markers. Each hook
returned its own canary and refused a request for the other's mailbox before
issuing a tuple read. This is evidence for a scoped hook entry point. Generic
tuple reads are intentionally available within a tenant.

The run used two real Nexus MCP processes from the installed `f72b493549`
client, a local Nexus JAR with Postgres, a newly minted test tenant and a
disposable Codex profile. The only model endpoint was a local fake that
recorded model inputs and returned fixed protocol responses. That isolates
what Codex actually sends to the model from what a model might answer.
The copied launcher used the installed preview's hash checks and identity
setup, with its final handoff redirected to a temporary wrapper that
registered the test tool. No installed hook or plugin files were changed.

## Results

| Check | Observed |
| --- | --- |
| Untrusted hook | The first turn completed without executing the hook or adding its result. Trusting the disposable profile's exact hash enabled the hook. |
| Two threads on one App Server | Two live MCP processes held separate mailboxes. Each thread first requested the other mailbox and received a refusal with zero tuple reads. Both then read their own canaries twice. No message was consumed. |
| Model input | The hook delivered the result through an MCP text block containing Codex hook JSON. The fixture recorded it at the model endpoint. A differently scoped denial contained no fresh mail data. |
| Sender scope | The canaries were sent through the two live Nexus connections using their own default sender. Earlier live transport checks established warning behavior. This probe focused on destination scoping. |
| No identity | A deliberately unbound connection added no mailbox data. The prompt completed. |
| Fork | The fork received a third mailbox and was refused fresh access to its parent's mailbox. The fork still inherited a parent canary that an earlier hook had already put into model-visible history. |
| Restart and resume | The same Codex thread ID acquired a new ephemeral Nexus address and was refused access to its old mailbox through the test tool. `CODEX_THREAD_ID` was absent in the tested launcher environment. |
| Manual compaction | The same mailbox and MCP process survived an explicit App Server compaction. The next prompt read the owner's canary. |
| Timeout | A five-second fixture operation reached the three-second MCP hook budget. The hook reported failure, its late result was omitted, and the turn completed in about 3.0–3.1 seconds in repeated runs. Across the desktop-bundled runs, successful loopback reads took roughly 4–11 ms inside the tool. |
| Desktop package discovery | In a separate marketplace install into a disposable profile, Codex 0.177.4 bundled with ChatGPT Desktop 26.1209.41427 discovered an explicitly declared portable hook. A four-case check varied the explicit manifest path and the presence of the bundled MCP manifest. The explicit hook path worked in both cases. Default discovery did not discover the hook in either case. |
| Bundled hook trust | The fixture accepted the declaration and content hashes of one plugin hook. Its sibling remained untrusted. Changing the trusted hook definition changed its status to modified. |
| Bundled hook and server together | A disposable portable plugin installed through the local marketplace ran the full mailbox matrix again using its own bundled MCP server. The manifest explicitly declared the hook. The test server loaded with a bare executable name and portable stdio fields. A prior attempt reused direct-config fields and an absolute executable, leaving the MCP server absent. |

## Security and deployment boundaries

The experiment used a test-only selector to exercise explicit refusals. Its
tool checked the selector against the process identity and constructed the
actual read scope itself. The production hook should call an argument-free
tool and include no prompt text or mailbox selection in its input. Hook
output should contain fixed notices and references, since Codex can retain
model-visible context in thread history.

The tool used the existing tenant-authenticated `tuple_rd` after its local
owner check. The [engine experiment](engine-mailbox-read.md) subsequently
tested a dedicated owner-only read, including a rebind after fetch. The
[combined experiment](combined-hook-engine.md) then connected the packaged
hook to that read. Generic tuple reads retain their existing tenant scope.

The bundling experiments used the desktop binary and a local marketplace
in a disposable profile. The desktop UI flow remains untested. Manual compaction was exercised through a
synthetic response, not a real model. The timeout used a slow fixture
handler. A disconnected or unavailable real Nexus endpoint, cold prompt
startup, the full cross-host workflow in a freshly trusted desktop plugin,
and a native review pair still need end-to-end runs.

## Reproduce the scope and lifecycle probe

Use a checkout with its current gate JAR and the repository test dependencies.
The probe takes the repository's local suite lease. Supply a tested local
Nexus private preview interpreter and its installed Codex launcher. The
engine, tenant, fake model, Codex profile and hook all stay local. Copy the
files to a short temporary directory before running. The temporary profile's
Nexus test credential is removed when the run exits. Inspect
`events.jsonl` and `wire.jsonl` in the disposable directory for evidence.

```bash
probe_dir=$(mktemp -d /tmp/rdr268.XXXXXX)
cp docs/rdr/evidence/rdr-268/run.py docs/rdr/evidence/rdr-268/spike_mcp.py "$probe_dir/"
export PYTHONPATH="$PWD"
export NX_TEST_PG_ROOT="$probe_dir/pg"
export RDR268_CODEX=/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex
export RDR268_INSTALLED_LAUNCHER="$HOME/.codex/plugins/cache/nexus-local/conexus/8.7.1/launch/codex_session.py"
export RDR268_MCP_PYTHON="$HOME/.local/share/nexus-codex/f72b493549/runtime/bin/python"
mkdir -p "$NX_TEST_PG_ROOT"
uv run python - "$probe_dir/run.py" <<'PY'
import runpy
import sys
from tests._suite_lease import acquire

release = acquire("RDR-268 local mailbox spike", wait_seconds=40)
if not callable(release):
    raise RuntimeError("could not acquire the local substrate lease")
try:
    runpy.run_path(sys.argv[1], run_name="__main__")
finally:
    release()
PY
```

To repeat the portable-marketplace run, use a fresh temporary directory and
set `RDR268_PACKAGED=1` before the command. Leave it unset to include the
direct-profile unbound case. Both paths check untrusted and trusted hook
behavior. The saved portable-marketplace recipe was rerun successfully
from a fresh temporary directory. The packaged probe removes its two temporary copies of the test
server definition when it exits.

## References

- Reports `nexus_rdr/268-research-1` through `268-research-6`.
- Engine contract and regression tests. [RDR-253](../../rdr-253-session-identity.md) ·
  [TupleHandler](../../../../service/src/main/java/dev/nexus/service/http/TupleHandler.java) ·
  [IdentityFenceTest](../../../../service/src/test/java/dev/nexus/service/IdentityFenceTest.java)
- Codex documented lifecycle and packaging. [Hooks](https://learn.chatgpt.com/docs/hooks#mcp-tool-hooks) ·
  [App Server](https://learn.chatgpt.com/docs/app-server) ·
  [Plugin packaging](https://developers.openai.com/plugins/build/plugins)
- Codex source tagged `rust-v0.177.4`. The executor selects the current
  thread's MCP runtime and attaches its thread ID. The hook runner uses text
  blocks as hook output. [Executor](https://github.com/openai/codex/blob/rust-v0.177.4/codex-rs/core/src/hook_mcp_executor.rs#L27-L49) ·
  [Output parsing](https://github.com/openai/codex/blob/rust-v0.177.4/codex-rs/hooks/src/engine/mcp_runner.rs#L103-L180) ·
  [Portable stdio parser](https://github.com/openai/codex/blob/rust-v0.177.4/codex-rs/codex-mcp/src/agent_plugin_config.rs#L35-L65)
