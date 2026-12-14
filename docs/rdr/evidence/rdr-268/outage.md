# RDR-268 prompt delivery under cold start, outage and token expiry

On 2026-12-13 the [outage driver](outage.py) measured what the packaged
`UserPromptSubmit` hook delivers in four situations: a cold MCP process,
started both through the fixture's launcher and through the shipped
launcher; an engine that refuses connections, hangs, or answers with a
server error; an identity token the engine has expired, under the tenant
credential and under a data credential; and a lease whose own clock has
passed the token's expiry, as after a sleep. It also waited for the
identity lease's own token refresh and checked that one MCP process kept
delivering after each outage ended.

The [MCP helper](outage_mcp.py) makes the same `mailbox_peek` call as
[continuity_mcp.py](continuity_mcp.py), with the same 2 s request
timeout, one retry, and the same per-invocation delivery tag. It also
records every tuple request the read makes, with its time, its status
and which identity and T1 session headers it carried. It records every
identity bind the process makes, with its event and outcome. It adds
three research tools: one makes the next `/mailbox_peek` responses carry
a chosen status, one steps the lease's wall clock, and one returns the
lease's identity, generation, credential scope, token hash prefix,
expiry, clock and lapse flag.

## What ran

The run used Codex 0.177.4 from the desktop bundle as an App Server over
stdio, a disposable profile under `/tmp/rdr268.*`, the Nexus preview MCP
runtime at `f72b493549`, a synthetic tenant, a local PostgreSQL cluster
and the experimental engine JAR, as in the
[continuity experiment](continuity.md#what-ran). The loopback model
fixture recorded each `/v1/responses` request. The driver took the suite
lease. The hook timeout in `hooks.json` is 3 s. In the packaged fixture
the MCP definition lives in the installed plugin's `mcp.json`, which
carries no `startup_timeout_sec` or `tool_timeout_sec`; `configure()`
drops the profile's `[mcp_servers.nexus]` section when it installs the
plugin. Both cold-start cases ran with Codex's default MCP timeouts.

The driver ran in this order.

1. C1, four cold starts through the fixture launcher. That launcher is a
   copy of the installed preview launcher whose `execv` of `nx-mcp` is
   replaced by running the helper in the same process, started by the
   runtime's Python directly. Each run started a new App Server, started
   a thread, and sent the first prompt at once. A background poller
   watched `nexus.identity_records` and sent one synthetic message to
   the new identity as soon as it appeared. A second prompt followed on
   the same thread.
2. One App Server with four threads named expire, control, outage and
   sleep, one synthetic message pending for each identity, and one
   baseline prompt on each thread. These MCP processes held the
   synthetic tenant's token.
3. Refused. The engine was stopped by `stop_engine` (SIGTERM to its
   process group), one prompt went to the outage thread, and the engine
   was restarted on the same port and database. One recovery prompt
   followed.
4. Hung. The restarted engine pid, checked with `ps` to be the
   `engine-spike.jar` under the run directory, got SIGSTOP. One prompt
   went to the outage thread and the driver waited 12 s for the read to
   finish. SIGCONT followed in a `finally` block, then one recovery
   prompt.
5. Injected faults. The research tool made `/mailbox_peek` answer 502,
   one prompt followed, then the same with 500, then one recovery prompt
   with the fault cleared. The fault sits in the HTTP transport under
   the tuple client, so the client's own retry code sees the status.
6. Expired. An SQL update set the expire identity's token row to have
   expired one second earlier, as the combined run did. One prompt went
   to the expire thread. Nothing told the client.
7. C4s under the tenant credential, on the sleep thread, described below.
8. Refresh. The driver read the expire and control leases every 15 s
   until 840 s after the bind, or until both tokens changed. Then one
   prompt went to the sleep thread and one to each of the control and
   expire threads. Last, a `config/mcpServer/reload` request and one
   prompt on the sleep thread.
9. C4d and C4s under a data credential. The driver checked that the
   engine is on loopback, then issued a `mint-locked` credential for the
   synthetic tenant through `POST /v1/service-tokens/issue`, the
   operator route `nx service token issue --scope mint-locked` calls,
   authorized by the engine's boot bearer. A new App Server started two
   threads whose MCP processes held `NX_MINT_TOKEN` and `NX_MINT_TENANT`
   and no `NX_SERVICE_TOKEN`, so the client minted its own data tokens.
   On the first thread: a baseline prompt, the SQL expiry, one prompt, a
   wait for the lease to refresh or lapse, two more prompts, a
   `config/mcpServer/reload` request with one prompt after it, then a
   clean App Server exit, a new App Server and `thread/resume` with one
   prompt, and mail to the new identity with one prompt after it. The
   second thread ran C4s.
10. C1s, four cold starts through the shipped launcher, described below,
    then one start with the shipped launcher unchanged.

For C4d the driver wrote the mint credential to a mode 0600 file in the
run directory. At process start the helper moved it into
`NX_MINT_TOKEN` and `NX_MINT_TENANT` and removed `NX_SERVICE_TOKEN`,
before any Nexus module read a credential. Those are the variables a
managed install sets. The file was deleted when C4d ended. So were the
data-token cache files the client wrote under the run's config
directory, `data_token_lease.*` and `data_token_mint_lock.*`. No MCP
process of the run was left to recreate them.

### How C4s stands in for a sleep

The lease takes an injected wall clock and keeps a monotonic clock
paired with it (`IdentityLease.__init__`,
`src/nexus/mcp/identity_lease.py` L142 to L186, the pairing at L170 to
L172). The research tool replaced the wall clock with the real time plus
4000 s, more than the one-hour token life, and left the monotonic clock
alone. After a real sleep the wall clock jumps and the monotonic clock
does not, and `_observe_wake` (L288 to L306) reads a wall gap that
exceeds the monotonic gap by more than `WAKE_JUMP_S` as a wake. The tool
reproduces that gap for the lease. The engine's clock would also have
passed the token's expiry during such a sleep, so the driver expired the
engine's row with the same SQL update as the expired case.

The rest of the MCP process kept real time: the token-file reader in
`token_header`, the data-token manager and the HTTP client. A real sleep
would also have dropped sockets and moved every clock. A SIGSTOP of the
MCP process would move both clocks together, and it would have to last
over an hour to pass the token's life, so it was not used.

### C1s wiring

The shipped definition is the `nexus` entry of `codex/conexus/mcp.json`:
`uv run --no-config --no-project --python >=3.12
${PLUGIN_ROOT}/launch/codex_session.py`. The driver wrote that entry,
with the `$schema` field Codex requires and no timeout fields, into the
disposable profile's installed fixture plugin, put the launcher at
`launch/codex_session.py` beside it, and re-trusted the hook under the
new plugin hash. No file under `~/.codex` or the live install changed.

The shipped launcher refuses this commit's runtime. It accepts an `nx`
only when its base version is above 8.7.1
(`codex/conexus/launch/codex_session.py` L33), and both
`pyproject.toml` and the preview runtime report 8.7.1. C1s therefore
measured a copy with one line changed, `<=` to `<` in that comparison.
The inline `packaging` dependency, `nx --version` and the `execv` of
`nx-mcp` are unchanged. The launcher finds `nx-mcp` on `PATH`, so the
MCP environment's `PATH` named a directory holding the runtime's `nx`,
`uv`, and an `nx-mcp` that runs the research helper with the runtime's
Python, so the hook still had its tool. uv used a cache inside the run
directory (`UV_CACHE_DIR`), emptied before run 0 and kept for runs 1 to
3. It found the user's uv-managed Python 3.12 through
`UV_PYTHON_INSTALL_DIR`, with `UV_PYTHON_DOWNLOADS=never` so that it
could not install one there.

## Which credential a Codex MCP process holds

The Codex launcher gives the MCP process no credential of its own.
`scripts/codex/codex_session.py` (L38 to L47), and the installed preview
launcher at
`~/.codex/plugins/cache/nexus-local/conexus/8.7.1/launch/codex_session.py`
(L17 to L26), remove `NX_T1_SESSION` and `NX_T1_SESSION_ID`, set
`NX_MCP_HOST=codex` and `NX_SESSION_ID` to a UUID derived from
`CODEX_THREAD_ID`, and exec `nx-mcp`. The lease builds its engine client
with `IdentityClient.from_config` (`src/nexus/mcp/identity_lease.py`
L714). That client takes the credential `nx` resolves
(`src/nexus/identity/bind_client.py` L228 to L247). In
`select_service_token` (`src/nexus/db/service_endpoint.py` L796 to L839)
the order is the env or saved `service_token`, then the local
supervisor's lease token, then a mint credential. A static token or the
supervisor's token yields a tenant-scope client. Only a mint credential
yields a client with `scope=data` (bind_client.py L247), which presents
the data tokens it mints.

The local supervisor's token is the cluster's root `NX_SERVICE_TOKEN`
(`src/nexus/daemon/storage_service_daemon.py` L1499 to L1526), and the
engine counts root as tenant scope (`IdentityHandler.tenantScope`,
`service/src/main/java/dev/nexus/service/http/IdentityHandler.java`
L116 to L118). Managed users hold a mint credential
(`docs/configuration.md` L64, `docs/managed-onboarding.md` L13 to L17).
A local install therefore refreshes without the token guard, and a
managed install with a mint credential refreshes under it. The engine
asks for the identity's own live token only from a data credential:
`IdentityHandler` calls `selfService` for `refresh` and `fork` (L391 to
L396), and `selfService` returns at once for tenant scope (L182 to L185)
and otherwise refuses with 403 `identity_token_required`.

## Results

The recorded run is `/tmp/rdr268.OFQVdf`. It exited 0.

| Step | Hook | Hook ms | Read attempts | Read result | New notice | Mail row |
|---|---|---|---|---|---|---|
| C1 cold, fixture launcher, 4 runs | completed | 598 to 921 | 1 | ok | yes, all 4 | pending |
| C1s cold, shipped launcher, 4 runs | completed | 1728 to 2240 | 1 | ok | yes, all 4 | pending |
| C1s, shipped launcher unchanged | failed | 0 | 0 | MCP refused to start | none | none sent |
| Refused | completed | 12 | 2 | ConnectError | none | pending |
| Hung | failed | 3001 | 2 | ReadTimeout | none | pending |
| 502 | failed | 3002 | 4 | 502 | none | pending |
| 500 | completed | 4 | 1 | 500 | none | pending |
| Expired, tenant credential | completed | 18 | 4 | 401 | none | pending |
| After each outage, tenant credential | completed | 10 to 43 | 1 | ok | yes | pending |
| C4s tenant, after the clock step | completed | 2 to 3 | 0 | no read | none | pending |
| C4s tenant, after reload | completed | 3 | 0 | no read | none | pending |
| C4d baseline, data credential | completed | 11 | 1 | ok | yes | pending |
| C4d expired | completed | 24 | 4 | 401 | none | pending |
| C4d after the lapse, two prompts | completed | 2 to 3 | 0 | no read | none | pending |
| C4d after reload | completed | 2 | 0 | no read | none | pending |
| C4d after restart and resume | completed | 480 | 1 | ok, new identity | old reference absent | pending |
| C4d mail to the new identity | completed | 19 | 1 | ok | yes | pending |
| C4s data, after the clock step and after reload | completed | 2 to 3 | 0 | no read | none | pending |

Each prompt in the table completed its turn with one model request. Where
the hook failed, Codex dropped its output and the turn went on without
it. A failed or skipped read put no notice in the model input, and the
mail stayed pending, since the hook only peeks.

### Cold start

C1 measures the fixture launcher and C1s the shipped launcher, in the
same run.

| Measure (ms) | C1 min | C1 median | C1 max | C1s min | C1s median | C1s max |
|---|---|---|---|---|---|---|
| `turn/start` sent to `hook/completed` | 1710 | 1768 | 1991 | 2762 | 3099 | 3298 |
| Hook run duration reported by Codex | 598 | 647.5 | 921 | 1728 | 2058.5 | 2240 |
| MCP startup, from `mcpServer/startupStatus/updated` | 1699 | 1752 | 1974 | 2751 | 3082.5 | 3274 |
| `thread/start` to MCP ready | 1708 | 1773.5 | 2012 | 2776 | 3103 | 3296 |
| `turn/start` to the MCP tool starting its read | 1699 | 1753.5 | 1979 | 2749 | 3082 | 3280 |
| MCP read | 7 | 8.5 | 14 | 8 | 9.5 | 11 |
| Turn | 1856 | 1883.5 | 2041 | 2775 | 3129 | 3379 |

C1s run 0, with the empty uv cache, took 2762 ms from send to
`hook/completed`, with a hook duration of 1728 ms and MCP startup of
2751 ms. Runs 1 to 3, with the warm cache, took 2957 to 3298 ms (median
3241), with hook durations of 1910 to 2240 ms and MCP startup of 2943 to
3274 ms. The cold-cache run was not slower here. In every C1s run `ps`
showed the MCP process's parent as `uv run --no-config --no-project
--python >=3.12 .../launch/codex_session.py`.

In both cases `hook/started` came 1.03 to 1.17 s after the prompt was
sent, and the MCP tool began its read as soon as the server reported
ready. The hook's 3 s timer runs from `hook/started`, so the wait for
MCP startup counted against it. About 2.1 to 2.4 s of budget was left
with the fixture launcher and 0.8 to 1.3 s with the shipped launcher,
whose startup took about 1.3 s longer at the median. The mail was seeded
4 to 58 ms before each read request.

With the shipped launcher unchanged, Codex reported the MCP server as
starting and never ready, the hook failed at once, and the prompt went
out without mail. Run directly after the experiment with the same
environment, the launcher printed `This plugin needs Nexus session
identities. Run nx upgrade and reconnect.` and exited 1.

MCP startup through the fixture launcher varied between runs on the same
machine: 1919 to 2101 ms in `/tmp/rdr268.kJ20WI`, 2516 to 2776 ms in
`/tmp/rdr268.Cy786e`, 2180 to 2601 ms in `/tmp/rdr268.ktSPgp`, 1862 to
2160 ms in `/tmp/rdr268.cVlIaK`, 1870 to 2022 ms in
`/tmp/rdr268.vvAXXS`, and 1699 to 1974 ms here. Every cold prompt
delivered in every run.

### Retries by failure class

The tuple client's retry axes are in
`src/nexus/db/t2/_refreshable_client.py`. The endpoint axis (L1225 to
L1282) catches a 401 or a connection-class error that
`_is_retryable_endpoint_error` (L187 to L265) accepts, invalidates and
re-resolves the endpoint, and tries once more. A `ReadTimeout` takes that
path only when `retry_read_timeout` is set (L1241). The gateway axis,
`_once_with_gateway_retry` (L1284 onward), retries 502, 503 and 504 after
sleeping 2, 5 and 10 s (`_GATEWAY_RETRY_SLEEPS`,
`src/nexus/db/gateway_backoff.py` L32) and propagates every other status
at once. A 503 also writes the shared gateway hold. Under the gateway
axis, `HttpTupleStore._request_once`
(`src/nexus/db/t2/http_tuple_store.py` L717 to L758) resends a 401 once
without the `X-Nexus-T1-Session` header. `request_with_identity`
(`src/nexus/identity/token_header.py` L349 to L362) resends after a 401
only when the token file holds a different token, or for a send. A peek
is neither.

| Class | Predicted attempts | Attempt times (s) | Read ends | Hook |
|---|---|---|---|---|
| Refused | 2 (endpoint retry) | 0.001, 0.007 | 7 ms | completed, 12 ms |
| Hung | 2 (endpoint retry of ReadTimeout) | 0.002, 2.005 | 4007 ms | failed at 3001 ms |
| 502 | 4 (gateway sleeps 2, 5, 10) | 0.001, 2.003, 7.011, 17.015 | 17015 ms | failed at 3002 ms |
| 500 | 1 | 0.001 | 2 ms | completed, 4 ms |
| Expired 401 | 4 | 0.002, 0.007, 0.011, 0.014 | 15 ms | completed, 18 ms |

The four 401 attempts are two passes of the endpoint axis, each with the
header-drop resend inside it. The recorded headers show it: the T1
session header was present on attempts 1 and 3 and absent on attempts 2
and 4, and the identity token header was on all four. The same pattern
held for the C4d expired read.

The hang cost of about 4 s comes from this helper's `timeout=2.0` with
one retry. A different request timeout would change it.

For hung and 502 the MCP tool kept working after Codex had failed the
hook: the hung read ended 1 s later, the 502 read 14 s later. The 14 s
came from the gateway retry sleeping on, because the helper's peek ran
outside any `mint_deadline` block (`src/nexus/db/data_token.py` L495).
The client reads that deadline through `_hook_deadline_left`
(`_refreshable_client.py` L514). Inside one, the gateway retry raises
instead of sleeping past what is left (L1381 to L1390). The existing
hook callers set it: `src/nexus/mcp/push_notices.py` L56 to L59 and
`src/nexus/hooks/t2_prefix_scan.py` L466 to L468. A production hook can
cap the retry the same way, but this helper did not.

### Token refresh under the tenant credential

The lease (`src/nexus/mcp/identity_lease.py`) runs every 60 s
(`HEARTBEAT_S`, L57). A refresh is due when the token has less than
`refresh_below` of its life left (`src/nexus/identity/token_contract.py`
L91 to L94), 3000 s of the one hour the engine issues
(`IdentityTokenStore.TTL_SECONDS`,
`service/src/main/java/dev/nexus/service/db/IdentityTokenStore.java`
L41). The refresh is a bind with event `refresh` that sends the lease's
token only while the lease's own clock says it is live (`_refresh` L437
to L461, `_live_token` L409 to L413). A 403 `identity_token_required`
reply sets the lapse flag and logs `TOKEN_LAPSED_NOTICE` (L76, `_lapse`
L415 to L435). After that, refreshing stops until a new bind writes a
fresh token. A process session whose token the lease itself sees as
expired lapses in `_maintain` (L361 to L365) before any refresh.

Both leases refreshed between 592 and 607 s after the bind, which is when
the remaining life first fell under 3000 s on a heartbeat. Each kept its
identity and generation 1, got a new token hash and a later expiry, and
stayed unlapsed. The next prompt on each thread delivered its pending
reference.

The expire thread's token had been expired in the engine's table while
the lease still held its own unexpired expiry time. The one prompt sent
after the expiry got 401 and was dark. The lease then sent its scheduled
refresh, the engine answered 200 and minted a new token, since this
credential is tenant scope, and the one prompt sent after that delivered.
Two prompts show this, one on each side of the refresh.

### Token expiry under a data credential (C4d)

The C4d lease held `i9` at generation 1 under a client of scope `data`.
The baseline prompt delivered. After the SQL expiry the next read made 4
attempts, all 401, and the prompt was dark. On schedule the lease sent
its `refresh` with the token it still believed live and got 403
`identity_token_required`. That was the only refresh it sent. The poll
at 604 s after the bind showed the lease lapsed with its token
unchanged. The engine still listed `i9` as live under the MCP pid.

After the lapse the helper found no usable token and made no read, so
the next two prompts were dark at 2 to 3 ms each. A
`config/mcpServer/reload` request returned `{}`, no MCP startup
notification followed within 30 s, the MCP pid stayed the same, and the
prompt after it was dark. Delivery stayed dark for as long as that MCP
process lived.

A clean App Server exit ended `i9`. A new App Server with
`thread/resume` started a new MCP process, which bound a new ephemeral
identity `i11` at generation 1 with a data-scope client and an unlapsed
token. Its first read succeeded and did not show the pending reference
for `i9`, which stayed unconsumed with its seven-day lifetime under an
ended identity. Mail sent to `i11` delivered on the next prompt. Restart
restored delivery for the new address only.

### The sleep case (C4s)

Under the tenant credential the sleep thread's lease held `i8`. Under the
data credential the second C4d thread held `i10`. In both, the first
lease poll after the clock step, 2 s later, showed the lease lapsed, with
its token unchanged and no bind of any kind recorded after the step. The
lease lapsed in `_maintain` on its own clock before it tried anything,
under either scope, as the code reads. While lapsed the lease is not
bound, so its ticks skip `_maintain` (L267 to L270) and renew nothing.
The engine showed the identity live at the lapse and `lapsed`, still
under the same holder pid, 573 s (tenant) and 602 s (data) after the
step.

Every prompt after the step was dark with no read attempted: the one
right after the lapse, the one about ten minutes later, and the one
after a `config/mcpServer/reload`. The reload kept the same MCP pid in
both cases. Nothing tried short of a new MCP process recovered delivery.
By the C4d result, a restart binds a new identity and leaves the old
mail behind.

### What the user sees after a lapse

The lapse notice reached neither the model nor the watched App Server
notifications (`hook/`, `turn/`, `thread/` and `mcpServer/`). It appeared
in no model input. Each lapsed MCP process logged it as a warning, for
`i8`, `i9` and `i10`:
`event='identity_token_lapsed' consequence='identity expired during
sleep. Reconnect a standalone MCP server or restart the host session.'`
In this run it was found in Nexus's `nx/logs/mcp.log` only. In the
earlier run `/tmp/rdr268.cVlIaK` the Codex profile's `logs_2.sqlite`
also held it, where Codex records MCP stderr at INFO under
`codex_rmcp_client::stdio_server_launcher`. In this run that database
did not hold it. A Codex user would see only prompts that carry no mail,
unless they read those logs.

## Hypotheses

Each verdict comes from `judge()` in the continuity driver: confirmed when
every gate holds, refuted when the stated refutation condition holds, and
gate red otherwise. A red gate fails the run with exit 1.

C1, fixture launcher. A cold MCP process makes the first prompt's hook
miss its budget, so the first prompt is dark. Refuted. All 16 validity
gates held: for each of four runs, mail seeded before the read request,
the turn completed with one model request, the row present and pending
after the cold prompt, and the next prompt delivered. Both hypothesis
gates were false: no cold hook exceeded the budget or failed, and every
cold prompt carried its notice.

C1s, shipped launcher. The same hypothesis. Refuted. All 25 validity
gates held:
- "launcher is the shipped file with only the version floor changed"
- "MCP definition is the shipped nexus entry with no timeout overrides"
- "hook trusted under the shipped definition"
- "uv cache empty before run 0"
- "4 runs recorded"
- for each of runs 0 to 3: "MCP started by uv run of the shipped
  launcher", "mail seeded before the read request", "turn completed with
  one model request", "row present and pending after the cold prompt"
  and "next prompt delivered"

Both hypothesis gates were false: "every cold hook exceeded the budget or
failed" and "no cold prompt carried a notice". No run went over budget.
The unchanged shipped launcher's refusal is recorded beside the verdict,
not gated.

C2. With the engine refusing connections, the hook completes quickly and
dark, and the mail is kept. Confirmed, with gates "prompt completed with
one model request and no notice", "read failed", "hook completed within
budget" and "mail kept" all true.

C2b. With the engine stopped by SIGSTOP, the hook fails at its 3 s
timeout, the prompt goes dark, and the mail is kept. Confirmed, with
gates "SIGSTOP and SIGCONT sent to one verified engine pid" (both entries
name pid 61297 with a command running `engine-spike.jar`), "prompt
completed with one model request and no notice", "hook stopped near the
3 s budget" (3001 ms in the 2500 to 4000 window), "read finished while
stopped and failed" and "mail kept" all true.

C3. Each failure class makes the number of attempts the cited code
predicts, ends dark, and has a hook status that matches whether it fit
the budget. Confirmed. All 16 gates held: attempts equal to 2, 2, 4, 1
and 4 for refused, hung, 502, 500 and expired 401, no notice in each
prompt, hook completed exactly where the duration was within 3 s, and
the mail kept after the injected faults.

C4, live refresh. The lease refreshes a live token through its normal
path, keeping identity and generation, and delivery continues. Confirmed,
with gates "lease state readable", "token refreshed by the lease",
"expiry extended", "same identity and generation", "not lapsed" and "next
prompt delivered with the same identity and generation" all true.

C4, expired token under the tenant credential. A token the engine has
expired has no refresh path, so the lease lapses and delivery stays dark.
Refuted. The validity gates held: "expired prompt dark with 401", "mail
kept after the dark prompt" and "same MCP pid throughout". The hypothesis
gates "lease lapsed" and "next prompt still dark" were false, and "mail
still pending" was true. The refutation also required a refresh bind
after the expiry that the engine answered with 200, and there was one,
for `i5` at generation 1. The token hash prefix went from `a8d9d8218f58`
to `e2a8f5c4bcbc` and the next prompt delivered. This holds for a
tenant-scope credential, the kind a local install's MCP holds.

C4d, expired token under a data credential. The lease lapses with 403
`identity_token_required` and delivery stays dark. Confirmed, with all
eleven gates true. The validity gates were "mint-locked credential issued
through the operator route", "MCP lease holds a data credential" (the
helper ran with the mint credential, the lease client's scope was
`data`, and every recorded bind was data scope), "baseline delivered
under the data credential", "expired prompt dark with 401", "mail kept
after the dark prompt" and "same MCP pid throughout" (pid 84918). The
hypothesis gates were "refresh refused with 403 identity_token_required",
"lease lapsed", "token unchanged" (hash prefix `c91efea154ae`), "next
prompt still dark" and "later prompt still dark". The reload and restart
results are recorded but not gated.

