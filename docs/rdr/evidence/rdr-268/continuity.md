# RDR-268 session continuity and pending mail

On 2026-12-13 the [continuity driver](continuity.py) took one Codex thread
through resume, compaction, fork, a clean App Server exit and an App Server
crash, and checked what the prompt hook delivered after each step. It used
the same packaged `UserPromptSubmit` hook and experimental owner-only read
as the [combined experiment](combined-hook-engine.md). The
[MCP helper](continuity_mcp.py) makes the same engine call as
[combined_mcp.py](combined_mcp.py). It adds one change: each notice carries
a delivery tag unique to that hook invocation. A reference whose tag
matches the current invocation was delivered on this prompt. A reference
with another tag reached the model only through inherited thread history.

## What ran

The run used Codex 0.177.4 from the desktop bundle as an App Server over
stdio, a disposable profile under `/tmp/rdr268.*`, the Nexus preview MCP
runtime at `f72b493549`, a synthetic tenant, and a local PostgreSQL cluster
behind the experimental engine JAR from the start. The loopback model
fixture recorded each `/v1/responses` request and returned a fixed empty
reply. It also records any request to `/v1/responses/compact`. The driver
took the suite lease and started no automated turns. Idle wake was out of
scope.

Before each transition the driver wrote a distinct synthetic project
marker (T2 project `rdr268_project`) and board marker (T2 project
`threads`), and seeded new synthetic mail to the relevant mailbox. Mail
went through the engine's tuple `out` route, except for three messages
sent through `mailbox_send` from another live thread: one to the first
address before the clean exit, the reply to the new address after it, and
one to the ended first address. For each prompt the driver recorded the
Codex thread and turn IDs, the MCP process ID, the mailbox address from
`tuple_subscriptions`, the token generation inside the MCP process, the
engine's binding state, generation and holder pid, the `hook/started` and
`hook/completed` events in `wire.jsonl`, the IDs the hook returned, and the
model input split by delivery tag.

The clean exit closed the App Server's stdin and let it exit. The crash
sent SIGKILL to the App Server only, at the pid the driver had started,
after `ps` showed that pid running the bundle's binary with `app-server
--listen stdio://`. Its MCP children were not signalled at that point.

## Results by transition

These figures come from `/tmp/rdr268.8BuNYk`. Thread IDs share the leading
segment `01a2727e`, so they are written by their second segment. T1 is
`01a2727e-5116-7a61-8872-50c530126c42`. Every binding was ephemeral, live
and at generation 1 when its prompt ran, and in every row the engine's
holder pid matched the MCP pid. Each prompt produced one `hook/started` and
one `hook/completed` with status completed. The hook time is the
`durationMs` Codex reported.

| Transition | Thread | MCP pid | Mailbox | Hook ms | Returned this prompt | Only in inherited history |
| --- | --- | --- | --- | --- | --- | --- |
| Warm control, second prompt | T1 | 55974 | i1 | 20 | 2, both pending refs | 0 |
| Fresh thread | T2 `5a2e...` | 56485 | i2 | 27 | 1, its own ref | 0 |
| Resume in place | T1, same ID returned | 55974 | i1 | 11 | 3 | 0 |
| Manual compaction | T1 | 55974 | i1 | 14 | 4 | 0 |
| Fork | F `6ace...` | 57356 | i3 | 26 | 1, its own ref | 4 parent refs |
| Parent after fork | T1 | 55974 | i1 | 11 | 5 | 0 |
| Clean exit, then resume | T1, same ID returned | 58835 | i6 | 28 | 0 | 5 old i1 refs |
| Reply to new address | T1 | 58835 | i6 | 11 | 1, the reply | 5 old i1 refs |
| Crash, then resume | T1, same ID returned | 65393 | i8 | 21 | 0 | 5 old i1 refs and the i6 reply |

The hook repeats every pending reference on every prompt, so a reference
returned again also sits in history from earlier prompts. The last column
counts only references the current hook did not return.

Resume in place is a negative control. The thread was already loaded in
the same App Server, so no process boundary was crossed. Resuming a thread
the server had unloaded was not tested.