C4s, tenant credential. The lease lapses on its own clock with no
refresh attempt, and delivery stays dark under tenant scope. Confirmed,
with all ten gates true. The validity gates were "lease client holds
tenant scope", "baseline delivered before the sleep", "lease clock
stepped past the token's expiry" (with the monotonic clock still
paired), "mail kept after the dark prompt" and "same MCP pid throughout"
(pid 61053). The hypothesis gates were "lease lapsed on its own clock",
"no refresh attempt after the clock step", "token unchanged", "prompt
after the lapse dark" and "later prompt still dark".

C4s, data credential. The same hypothesis under data scope. Confirmed,
with the same ten gates true: scope `data`, pid 85026.

C5. After each outage ends, the same MCP process delivers again, and the
identity stays live at the same generation. Confirmed, with gates "after
restart: same MCP pid delivered", "after restart: identity live, same
generation", "after SIGCONT: same MCP pid delivered", "after SIGCONT:
identity live, same generation", "after injected faults: delivered" and
"token generation unchanged" all true. The outage identity `i7` stayed
live at generation 1 under holder pid 61051 throughout.

## Signals sent

The driver signalled only engine processes it had started and checked.
`stop_engine` sent SIGTERM to the process group of engine pid 58188. The
restarted engine, pid 61297, got SIGSTOP and then SIGCONT. The run summary
records each signal with the pid's full command. C4d, C4s and C1s sent no
signals; their App Servers exited when their stdin closed.

## Recorded but not gated

The summary also records the App Server startup time (124 to 199 ms for
the C1 runs), every hook notification with its emit and receive times,
the per-request times, statuses and header presence, every identity bind
the MCP processes made, the lease polls, the row and identity states
around each step, the reload and restart outcomes, the uv and `nx`
versions, the unchanged shipped launcher's startup status, and each place
the lapse notice text appeared in the run directory. Notices carried from
earlier turns in thread history are counted separately from notices new
on each prompt.

## Earlier attempts

`/tmp/rdr268.kJ20WI` exited 1 with C1, C2, C2b, C3 and the C4 expired
verdict gate red. Its C1 red came from a race. Run 0 seeded the mail 3 ms
after the tool started, yet that read still returned the reference, so
the row was committed before the engine's query. The C1 gates now compare
against the read request itself, not the tool's start. The C2, C2b and
C3 reds came from the driver: its "no notice" test counted every notice
in the model input, and that input carries the thread's history. The
counts it saw (1, 2, 3 and 3 on the outage thread, 1 on the expire
thread) equal the number of earlier delivered prompts on each thread.
The driver now counts a notice for a prompt only when no earlier captured
request carried it. Its C4 expired gate set required both a lapse and a
recovery, which no outcome can meet. Engine pid 11222 got the group
SIGTERM, and pid 16286 got SIGSTOP and SIGCONT.