Compaction completed as a turn with `turn/started` and `turn/completed`
and no hook event. The compact endpoint received no request. The fixture
counted 18 `/v1/responses` requests: 15 observed prompts, the untrusted
control, the held request below and one more. The extra request was not
attributed directly. By elimination it is the compaction turn's, answered
with the fixture's fixed empty reply. In this fixture, the first prompt
after compaction included no earlier hook output, while all three earlier
user prompts were still present. Before compaction each T1 prompt had
included the earlier hook outputs. A real model's compaction may keep
different items.

All 18 captured requests were scanned. None contained a message body or a
synthetic project or board marker. No marker appeared because the fixture
registers no `SessionStart` or compaction handler. The four references that
no prompt ever showed appeared in none of the 18 requests.

## Interrupts and retries

Thread D (`7323...`) had one pending message at `i4`.

| Case | Turn status | Hook events | Model request | Mail row | Next prompt |
| --- | --- | --- | --- | --- | --- |
| Interrupt while the engine query was paused after fetch | interrupted while the query was still paused, turn length 187 ms | started only | none | present, unconsumed, unclaimed | delivered the ref |
| Interrupt after the hook, model request held | interrupted | started and completed | one, containing the ref and no body or marker | present, unconsumed, unclaimed | delivered the ref again |

The hook only peeks, so an unconsumed row is guaranteed in both cases. The
informative part is what history keeps. In the first case Codex reported
the turn interrupted within 106 ms of the engine pausing its query. After
release the MCP process finished its read and returned the reference to
nobody, and that invocation's tag never appeared in a later model request.
In the second case the interrupted turn's hook output stayed in thread
history: the retry carried it as inherited context along with its own fresh
notice. The retry reused the interrupted prompt's marker with a new label.

## Read window

Thread E (`7d47...`) received nine messages in a row, a few milliseconds
apart.

| Step | Returned | Ninth ref |
| --- | --- | --- |
| Nine pending | The first eight seeded, in seed order | absent |
| Oldest claimed through `tuple_in`, not acknowledged | The same eight, the claimed ref included | absent |
| Claim acknowledged | Refs two through nine | delivered |

The experimental route's `handleMailboxPeek` in
[mailbox-read.patch](engine/mailbox-read.patch) calls `repo.rdp` with a
hard-coded limit of 8 and a null cursor, although `rdp` accepts a `since`
cursor. The read's
[readCondition and readQuery](../../../../service/src/main/java/dev/nexus/service/db/TupleRepository.java#L1287-L1309)
select rows that are unconsumed and unexpired, ordered by `created_at, id`
ascending. They do not look at claim state. Because the hook only peeks,
every message the session has seen but not acknowledged keeps its slot,
whether or not it was claimed. Mail beyond the eighth unconsumed row stays
hidden until something older is consumed or expires. Dead-lettered rows
were not tested.

## What happened to the old address

When the App Server exited cleanly, both of its ephemeral identities moved
to `ended` with no holder, still at generation 1. Immediately after the
restart the seven pending i1 messages were still unconsumed and unclaimed,
each with a 604,800 s lifetime from creation. Expiry was not observed. Two
of the seven had never been shown on any prompt. One of those two came
from the tuple `out` route and one from `mailbox_send`.

A tenant-bearer read with no identity token returned all the i1 IDs with
status 200. [handleRdp](../../../../service/src/main/java/dev/nexus/service/http/TupleHandler.java#L421-L435)
makes no fence call. The resumed thread's MCP process, now i6, tried to
claim from `mailbox/i1` and was refused: "this entry is fenced to identity
i1; only its holder can write it (this session is i6)". The rows were
unchanged afterwards.

A live thread then sent to the ended i1 with `mailbox_send`. The send
result carried no notice, and the sender's mailbox received no bounce. The
result was an ordinary success with a tuple ID, `to: i1`, `address_kind:
identity` and the sender's `from`. The sender's mailbox was empty before
the send and 2 s after it. The new row was unconsumed with a 604,800 s
lifetime. The send path checks the address shape only.
[resolve_send](../../../../src/nexus/tuple_directory.py#L121-L122) returns an
identity target for any `i<digits>` string, and
[mailbox_send](../../../../src/nexus/mcp/core.py#L9663) writes the tuple
without reading the identity's state. This was tested for an ended
ephemeral identity only.

The crash went differently in its timing. At the first check immediately
after the App Server was killed, both of its identities, i6 and its peer
i7, were still `live` at generation 1, each held by its MCP pid (58835 and
59433). Both MCP processes were still running. By the check 8 s later
both identities were `ended` with no holder, and both MCP processes were
still running. `ps` showed each as the preview runtime's `python` running
this run's `launcher.py`. The driver then sent SIGTERM to those two pids,
and both were still running 8 s after that. Neither was running when
checked after the run. What ended the identities was not traced. In the
previous run (`/tmp/rdr268.KmAwOv`) both identities were already `ended`
at the first check, so the delay before they end varies.

After the crash the resumed thread got a new address, i8. The two i6 rows,
the reply and one message no prompt had shown, stayed present, unconsumed
and unclaimed. The tenant read returned both. The claim by i8 on
`mailbox/i6` was refused with the same fence message.

The driver then rebound each ended identity through the engine's normal
bind route as a client with the tenant credential that knows the old
identity ID, using synthetic process evidence. It sent a `resume` event and
the current generation. Both rebinds returned 200 and moved the identity
from ended at generation 1 to live at generation 2 with a new token. With
that token the owner-only read returned exactly the old IDs, eight for i1
and two for i6, and a claim on each mailbox took the oldest of them. The
rebind was not sent from an MCP process's own data credential, and nothing
in the client sends it today.

## Hypotheses

Each verdict is gated on every condition named in it. A verdict is
confirmed only when all of its gates hold, and the driver exits nonzero
otherwise. The earlier runs `/tmp/rdr268.z6QtHV` and `/tmp/rdr268.Z8nyKJ`
agreed on H1 to H5 under looser gates. They predate the crash, send and
rebind steps. The run in `/tmp/rdr268.KmAwOv` passed an earlier version of
these gates.

H1, confirmed. Gates: the hook returned ok on the warm control, resume in
place and compaction prompts; compaction completed; the MCP pid (55974),
mailbox (i1), token generation (1), engine generation (1) and live state
were the same on all three; the engine's holder pid equalled the MCP pid;
resume returned T1's ID. Resume in place is a negative control.

H2 for the clean exit, confirmed. Gates: resume returned T1's ID with a
new address (i1 to i6); the hook returned ok on both resumed prompts; i1
was ended with no holder after the exit and again later; all seven old
rows were present, unconsumed and unclaimed immediately after the restart;
the five references shown before the restart were in inherited history on
both resumed prompts and were not returned by the hook; the two never-shown
references appeared in no model request; the reply to i6 was delivered; the
claim by i6 on `mailbox/i1` was refused with the fence text, and the rows
were unchanged afterwards. That the hook returned no old-address reference
follows from the owner-only read by construction.

H2 for the crash, gate red. Every gate held except one: the old identity
was not ended at the first check after the kill. It was live, held by its
still-running MCP process, and was ended with no holder 8 s later. The
holding gates: resume returned T1's ID with a new address (i6 to i8); the
hook returned ok; the two old rows were present, unconsumed and unclaimed;
the hook returned neither; the never-shown one appeared in no model
request; the claim by i8 on `mailbox/i6` was refused with the fence text,
and the row was unchanged afterwards.

H3, confirmed. Gates: the hook returned ok; the fork had its own mailbox
(i3); its hook returned only the fork's own reference; no parent reference
was returned; the four inherited references were all parent references; a
parent message seeded after the parent's last prompt never appeared in the
fork; the parent's hook returned it on the next prompt.

H4, confirmed. Gates for the first interrupt: the turn was interrupted;
Codex reported it complete while the engine query was paused; the only hook
event was `hook/started`; there was no model request; the MCP read finished
with the reference. Gates for the second: the turn was interrupted; there
was exactly one model request, carrying the reference with no body or
marker. Gates for both: the rows were present, unconsumed and unclaimed;
the retries returned ok and delivered the reference; the first hook's output
was absent from later history; the second hook's output was present in the
retry's history. The peek-only hook guarantees the unconsumed rows, so the
finding is the history behavior.

H5, confirmed. Gates: the hook returned ok on all three prompts; with nine
pending it returned exactly the first eight seeded; a claim on the oldest
succeeded; while the claim was held the hook returned the same eight,
claimed reference included, and not the ninth; the acknowledgment
succeeded; afterwards the hook returned references two through nine,
including the ninth.

H6, ended-address send and rebind, confirmed. Gates: i1 was ended when the
send was made; the send succeeded with a tuple ID, no notice field and
`address_kind: identity`; the new row was present and unconsumed with a
604,800 s lifetime; the sender's mailbox was unchanged 2 s after the send;
the sent reference appeared in no model request; each rebind returned 200
and moved its identity from ended at generation 1 to live at generation 2;
the peek with the new token returned exactly the old IDs; the claim took the
oldest and left it claimed.

Recorded without a gate: the hook durations; the MCP pids, commands and
liveness after the crash, and the pids signalled; the tenant-read results;
the attribution of the extra model request to compaction; the earlier
user prompts kept after compaction.

## Boundaries

This run does not show the desktop UI flow, compaction produced by a real
model, an unavailable or disconnected Nexus service, cold startup latency,
expiry of a pending message, dead-lettered rows, a rebind sent from an MCP
process's own credential, a send to an ended named seat, or resuming an
unloaded thread without a restart. The crash case is SIGKILL of the App
Server only. Its MCP children outlived it by at least 8 s, what ended the
identities was not traced, and a kill of the holding MCP process itself was
not tested. Thread history was observed at the model boundary of a
fixture. The project and board markers test for leakage only, since no
context handler was installed. One App Server hosted every thread between
restarts. The hook times are loopback times with warm MCP processes.

## Repeat the run

Use the [engine prerequisites](engine-mailbox-read.md#repeat-the-experiment)
and the three paths from the [combined experiment](combined-hook-engine.md#repeat-the-run).
The staged `run.sh` is unchanged, so this run has its own copy of the
build steps. From the checkout root run the following commands.

```bash
export RDR268_CODEX=/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex
export RDR268_INSTALLED_LAUNCHER="$HOME/.codex/plugins/cache/nexus-local/conexus/8.7.1/launch/codex_session.py"
export RDR268_MCP_PYTHON="$HOME/.local/share/nexus-codex/f72b493549/runtime/bin/python"
export RDR268_TEST_PYTHON=/path/to/repository/.venv/bin/python
bash docs/rdr/evidence/rdr-268/engine/run_continuity.sh
```

The runner prints its private directory and one verdict line per
hypothesis naming any failed gate. It exits 1 when any verdict is not
confirmed. The run recorded here exited 1 on the crash gate. In that
directory `continuity.jsonl` holds one record per prompt or interrupt.
`continuity-summary.json` holds the seeded IDs, row and identity states,
the crash, send and rebind results, the request scans, and each verdict
with its gate values. It is written even when a step fails. `events.jsonl`
holds one line per hook invocation, and `wire.jsonl` holds the hook, turn,
thread and MCP status notifications. Model inputs stay in memory. The
runner copies the helper into that directory under the name
`combined_mcp.py`, which `run.py` loads. It removes the temporary server
definitions and configuration and stops its engine and database on exit.

One earlier attempt, `/tmp/rdr268.7oBAOe`, stopped before the crash step
when the `ps` check refused the pid. The bundle's `bin/codex` is a script
that runs the binary inside `CodexCLI.app` under the same pid, and the check
now compares resolved paths. No signal was sent in that attempt.

## For the decision

These observations bear on whether continuity can be promised without
stable seats or an explicit rerouting policy. Within one App Server
process the mailbox, generation and MCP process held across resume and
compaction, and interrupted prompts lost nothing. After a clean exit the
old ephemeral identity ended. After an App Server crash it stayed live
under its orphaned MCP process for a variable time and then ended. In both
cases its pending mail stayed unconsumed with a seven-day lifetime, and no
current holder could claim it. New mail to the ended address was accepted
with no notice or bounce to the sender. The resumed thread showed old
references from history that it could no longer act on. The engine already
lets an ended identity be rebound at the next generation by a client that
holds the tenant credential and knows the old ID, after which its mail is
readable and claimable. Before continuity across restart can be promised,
a seat that survives restart, or a policy that moves or forwards pending
mail and tells senders, would be needed. The rebind shows one engine path
such a policy could use. The fixed window also means that any seen but
unacknowledged message holds one of the eight slots and can hide later
mail.