`/tmp/rdr268.Cy786e` exited 0 with the corrected gates, before C4d, C4s
and C1s existed. Engine pid 92413 got the group SIGTERM, and pid 932 got
SIGSTOP and SIGCONT.

`/tmp/rdr268.ktSPgp` stopped at the start of C4d with exit 1. The driver
looked for `NX_SERVICE_TOKEN` in the profile's `config.toml`, but the
packaged fixture keeps the MCP environment in the installed plugin. No
C4d prompt ran. Engine pid 77771 got the group SIGTERM, and pid 83936 got
SIGSTOP and SIGCONT.

`/tmp/rdr268.cVlIaK` exited 0 with C4d added, before this round's gate
fixes, C4s and C1s. Its C4d result matches the recorded run. Engine pid
24414 got the group SIGTERM, and pid 30067 got SIGSTOP and SIGCONT.

`/tmp/rdr268.vvAXXS` stopped in C1s run 0 with exit 1, after every other
case had run. Codex rejected the C1s plugin definition, `failed to parse
plugin MCP config: missing field $schema`, so the thread had no `nexus`
server. The definition now carries the shipped file's `$schema`. Engine
pid 96857 got the group SIGTERM, and pid 1488 got SIGSTOP and SIGCONT.

## Boundaries

These are loopback latencies on one laptop, with a local engine and
database and no network between the MCP process and the engine. No
remote deployment, proxy or gateway was involved, so a real 502 or 503
was not seen; the injected status stands in for it. A 503, the shared
gateway hold it writes, and a hook deadline reaching the tuple client
were not exercised.

The desktop UI flow did not run, so what a user sees is inferred from the
model input, the watched App Server notifications and the log files.
Across runs MCP startup through the fixture launcher was 1.7 to 2.8 s and
through the shipped launcher 2.8 to 3.3 s. A slower startup was not
tried; by the margins above, a startup about 1 s slower than these would
fail the hook with the shipped launcher. C1s needed a one-line change to
the shipped launcher's version floor and a `PATH` shim for `nx-mcp`, and
its cold-cache run is one run with the user's Python already installed.

The expired cases changed only the engine's token row. The sleep case
moved only the lease's wall clock and the engine's row; the token-file
reader, the data-token manager and the network kept real time. The C4d
credential was a mint-locked credential on the loopback tenant, given to
the process through its environment, which stands in for a managed
install's saved `mint_token`. The data-token mint path's own expiry and
rate limit were not exercised, and neither was a rebind from a data
credential's own process. The lapse's effect on an explicit
`mailbox_send`, a claim or an ack was not tested; only the peek was.
The only reconnect path tried short of a restart was
`config/mcpServer/reload` with an unchanged config.

## Repeat the run

Use the [engine prerequisites](engine-mailbox-read.md#repeat-the-experiment)
and the paths from the [combined experiment](combined-hook-engine.md#repeat-the-run).
From the checkout root run the following commands.

```bash
export RDR268_CODEX=/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex
export RDR268_INSTALLED_LAUNCHER="$HOME/.codex/plugins/cache/nexus-local/conexus/8.7.1/launch/codex_session.py"
export RDR268_MCP_PYTHON="$HOME/.local/share/nexus-codex/f72b493549/runtime/bin/python"
export RDR268_TEST_PYTHON=/path/to/repository/.venv/bin/python
bash docs/rdr/evidence/rdr-268/engine/run_outage.sh
```

C1s needs `uv` on `PATH` and network access to PyPI for its empty-cache
run. The runner prints its private directory, one line per prompt, and
one verdict line per hypothesis naming any failed gate. It exits 1 when
any verdict is gate red. The whole run takes about 35 minutes, most of it
the two waits for a lease refresh. In that directory `outage.jsonl` holds
one record per prompt, `outage-summary.json` holds every record, the
lease polls, the signals, the C4d, C4s and C1s records and each verdict
with its gate values, `events.jsonl` holds one line per hook invocation
with its request headers, and `wire.jsonl` holds the watched App Server
notifications. The runner copies the helper into that directory under
the name `combined_mcp.py`, which `run.py` loads, and it stops its
engine and database on exit.
