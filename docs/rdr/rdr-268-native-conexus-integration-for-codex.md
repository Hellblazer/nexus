---
title: "Native Conexus Integration for Codex"
id: RDR-268
type: Architecture
status: closed
closed_date: 2026-12-19
accepted_date: 2026-12-14
priority: medium
author: colophon
reviewed-by: self
created: 2026-12-13
related_issues: ["nexus-hxa24", "nexus-didxm", "nexus-5movx"]
---

# RDR-268: Native Conexus Integration for Codex

## Problem Statement

The Nexus marketplace preview for Codex ships Conexus skills, an MCP server
that gives Codex access to Nexus, and a mailbox identity for each connected
thread. The preview proves that Codex and Claude Code can exchange messages.
A user still has to ask Codex to check its mail, restore project context, and
follow the review workflow. Ten specialist roles ship as skills that describe
their work. The Codex package provides no hooks (programs called by the host at
specific points in a session), and a Codex plugin cannot ship agent profiles;
`nx codex install-agents` copies them into the user's Codex configuration.

#### Gap 1: Session continuity depends on the conversation

A resumed, cleared, forked or compacted Codex thread needs its threads-board
entry, and every thread needs the current project instructions. The threads board
is the shared record of what each session is doing and waiting for. Today the
skills tell Codex how to find that context when invoked. The package had no event
handler to load the board entry or recover it after context compaction; Step 7
adds them. A new thread has no identity yet, so it gets the Codex guidance only.
Project instructions are Codex's own `AGENTS.md` load, which no hook repeats.

#### Gap 2: Specialist procedures do not start independent reviews

Reading a specialist skill in the main thread cannot satisfy the project's
requirement for separate code and substantive reviews. Native Codex agents
need scoped briefs, a known Git revision and linked checkout, and a way for
the parent to collect and triage both verdicts. Repository safeguards must
still apply when work is delegated. In the tested build the hook-delivered
guards failed open, and under a full-access parent nothing else stopped the
writes (268-research-20). The safeguard this record delivers is the one Claude
subagents have: a delegated agent's destructive Git commands are denied, and its
plain commits and pushes are not (Sam, 2026-12-20, nexus-e7rm4).

#### Gap 3: An addressable mailbox still needs someone to check it

The installed client can send and receive. It takes an explicit read to make
the next incoming message visible in Codex. The integration needs a prompt-time
check that finds the owning mailbox, preserves sender checks, and leaves a
message available if delivery is interrupted. Waking an idle thread requires
a separate host capability.

## Relationship to Prior RDRs

| Record | Relationship | Boundary |
| --- | --- | --- |
| [RDR-253](rdr-253-session-identity.md) | Origin | Reuse the engine's identity bindings, generations and write attribution. A Codex thread identifier determines session scope. It does not grant mailbox authority. |
| [RDR-259](rdr-259-conexus-project-and-user-settings.md) | Precedent | Keep policy in the existing settings model. Nexus-specific worktree and review rules belong to the Nexus project configuration. |
| [RDR-260](rdr-260-subagent-guard-by-resolved-target.md) and [RDR-261](rdr-261-trimming-subagent-start-up-context.md) | Precedent | Preserve resolved worktree targets and role-specific startup context. Codex dispatch has its own events and permission model. |
| [RDR-264](rdr-264-board-write-notices-in-the-tuple-space.md) | Related | The engine's notices describe board changes. This RDR decides how Codex reads and presents Nexus context. |
| [RDR-267](rdr-267-wake-on-write-in-the-tuple-park-loop.md) | Adjacent work | That design limits which subspaces a waiting query checks after a signal. The prompt-time check reads immediately and has no dependency on idle wake. |

Nexus memory `nexus_rdr/266` records the abandoned proposal to serve MCP
from the engine. This proposal uses the existing local MCP server, started
through the `nx-mcp-codex` console script (`nexus.codex_mcp:main`,
`pyproject.toml:275`). That script is `nx-mcp` with the Codex host chosen, and
the plugin's `mcp.json` starts it directly: no uv launcher, no PyPI fetch and
no version floor. It starts from Codex's own PATH. Where the Desktop app's PATH
lacks `~/.local/bin` (a possibility, not measured), `nx codex install-servers`
writes absolute paths (nexus-hxa24; `docs/mcp-hosts.md`).

## Context

### Background

Current behavior: the Nexus marketplace preview for Codex lets Codex and
Claude Code exchange messages, but a user still has to ask Codex to check its
mail, restore project context, and follow the review workflow (Problem
Statement; Gap 3). Ten specialist roles ship as skills that describe their
work. The Codex package registers hooks (the programs the host calls at specific
points in a session) for session context, mail, compaction, review continuation
and session end (Steps 4 and 7). It ships no agent profiles, because a plugin
cannot; they are copied into the user's Codex configuration by
`nx codex install-agents`.

Impact: a resumed, cleared, forked or compacted thread needs its threads-board
entry, and the package had no event handler to load it (Gap 1; Step 7 adds it for
those sources). A new thread gets guidance only, and project instructions come
from Codex's own `AGENTS.md` load. A specialist skill read in the main thread cannot satisfy the
requirement for separate reviews (Gap 2).

Constraints: repository safeguards must still apply when work is delegated
(Gap 2). The engine fences mail claims by mailbox owner and generation, so a
generic read gives no owner-only guarantee (268-research-1).

### Technical Environment

- The tested build is Codex 0.177.4, reported by the binary bundled with
  ChatGPT Desktop 26.1209.41427 (268-research-2). The same desktop-bundled
  binary ran the compaction and timeout fixture (268-research-4).
- Local Codex requires trust for non-managed plugin hook definitions and skips an
  untrusted or changed hook without a message (by source: `hooks/src/engine/discovery.rs:955-975` registers a handler only when it is
  trusted, and pushes no warning when it drops one; the install gate lists a fresh
  home's hooks as untrusted, `scripts/codex/install_gate.py`; no live run of an
  untrusted hook was made). It loads custom agent profiles from the user
  configuration (`$CODEX_HOME/agents`) and, for a trusted project, from
  `.codex/agents` (Investigation). Both profile layers were shown by a run
  (`tests/test_codex_profiles.py` for the user layer; 268-research-11 for a
  project); Codex's loader source was not read for them.
- On the Nexus side, the existing local MCP server is reused through the
  `nx-mcp-codex` console script (Relationship to Prior RDRs). The owner-only read route, `POST /v1/tuples/mailbox_peek`,
  ships in engine-service v0.1.213, the floor for the prompt-time mail check, and
  `GET /version` advertises it as `mailbox_peek_supported`. An older engine has no
  flag, and the route answers 404 there (268-research-7, 268-research-9;
  nexus-c6t9v.1.8).
- In the read-timing test, PostgreSQL fetched a message before the test
  paused the read (268-research-8).
- The research fixture configured the prompt hook with a three-second timeout
  (`evidence/rdr-268/run.py:409`; `evidence/rdr-268/outage.md:32`). That is a
  fixture setting, not a Codex limit. The shipped hook timeout is 3 s and the engine read gets 1.5 s (Open Question 8).
- Related RDRs are listed under Relationship to Prior RDRs: RDR-253 supplies
  identity bindings, generations and write attribution; RDR-259 the settings
  model; RDR-260 and RDR-261 the subagent start-up context; RDR-264 the
  board notices.

Terms used below:

- MCP (Model Context Protocol): the protocol a host uses to call tools served
  by a separate process (inferred, not read).
- App Server: the Codex process that serves threads to clients (inferred,
  not read).
- Identity: the mailbox identity a connection holds for its thread. RDR-253
  defines three kinds: `seat`, `ephemeral` and `delegated`
  (rdr-253-session-identity.md, the identity_records table).
- Binding: a row the engine appends each time a session takes, keeps or loses
  an identity (start, resume, clear, fork, end, lapse and others). It carries
  a generation, which rises only when a different process takes the identity
  (rdr-253-session-identity.md, "A binding log").
- Lease: the renewal heartbeat of a binding. The MCP server renews it every 60
  seconds, and the engine marks a seat `lapsed` after 300 seconds without
  renewal (rdr-253-session-identity.md, "Renewal, refresh, lapse and sleep").
  Separately, the identity token expires. A lease whose own clock passed its
  token's expiry lapsed (268-research-22). A refresh the engine refuses with
  403 `identity_token_required` lapses the token (src/nexus/mcp/identity_lease.py,
  `_lapse`). What follows depends on who owns the lease. A Claude-owned lease
  stops refreshing and binds the identity again from the same Claude process in
  the same `tick()`, and on each later one until the engine answers
  (tests/identity/test_bind_refresh_token.py,
  tests/identity/test_lapse_recovery_engine.py). A Codex process-owned lease starts
  the same identity again in the same `tick()`
  (tests/identity/test_codex_lease_edges.py,
  `test_a_refresh_answered_identity_token_required_starts_a_codex_identity_again_in_the_same_tick`).
- Fork: a new thread that starts with an earlier thread's history. The fork
  observed in research had its own mailbox, could not read the parent's, and
  its model input kept a canary from the parent's prompt (268-research-3, -5).
- Owner-only read: a read that returns only the messages owned by the
  authenticated identity (268-research-7).

## Research Findings

### Investigation

- **Verified in the local preview.** The installed Codex skills matched the
  generated files at `f72b493549`. A freshly launched Codex MCP process and a
  fresh process launched through the Claude plugin exchanged mail with
  warning-free channel frames. Colophon's Claude prompt hook, a receiver that
  carried the sender-label fix (nexus-didxm), rendered the Codex sender without
  a warning. Its already-running channel still held the
  old sender code. These checks established the transport and the importance
  of testing after reconnect. They did not exercise a Codex prompt hook.
  [Packaging test](../../tests/test_codex_distribution.py) · the Codex
  launcher, since removed (find the deleting commit with
  `git log --diff-filter=D -- scripts/codex/codex_session.py`, then
  `git show <that commit>^:scripts/codex/codex_session.py`)
- **Documented.** Local Codex discovers plugin hooks and requires trust for
  non-managed definitions. Its hook payloads provide session and event fields.
  Custom agent profiles are loaded from user configuration and from a trusted
  project's `.codex/agents`.
  Subagents inherit the caller's sandbox. Supported `PreToolUse` calls can be denied, but
  hook coverage varies by tool. [Plugin packaging](https://developers.openai.com/plugins/build/plugins) ·
  [Hooks](https://learn.chatgpt.com/docs/hooks) ·
  [Subagents](https://learn.chatgpt.com/docs/agent-configuration/subagents)

The permanent research entries are in Nexus memory project `nexus_rdr`.
Their titles below use the sequence assigned to record `268`. The catalog
note `research-rdr-268-codex-integration` maps those entries to the test
files. Run `nx catalog links research-rdr-268-codex-integration --resolve`
to follow its links to the identity, worktree and role-context decisions.

### Key Discoveries

These entries record what each run found, on the launcher that shipped when it
ran (since removed under nexus-hxa24; `nx-mcp-codex` replaced it). Where the Proposed
Solution differs from an entry, the Proposed Solution is current.

- **Documented by source search (268-research-1).** General tuple reads use
  the tenant's scope, including identity mailboxes. The engine intentionally
  fences claims by mailbox owner and generation. A generic read therefore
  provides no owner-only guarantee. An owner-only read needs its own entry
  point. [Research evidence](evidence/rdr-268/prompt-hook-research.md)
- **Verified in a disposable profile (268-research-2).** The binary bundled
  with ChatGPT Desktop 26.1209.41427 reports Codex 0.177.4. It discovered a
  marketplace-installed `UserPromptSubmit` MCP hook when the portable manifest
  explicitly named the hook file. Default discovery yielded no hook in that
  fixture. Trusting the exact definition enabled it. Editing the definition
  required new trust. [Research evidence](evidence/rdr-268/prompt-hook-research.md)
- **Verified against an isolated Nexus engine (268-research-3).** Two Codex
  threads on one App Server used separate Nexus MCP processes and mailboxes.
  Each read and repeated the read of its own test message. Both cross-thread
  probes were rejected before any tuple read. A fork got its own mailbox.
  A resumed thread kept its Codex thread ID after the App Server restarted
  and acquired a different Nexus address. A connection without an identity
  returned no mail. `CODEX_THREAD_ID` was absent in this launcher setup.
  [Research evidence](evidence/rdr-268/prompt-hook-research.md)
- **Verified on the desktop-bundled binary (268-research-4).** After manual
  compaction the prompt hook still used the same Nexus process and mailbox.
  A five-second synthetic tool call hit the three-second hook timeout and
  the prompt continued without its output. The fixture ran against a
  loopback model stub. [Research evidence](evidence/rdr-268/prompt-hook-research.md)
- **Verified on a fork (268-research-5).** The fork was refused fresh access
  to the parent's mailbox. Its model input retained a canary that a previous
  parent prompt had already seen. Hook output can travel with inherited
  history. [Research evidence](evidence/rdr-268/prompt-hook-research.md)
- **Verified through the marketplace (268-research-6).** An isolated portable
  plugin bundled both the explicitly declared prompt hook and the real Nexus
  MCP server. After trust, the bundle repeated the ownership and lifecycle
  checks. The portable stdio declaration needs supported fields and a bare
  executable name or plugin-relative command.
  [Research evidence](evidence/rdr-268/prompt-hook-research.md)
- **Verified in an experimental engine (268-research-7).** Direct HTTP
  reads returned only the authenticated owner's message IDs. Both directions
  of an owner mismatch failed. An ephemeral identity read eight of nine IDs.
  Even an unleased identity needed a token. The spike's route existed only in
  that disposable build; the shipped route is in engine-service v0.1.213. [Engine evidence](evidence/rdr-268/engine-mailbox-read.md)
- **Verified during a read (268-research-8).** After PostgreSQL fetched a
  message, the test paused the read and rebound the same identity. The new
  holder read the same ID before the paused request resumed. The old request
  and a retry both returned 409 without mail. Ending the binding without
  changing its generation also returned 409. Expiry returned 401. A pause
  without a state change returned 200.
  [Ordering and limits](evidence/rdr-268/engine-mailbox-read.md#why-the-ordering-matters)
- **Verified through the packaged hook (268-research-9).** On the stock
  engine the missing route returned 404. The prompt completed without a
  notice. After the experimental engine started on the same database, the
  same MCP process delivered the queued ID on two prompts. No generic read
  occurred. [Combined experiment](evidence/rdr-268/combined-hook-engine.md)
- **Verified at the model boundary (268-research-10).** A rebind after
  fetch yielded 409 on the paused prompt and the following one. Expiry
  yielded four 401 responses on each affected prompt. Every observed
  attempt carried an identity header. Neither denied ID nor any message
  body reached the loopback model. The successor read the pending ID by
  direct HTTP. [Turn results](evidence/rdr-268/combined-hook-engine.md#observed-results)
- **Verified with native subagents (268-research-11).** Codex 0.177.4
  loaded two abbreviated project profiles. Each child received its own
  brief and profile markers. Both verified the same linked checkout, HEAD
  and file digest. The scripted parent received both verdicts by agent ID
  and held on a blocker. [Dispatch evidence](evidence/rdr-268/native-reviewers.md)
- **Verified with a writable control (268-research-12).** Both reviewers
  could write disposable markers with a writable parent. Neither could
  write with a read-only parent. Both profiles requested read-only access
  in both runs. [Permission results](evidence/rdr-268/native-reviewers.md)
- **Verified by a separate live pair (268-research-13).** Two reviewers
  checked the same fixture revision. One showed how a sibling path passed
  the first comparison. The other requested the observed run record and
  received unrelated context despite a fresh brief. The corrected test
  rejects a sibling path and a different filename. Scope isolation claims
  to the markers actually checked.
  [Independent review](evidence/rdr-268/native-reviewers.md#independent-review)
- **Verified within one App Server (268-research-14).** Manual compaction
  and resume of a still-loaded thread kept the MCP process, mailbox and
  binding generation. A fork was surfaced only its own mail. Parent
  references reached it only through inherited history. The hook only
  peeks, so an interrupted prompt leaves mail in place by design, and the
  retry surfaced it again. An interrupt during the read left no hook output
  in history. An interrupt after the hook kept it.
  [Continuity evidence](evidence/rdr-268/continuity.md)
- **Verified across an App Server clean exit (268-research-15).** The
  resumed thread kept its ID and its client bound a new address. The hook
  returned none of the seven messages pending at the old address. Five had
  been surfaced before the restart and stayed in history as references the
  new identity cannot claim. Two had never been shown. A reply to the new
  address was surfaced. Immediately after the restart the old rows were
  unconsumed, with a seven-day lifetime, and a tenant-bearer generic read
  returned them. Expiry was not observed.
  [Old address](evidence/rdr-268/continuity.md#what-happened-to-the-old-address)
- **Verified at the read window (268-research-16).** The spike's owner-only
  read returned the oldest eight references with no cursor. A claimed but
  unacknowledged message held its place, so a ninth stayed hidden until the
  acknowledgment. [Read window](evidence/rdr-268/continuity.md#read-window)
- **Verified after a kill, a send and a rebind (268-research-17).** After
  SIGKILL of the App Server its MCP children kept running. In the final run
  their identities stayed live, held by those processes, then ended within
  eight seconds. In the run before, they were already ended at the first
  check. What ends them was not traced, and a kill of the MCP process
  itself was not tested. A send to an ended ephemeral identity returned
  success with no notice, and no bounce reached the sender. A resume
  on the engine's bind route, with the tenant credential and synthetic
  process evidence, made each ended identity live again. Its owner-only
  read and claim then reached the old mail. The stranding comes from the
  client binding a new ephemeral identity. A rebind from the MCP process's
  own credential was not tested.
  [Old address](evidence/rdr-268/continuity.md#what-happened-to-the-old-address)
- **Verified with full generated profiles (268-research-18).** Codex
  0.177.4 loaded complete code-review and critic profiles rendered from the
  shared role sources and translated for Codex. Each child received its
  whole profile and only its own brief. One Claude-only frontmatter key made
  Codex drop the whole role, recorded only on App Server stderr. The model
  was scripted, so no live reviewer judgment was tested.
  [Profile evidence](evidence/rdr-268/reviewer-profiles.md)
- **Verified for MCP authority (268-research-19).** A reviewer under a
  read-only parent reached its own Nexus identity. The approval policy, not
  the sandbox, decided whether its MCP writes landed. `disabled_tools` in
  the role file was ignored. In the profile or thread configuration it
  removed the tools from both the child and the parent. Codex 0.177.4 offers no
  per-role Nexus write restriction.
  [Profile evidence](evidence/rdr-268/reviewer-profiles.md)
- **Verified for repository guards (268-research-20).** The shared routing
  guards failed open under Codex because their deny carried a key Codex
  rejects. Under full access a child's edit, commit and plain push to a
  primary-like checkout landed. Removing that key made Codex honour the
  deny. Under read-only and workspace-write only the sandbox stopped the
  writes, and it also refused a commit in the child's own linked worktree.
  The guards ran as user-level hooks, and the edit was a shell append;
  `apply_patch` and a packaged plugin hook were not tested.
  [Profile evidence](evidence/rdr-268/reviewer-profiles.md)
- **Verified under cold start and engine faults (268-research-21).** Cold
  starts delivered within the three-second hook budget. The launcher
  that shipped then (since removed under nexus-hxa24) refused this branch's own
  runtime at its version floor. A copy
  with only that comparison changed, and with the research helper standing
  in for `nx-mcp`, left about one second to spare; the real server's
  startup was not measured. A refused, hung or failing engine left the
  prompt usable and the mail pending. A hang cost the whole budget. A 502
  injected at the HTTP transport outlived the hook by 14 seconds because
  the spike set no deadline. [Outage evidence](evidence/rdr-268/outage.md)
- **Verified for token expiry (268-research-22).** A lease whose own clock
  passed its token's expiry, simulated by stepping that clock as a sleep
  would, lapsed under both credential scopes without trying a refresh. An
  expiry seen only by the engine recovered at the next scheduled refresh
  under the tenant credential, a local install's default, and lapsed under
  a data credential. A lapsed lease made every later prompt silent, with
  its notice only in a log. A reload with an unchanged configuration did
  not restart the MCP process or recover delivery. An App Server restart
  did, with a new address, and left the old mail at the old address.
  [Outage evidence](evidence/rdr-268/outage.md)

## Proposed Solution

### Approach

Keep the existing portable package and add a local Codex integration that can
be activated through the Nexus marketplace. Share Nexus logic for identity,
mail and policy across hosts. Translate each host's event payload and response
format in its own adapter.

### Technical Design

#### Session context and mail

Register trusted `SessionStart` and compaction handlers to load or restore
small amounts of project and threads-board context. Treat cleanup hooks as
best effort and retain the engine's expiry and recovery paths. Scope work
and cached state to the current thread and binding generation. SessionStart
loads the thread's threads-board entry on every source but `startup`: two engine
requests (the identity index under the thread's session id, then the board search)
under one 1.5 s deadline, failing open to a line that says it could not be loaded.
A new thread gets guidance only. Project instructions are Codex's own `AGENTS.md` load, which a
hook does not repeat. The compaction checkpoint is keyed by thread and generation
and written under one 6 s deadline. A fork must
resolve independently. `CODEX_THREAD_ID` is a shell-tool variable and is not in
an MCP child's environment (the tested launcher saw it absent, 268-research-3).
What Codex does send on every MCP `tools/call` is `_meta.threadId` (the calling
thread) and `_meta.sessionId` (the root thread's id, shared by every
`spawn_agent` descendant and equal to `threadId` for a root thread). A call a
hook starts sends `threadId` only (`mcp_tool_call.rs:1544-1546,1725-1740`;
`core/src/session/session.rs:729,1027,1107`; `hook_mcp_executor.rs:41-44`). `nx-mcp-codex`
derives a session id from each id with `uuid5` (a UUID computed from a fixed
namespace and a name, here `'codex:' + id`) and scopes identity, mailbox and
subscription set by `threadId`, and T1 scratch by `sessionId`, else `threadId`
(`thread_identity.py`, `thread_session_id` and `tree_of`). This is verified on
0.177.4 by source and by the live Codex run of round 5 (2026-12-15) for `tools/call`, and by source for
hook-initiated calls. No desktop-thread run is recorded here; Sam recorded the
source as live in his Codex app on 2026-12-15 (Open Question 2, closed).

Bundle a native `UserPromptSubmit` MCP hook and declare its path in the
portable manifest's OpenAI extension. Call an argument-free `mailbox_peek`
tool through the already-connected Nexus MCP server. No command hook or
exported credential is needed for this path. The MCP process derives the
recipient from its held binding. Codex thread identifiers and call metadata
may help correlate an event, but carry no mailbox authority: `threadId` selects
the lease, `sessionId` selects T1, and authority is still the lease's token. The
T1 session mint is authority-free (any holder of a data token can mint any
session id), so isolation between trees is by convention, as it is between
Claude sessions (JDR-001, amendment 2026-12-15, Authority bullet).

The prompt's mail check never creates an identity (amended 2026-12-24,
nexus-fban1). A thread gets its identity on its first nexus tool call. The hook
calls `mailbox_peek` before every prompt, so binding on that call gave each
one-shot `codex exec` run an identity that nothing used and nothing ended. A peek
takes up the identity the engine already indexes for the thread's session, when
it can be resumed, and reads its mail. It creates none, and that includes the
replacement for an identity that ended or whose seat was released; the thread
gets the replacement on its next other tool call, and the background heartbeat
creates nothing in between. A thread that holds no identity takes none of the
16 slots that identities are cached in. A thread that has only taken
prompts therefore has no identity and cannot be mailed until its first nexus
tool call: it has no mailbox address, and the peek adds nothing to its prompts.
An engine that cannot be asked whether the thread has one gets the fixed
could-not-check notice (`identity_lease.resume_only`;
`tests/identity/test_codex_peek_no_mint.py`).

Use a dedicated engine read for the prompt hook. Derive the mailbox and
recipient from the authenticated identity. Check the token, live state
and current binding generation before reading, including for identities
without a renewable lease. Buffer the message references, then check again
in a fresh database snapshot immediately before sending the response.
Discard the result if the second check fails. A rebind after that snapshot
can overlap the HTTP send. How the read moves past references already seen
is decided (Open Question 4, closed: Sam 2026-12-14, nexus-c6t9v.1.1). Each
thread has a cursor in the server's memory, the route takes it as `since`, and a
reference is shown once per thread. There is no age-out: a message stays pending
until the model reads it with `tuple_in` and acknowledges it with `tuple_ack`, and a
restart resets the cursor, so pending mail is shown again once.

Keep generic tuple reads tenant-scoped. The combined experiment registered
the dedicated operation with the preview client's identity checks inside
the disposable MCP process. The shipped route, `POST /v1/tuples/mailbox_peek` in
engine-service v0.1.213, is registered with the production client's identity checks
the same way. The tool asks `GET /version` for `mailbox_peek_supported` on its
first call and never calls the route on an engine without it (a 404 is not read as
"too old"). On such an engine it says once that the engine cannot list mailbox
references, so mail could not be checked, then adds nothing, and it never falls
back to a generic read (Open Question 9, closed: Sam 2026-12-14, nexus-c6t9v.1.3).
The engine carrying the route ships before the client.

Return a bounded MCP text result containing the Codex hook response. Surface
fixed, clearly attributed notices with message references. Keep message
bodies out of automatic context because a fork can inherit previous hook
output. Read, claim, release and acknowledge through
the owning MCP server. An unavailable server, timed-out call or unbound
connection leaves the prompt usable and the message in place
(268-research-3, -4 and -21). The engine read runs under a 1.5 s deadline, the
`/version` capability probe included, so the gateway retry does not sleep past the
hook; sender lookups add at most 0.5 s (`mail_peek.READ_DEADLINE_S`, commit
dd31f48a18). A hung read and a hung probe are each shown to return the fixed notice
within the deadline (`tests/mcp/test_mailbox_peek.py`, run against a stalled
transport; under a live Codex the held read was run on nexus-c6t9v.1.18: the hook
completed inside 3 s with the fixed notice). After three
consecutive failures the tool does not ask the engine for 60 s, and one success
resets the count (`BREAKER_FAILURES`, `BREAKER_SKIP_S`; a call with no token makes
no request and does not count). A hung engine therefore costs a prompt about 2 s at most (the 1.5 s read
and 0.5 s of sender lookups), inside the 3 s hook timeout, and an engine that stays
down costs three such prompts and then none for 60 s.
The hook declares a 3 s timeout (Codex timeouts are whole seconds,
`timeout_sec: Option<u64>` at `protocol/src/hooks.rs:159`, so the 2.5 s design
budget of nexus-c6t9v.1.2 cannot be declared; Sam approved 3 s on 2026-12-15 on
nexus-c6t9v.1.2; commit 88524654ea declares it). Open Question 8 records the
decision. A lapsed identity delivered nothing and, in the preview, said
nothing (268-research-22). Whether the tool says anything for a lapsed identity is
inferred, not run, when this was written: the likely path is a 401 on the read, which
reaches the failed-read line below, and under `nx-mcp-codex` the next tool call recovers
the lease. The Step 17 lapsed-lease run is recorded on nexus-c6t9v.3.10 (closed
2026-12-18). When the tool finds no usable
token it returns a fixed notice that mail could not be checked, without reading
the mailbox. A thread with no identity is not that case: the tool adds nothing
(nexus-fban1, above). The same line covers a failed read, a read past the deadline and an open
breaker. A hook that is untrusted or edited, a server that never becomes ready and a
hook that times out fail before the tool runs, so the tool has nothing to say for
them; they are Codex-side and documented, with no tool notice (Open Question 9,
closed). Under `nx-mcp-codex`
the lease is resumable: a later process for the same thread takes the identity
up again with its mailbox. A process exit leaves the identity open. It reads
`lapsed` after 300 seconds and is never ended, mail sent to it queues for the
resume, and the sender gets no signal. The Claude SessionStart sweep records
the server's process gone for all its thread identities, and runs only when a
Claude session starts on that host. None of this is for good: retention removes
an identity that nothing has taken up, 30 days after its lapse (after the gone
verdict when that is recorded later) or 30 days after its release. Its queued
mail is deleted, a send to the old id is refused, and the thread gets a new
address at its next tool call (RDR-253, amended 2026-12-24 and 2026-12-25;
nexus-fban1). A closed thread inside a live server stays
live while it is among the 16 most recent or has a call in flight. One evicted and returning to the
same process takes its own identity up again; eviction releases the identity, so
another process takes it up at once; and a second live process for one thread
waits for a live holder instead of minting a second identity (Step 8, option C). (`thread_identity.py` `MAX_THREADS`; `identity_lease.py:707-745`;
IdentityRepository liveness; engine row `lease_wiring::`.) The new address and
stranded mail of 268-research-15, -17 and -22 were observed on the launcher
that preceded this server. Restart continuity narrows to Open Question 3.

Sender labels. A receiver shows who sent a message by checking the sender's
session with the engine. A receiver carrying nexus-didxm (`f72b493549`; on the
branch, not on origin/develop 04dbc324d8, on no tag) reads
`GET /v1/identity/sessions/<sid>` and accepts a live binding of the current
generation. A v8.8.0 receiver (the nexus CLI hook drain and channel push, and
the conexus plugin's identical hook copy) reads a Codex sender as
`[unverified]`, with the legend "the claimed name does not match the session
the engine recorded", which is false for that sender. The writer needs no
change: the engine stamps `uuid5('codex:' + threadId)`, the session the lease
bound. After the sender's lease lapses (300 seconds without renewal) the label
reads unresolved, as it does for an ended Claude sender (`tuple_sender.py`;
`IdentityFence.java:212`; `IdentityHandler.java:52`; live run 4, i564 to i7;
changelog `nexus-hxa24-changed.md`).

#### Amendment, 2026-12-15 (nexus-5movx) — named thread seats

On the user's explicit request, `identity_promote(name)` promotes the calling
thread's ephemeral identity in place. The name is unique and permanent.
The tool has no undo operation. The approval hints describe a consequential
write. Whether a prompt appears depends on the host policy. The engine
authenticates the thread's binding and cannot establish human consent.

The `promote-thread` route requires the identity token even with a tenant
credential. Both promotion and `resume-thread` compare the expected holder,
session, generation and locked session index inside the write transaction.
A release or session move can leave the generation unchanged. Replacement
of an obsolete seat mapping also compares the previous index entry under lock.
The first thread bind uses an insert that must win the unique session key.
Ephemeral restart and token recovery use `bind-ephemeral-thread` to lock
and check the current index before writing. Deploy the engine first.
An older engine leaves Codex thread binding pending. The client never
retries these operations through an unconditional route.

Restart and eviction preserve a named thread's mailbox. A competing
holder leaves it pending. The engine decides when a remote holder's
reservation has expired. An explicitly released seat or a seat now held
by another session leaves the old thread eligible for a fresh address.
The host supplies the thread metadata. The derived session ID is public,
and the process evidence is readable. Resume relies on a trusted local
client to report process death and supply its own process details, as
in RDR-253. The engine verifies consistency and issues a fresh token.

#### Scratch (T1) under Codex

T1 is the session scratch store that Nexus keeps for a conversation. Codex
starts the server with no `NX_SESSION_ID`, so T1 is scoped per thread tree. On a
tree's first scratch call the server mints a T1 session from
`uuid5('codex:' + sessionId)` (else `threadId`), never writes `NX_T1_SESSION`,
re-mints when the engine refuses the token, and makes one mint per tree however
many calls arrive together. A `spawn_agent` child shares its parent's scratch,
and two unrelated conversations never do. Up to 16 trees are held; the least
recently used store with no call in flight is drained and closed. Entries
flagged with `scratch_manage` are written to T2 (op `t1_thread_flush`) when a
store is let go and when the server shuts down. At shutdown the drains start
first and the exit waits for them at most 4 seconds, inside the identity
shutdown's 5 second budget. A server that is killed, or slow past that bound,
loses the flag to the engine's 24-hour idle sweep, so `promote` is the way to
keep a note. With identity binding off (`NX_IDENTITY_LEASE=0`,
`NX_IDENTITY_BIND=0`) T1 is still scoped. A call with no `threadId` uses the
process's own (none). A hook-initiated call carries `threadId` only, so inside
a child it is scoped to the child's own tree, not its parent's. This replaces
the contract-doc claim "no session id, T1 unavailable" for Codex
(JDR-001, amendment 2026-12-15; `docs/agents/t1-sub-agent-contract.md`;
`docs/mcp-hosts.md`; `thread_identity.py`; `core._flush_flagged_t1_entries`).

#### Agents and enforcement

The build renders one Codex agent profile per shared role
(`scripts/build_codex_plugins.py`, into `codex/<plugin>/agents/nexus-<role>.toml`),
and the dispatch skills pass `agent_type` when the host lists the profile
(`multi_agents_v2/spawn.rs`, `wait.rs`; `protocol/src/agent_path.rs:125-145`;
nexus-c6t9v.2.6).

Dispatch: the parent calls `spawn_agent` with `fork_turns` set to `none`
(the default is `all`), a unique `task_name` of lowercase letters, digits and
underscores (a finished child keeps its path), and the role's `reasoning_effort`
where the source role sets one. When `spawn_agent` lists the `nexus-<role>`
agent type, the call passes `agent_type` and the message carries the brief
alone. When it does not (the profiles are not installed), the call omits
`agent_type` and the message tells the child to open the role skill, because
spawn messages are not scanned for `$skill`. Results come back as messages
addressed by task path. `wait_agent` returns "Wait completed." with no content. A child has its own identity and
mailbox and the same T1 scratch as its parent (`thread_identity.tree_of`). The
brief still rides in the spawn message or in T2; T1 is a convenience for seeds,
not the brief.

The profiles are generated from the shared role sources and installed in the
user layer, `$CODEX_HOME/agents`, by `nx codex install-agents` (and
`install-servers`, unless `--no-agents`). The user layer is the default because
one install then serves every project the user opens, and Codex reads a
project's `.codex/agents` only for a trusted project; `--project DIR` writes
that project's copy for a user who wants the profiles in one project only.
Each file starts with a marker line; a marked file is refreshed, pruned when a
release drops its role and removed by `--remove`, and a file without the marker
is never touched. `nx upgrade` refreshes the user copies and every `--project`
copy that `install-agents` recorded in `codex-agent-projects.json` under the
Nexus config directory; a recorded project that no longer exists is skipped and
dropped from the record (`src/nexus/codex_agents.py`; nexus-c6t9v.2.6).

A profile carries `name`, `description` and `developer_instructions` and no
model or effort. A role file's own `model_reasoning_effort` wins over the
`reasoning_effort` that `spawn_agent` passes, so a profile with one would lock
the child's effort; a loopback run against the bundled binary showed a locked
role at its own `low` and an unlocked role at the `high` the parent passed
(`tests/test_codex_reviewers_loopback.py`). The dispatch text therefore passes
the effort.

Give the code review expert and substantive critic separate briefs without
forking conversation history. Each brief names the active task, exact
worktree, revision, acceptance condition and expected verdict. Pin the file
digest for any uncommitted inputs. Have each child check the target before
review. Collect both verdicts and wait for any missing handback.
The parent triages findings using the project's existing rules.

Emit only the role-file keys Codex accepts. In the tested build one
Claude-only key (`color`, `effort`, `version`, `memory`, `disallowedTools`
or `omitClaudeMd`) made Codex drop the whole role, recorded only on App
Server stderr (268-research-18). A test starts the bundled
binary's App Server on a home that holds every generated role, takes one turn
against a scripted model, and checks that `spawn_agent` offers all eleven
`nexus-*` agent types and that stderr has no "Ignoring malformed agent role
definition"; a control role with a `color` key shows the stderr line and is
absent from the list (`tests/test_codex_profiles.py`). The generator rewrites
Claude-form tool names and trims the protocol steps that a restricted reviewer
cannot run, in the two reviewer profiles and in the two reviewer role skills
(the fallback branch opens them).

When filesystem writes must be prohibited, start the review pair from a
read-only parent. A writable implementation session needs a separate
read-only review session or an equivalent enforced policy. Treat the role
definition as instructions only, since Codex ignores a role file's
`mcp_servers` and `disabled_tools`. A partial `mcp_servers` table there was
rejected and dropped the whole role. The sandbox does not govern MCP writes.
Codex 0.177.4 offers no per-role Nexus write restriction. A profile or
thread configuration that removes a tool removes it from both the child and
the parent (268-research-19). Open Question 6 chose the advisory rule: the two
reviewer profiles and their role skills open with a read-only rule that names
every tool of the `nexus` and `nexus-catalog` servers whose annotations lack
`readOnlyHint` (read from the servers at build time, with a test against the live
tool lists; `scratch` is allowed for its read actions), and drop the protocol's
store, bead and scratch-write steps. The parent stores every gate record: the
dispatch text and the parent-facing skills tell it to build each reviewer's record
from the `## Gate record` section of the child's final message with
`gate_record`, passing `role`, and to write it as itself. A write that breaks the
rule is attributable on some routes only. The engine stamps the calling thread's
identity on a `memory_put` row and on the sender of a `mailbox_send` or
`tuple_out` message. A `store_put` row carries only the `agent` it is given,
`NX_AGENT` or `mcp`, a `scratch` write in the default session scope lands in the parent's
scratch (`scope="identity"` is the child's own), and an `nx`
command from the child's shell carries no thread identity, so apart from that
scope none of those can be told from the parent's (nexus-c6t9v.2.18). A reviewer
that returns no `## Gate record` section gets one built by the parent from its
Verdict and findings. The names the rule gives the
catalog server's tools (`mcp__nexus_catalog__<tool>`) follow the build's rule
that a hyphen in a server name becomes an underscore; no live Codex tool list was
read for that form (inferred).

The parent builds each reviewer's brief with `nx codex review-brief` (the task,
the physical worktree, the full revision, the SHA-256 of every pinned
uncommitted file, the acceptance condition, the handback shape: the check line
first, then the verdict and gate-record blocks). The child runs
`nx codex review-check` before it reads code; it prints the line
`TARGET_OK worktree=<path> head=<revision> pins=<n>` only when
the worktree, the HEAD, each pinned digest and `git status --porcelain` agree
with the brief, so an unpinned change gives `TARGET_MISMATCH` unless the brief
was built with `--committed-only`. A tracked file deleted in the work tree is
pinned as `DELETED`. The reviewers write nothing into a worktree they may share,
because a new file would show to the other's check as an uncommitted change. The
parent passes every message it holds, in one call on standard input, to
`nx codex review-collect --revision <the brief's revision>` (it writes no file, so
a read-only parent can run it; `--state FILE` keeps a collector between calls
instead). The parent names each
child whose message it pipes in with `--sent`, and the headers in the input must
be exactly those children, since a reviewer's own text may imitate a sibling's
header line. It fails closed (nexus-c6t9v.2.10; the exact-line requirement is the
review round after it): a verdict counts as checked only when its
final message holds the exact line `review-check` prints for that revision, at
the start of a line with no markdown prefix. It prints `HOLD` for a verdict that
contains a `TARGET_MISMATCH` line, or that lacks that line (a bare `TARGET_OK`, one
in a sentence, quote or code span, a truncated one, one for another revision), and
it names the unchecked children apart from the mismatched ones. The remedy for an
unchecked child is a new reviewer, with a new task name, for that child only, and
the sibling's verdict resent, because the ended child's second verdict is refused. The
next call names the new reviewer in `--child` (and `--sent`) in place of the ended one,
since an ended child left in the roster holds the collector for good; with `--state` the
parent starts a new state file, because the old one tracks the old roster and refuses
another.
`FAILED` is a child that ended with no verdict or whose final message has no
`## Verdict` block, `WAIT` while one is missing and `DONE` when both are in
(nexus-c6t9v.2.7). The dispatch text
passes `reasoning_effort` when `spawn_agent` lists that property, and omits it
where it does not. The reviewer rule names `nx_answer` and `nx_answer_report`
as writes (they save a grown plan and a telemetry row), so a reviewer retrieves
with `search` and `query`; `scratch` is its own for `search`, `list` and `get`.

Use Codex hooks for checks on supported operations and bounded continuation
when a required review or validation is missing. Each hook response must
pass through a Codex adapter that emits only fields in Codex's schema, and
it must be tested against the real hook parser. Under Codex 0.177.4 the
shared routing guards failed open: their deny carried a `reason` key Codex
rejects, and the command ran (268-research-20). The Step 11 adapter passes that
test against the real parser (a policy deny stops the command; a policy `ask`
becomes a deny that says confirmation is needed, because Codex refuses `ask`: `output_parser.rs:461-462` reports "unsupported
permissionDecision:ask", and a failed hook lets the call run), but
the Codex package first shipped without a Git guard. It now registers one
(`nx-hook codex-git-guard`, nexus-e7rm4): it denies a delegated agent's
destructive Git commands in every parent mode and lets a plain commit and a plain
push through. For those and for file edits the sandbox is the only
enforcement of repository writes in read-only and workspace-write parents. A full-access parent has only the repository commands that a
command actually invokes, and a plain `git push` bypasses
`git-push-develop.sh`. No guard covers a plain file edit in the primary
checkout. Server-side enforcement was not tested.

#### Tool budget

Codex counts the tools of a plugin's MCP servers against an agent-plugin budget
of 64,000 bytes in all and 8,000 bytes for one tool, and hides what is over it
(`mcp_tool_exposure.rs:21-22,215-235`). The skills and MCP package stays inside
the budget only under these conditions, which the install gate checks
(`scripts/codex/install_gate.py`):

- the Codex profile of `nx-mcp`, which has no hook tools and short descriptions;
- servers with no `instructions`, because Codex copies a server's instructions
  into each tool's namespace description, capped at 1,000 bytes, and counts the
  copy (`core/src/tools/handlers/mcp.rs:58,154,724-752`);
- the conexus plugin at 55,546 of the 64,000 bytes shared by the plugin's tools;
- the user-level block that `nx codex install-servers` writes for serena and
  for the 600 second `nx_answer` timeout (a user-level entry of the same name
  replaces the plugin's and is outside the budget);
- questions asked through `request_user_input_async`, which returns at once, so
  the turn ends after it.

#### Idle delivery

The first release presents mail at the next user prompt while the identity
is live. After a lapse, such as one whose lease clock passes the token's
expiry as a sleep would, it presents no mail until the lapse is recovered
(268-research-22). Under `nx-mcp-codex` the lease recovers at the next tool
call (`IdentityLease.ensure_live`), one attempt per 5 seconds while the engine
is down (`ENSURE_RETRY_S`). `mailbox_peek` is a tool call, so it recovers the
lease of an identity that can be taken up again; it never replaces one that
cannot (nexus-fban1; `identity_lease.py`). Investigate a
documented host notification or a separate Nexus-owned Codex App Server client
if idle delivery is needed. A client must prove it can target the intended
thread and distinguish a notification from user input before it starts any
turn. Automatic turn starts require an explicit opt-in.
[Codex App Server](https://learn.chatgpt.com/docs/app-server)

## Alternatives Considered

### Alternative 1: Keep the skills and MCP package

**Description**: Keep the marketplace package as the preview ships it: skills
and the MCP server, without hooks or native agent profiles.

**Pros**:

- Easy to distribute and useful where hooks are unavailable.

**Cons**:

- Context, mail and review still depend on explicit actions by the model or
  user.

**Reason for rejection**: The Problem Statement says that without hooks a user
still has to ask Codex to check mail, restore project context and follow the
review workflow. The design adds hooks for those tasks. The skills and MCP
package stays a supported mode where hooks are unavailable, under the
conditions in Tool budget (Trade-offs).

### Alternative 2: Copy the Claude hook manifest and agent definitions

**Description**: Copy the Claude hook manifest and agent definitions into the
Codex package.

**Pros**:

- Shares files.

**Cons**:

- Confusing event contracts, dispatch semantics and trust.

**Reason for rejection**: Share the underlying operations and keep adapters for
the two hosts.

### Alternative 3: Start with a separate App Server client

**Description**: Build a Nexus-owned client for the Codex App Server that
manages its own threads.

**Pros**:

- Provides control over threads managed by that client.

**Cons**:

- Adds a process and lifecycle to operate.

**Reason for rejection**: Idle delivery is outside the first release, which
presents mail only at the next user prompt. The draft names two routes to
investigate if idle delivery is needed: a documented host notification, or a
separate Nexus-owned App Server client (Idle delivery). Revisit then.

### Alternative 4: Command hook instead of a native MCP hook

**Description**: A command hook reads the identity and calls Nexus itself,
in place of a native `UserPromptSubmit` MCP hook that calls the owning Nexus
MCP server.

**Pros**:

- The Claude distribution already runs its drain as a script hook
  (rdr-245-structured-asks-on-the-threads-board.md, its glossary entry for the
  drain hook).

**Cons**:

- The command hook would need a credential or the identity passed to it. The
  design needs neither: "No command hook or exported credential is needed for
  this path" (Technical Design, Session context and mail).

**Reason for rejection**: The MCP process derives the recipient from its held
binding, so the native route needs no command hook and no exported credential
(Technical Design, Session context and mail).

### Alternative 5: Claim and acknowledge at the hook instead of a cursor read

**Description**: The prompt hook claims each pending message, acknowledges it and
renders it, the way the Claude drain does, in place of an owner-only read that
only lists references and moves a per-thread cursor past the ones already shown
(Open Question 4).

**Pros**:

- The Claude distribution already works this way: its drain hook "claims, acks and
  renders at each prompt" (rdr-208-session-id-mail-addressing.md, line 96, quoted
  in 268-research-23), and a claim reaches exactly one of two live processes that
  drain the same mailbox (same file, lines 166-167).
- An acknowledged message leaves the read window, because the read skips consumed
  rows (RDR-208, line 108), so a ninth message
  does not wait behind eight others as it did in the spike (268-research-16).

**Cons**:

- A message acknowledged at the hook is gone even if the model ignores the hook
  output. Sam's reason, recorded on the closed decision: it "loses ignored
  references" (nexus-c6t9v.1.1).
- The research hook only peeks, so an interrupted prompt leaves its mail in place
  and the retry shows it again (268-research-14). A claim at the hook would give
  that up (inferred).

**Reason for rejection**: Sam decided on 2026-12-14 (nexus-c6t9v.1.1) for a
per-thread cursor with acknowledgment on read, as the Technical Design now says.
The same bead also rejects an age-out after N prompts, which "still blocks" for N
prompts. A peek with no cursor, which the spike did, returns the oldest eight
references every time (268-research-16); the cursor answers that.

### Alternative 6: A named seat per thread instead of resuming an ephemeral identity

**Description**: Bind or promote a named RDR-253 seat for each Codex thread, so the
thread's mailbox belongs to the seat, in place of resuming the thread's ephemeral
identity through the engine's bind route (Open Question 3).

**Pros**:

- RDR-253 already defines named seats, long-lived identities that many sessions
  occupy in turn, and a seat's mailbox holds mail until the seat binds
  (rdr-253-session-identity.md, the glossary; this draft cited it that way
  before, and the gate flagged the citation, which was not re-checked here).

**Cons**:

- The closed decision (nexus-c6t9v.2.3) lists "named seat per thread" as rejected
  and gives no reason. Inferred, not recorded: a seat needs a name chosen and kept
  for each thread, where the resumed identity is found from a session id the
  server derives from the thread id with nothing to name (`thread_session_id` in
  `src/nexus/mcp/thread_identity.py`).

**Reason for rejection**: Sam decided on 2026-12-14 (nexus-c6t9v.2.3) to rebind the
thread's identity: the address stays, nothing is stranded and peers' replies keep
working. Forwarding pending mail to the successor remains the fallback if the
rebind fails under the managed data credential.

### Briefly Rejected

- No minor alternatives are recorded in the draft.

## Trade-offs

### Consequences

- Mail is presented at the next user prompt while the identity is live. The
  user does not have to ask Codex to check it (Gap 3; Idle delivery). A thread
  has no identity, and so no address, until its first nexus tool call
  (Session context and mail).
- A thread that gets no user prompt does not receive mail. Idle wake and
  broader role coverage are separate decisions (Idle delivery; Step 18).
- Nexus identity, mail and policy logic is shared across hosts, and each
  host's event payload and response format is translated in its own adapter
  (Approach).
- A hung engine costs a prompt at most its 1.5 s read plus 0.5 s of sender
  lookups, inside the hook's 3 s timeout, and three failures in a row stop the
  engine being asked for 60 s (Session context and mail; Open Question 8).
- The Codex package registers a guard for a delegated agent's destructive Git
  commands. For plain commits, plain pushes and file edits the sandbox is the only
  enforcement, in read-only and workspace-write parents (Agents and enforcement).
- The skills and MCP package stays a supported mode where hooks are
  unavailable, under the conditions in Tool budget (Alternative 1).

### Risks and Mitigations

- **Risk**: Repository guards fail open under Codex, so a child's edit, commit
  or plain push can land.
  **Mitigation**: Start the review pair from a read-only parent when writes
  must be prohibited. Test each hook response through the Codex adapter
  against the real hook parser (Agents and enforcement; 268-research-20).
- **Risk**: A lapsed lease delivers no mail, and its notice appears only in a
  log.
  **Mitigation**: When the tool finds no usable token, return a fixed notice
  that mail could not be checked, without a network call (Session context and
  mail). This is proposed and not tested. Under `nx-mcp-codex` the lease
  recovers at the next tool call (Idle delivery). Open Question 1 decided that
  recovery (Sam, 2026-12-14, nexus-c6t9v.3.1) and Open Question 9 the notice.
- **Risk**: A server process that exits leaves its identity open and its mail
  queued. A thread served by two live processes could bind a second identity.
  **Mitigation**: The resumable lease lets a later process take the identity up
  again within 30 days; after that retention has removed it and its mail
  (Session context and mail). A second live process for the thread waits
  for the holder instead of minting a second identity, and a thread let go for
  the cap is released, so another process takes it up at once (Step 8, option
  C, nexus-c6t9v.2.16; Sam, board ask `rdr268-held-thread`); a failed release
  is retried. A holder whose renewals stopped while its pid lives still keeps
  another process waiting until it ends: after a release the engine refuses for
  good (an older engine, a promoted seat) or in a stalled process. Sam accepted
  the bound as a recorded limit (2026-12-19, board ask `rdr268-live-holder-bound`).
- **Risk**: A Claude-only key in a generated role makes Codex drop the whole
  role.
  **Mitigation**: Emit only the role-file keys Codex accepts, and test that
  each generated role loads (Agents and enforcement; 268-research-18).
- **Risk**: The sandbox does not govern MCP writes, and Codex 0.177.4 has no
  per-role Nexus write restriction.
  **Mitigation**: An advisory rule in the reviewer profiles, role skills and
  briefs. A `memory_put` row or a mail the child sends anyway carries the child's
  thread identity; the other write routes are not attributable (Agents and
  enforcement). A profile
  or thread configuration removes a tool from the parent as well as the child
  (268-research-19), and the approval policy is read as thread-wide for the same
  reason (inferred, not read), so neither is adopted. Sam decided this on
  2026-12-14 (nexus-c6t9v.2.2); revisit if Codex adds a per-role MCP restriction
  (Open Question 6; Agents and enforcement).
- **Risk**: A fork inherits earlier hook output.
  **Mitigation**: Keep message bodies out of automatic context. A fork resolves
  its own identity (Session context and mail; 268-research-5). T1 is not mailbox
  authority: a `spawn_agent` child reads and writes its parent's scratch by
  design and keeps its own identity and mailbox (Scratch (T1) under Codex).
- **Risk**: The gateway retry could sleep past the hook timeout.
  **Mitigation**: Run the engine read under a 1.5 s deadline, probe included,
  below the 3 s hook timeout, with a breaker after three consecutive failures
  (Session context and mail; Open Question 8). Pinned by a stalled-transport test
  in `tests/mcp/test_mailbox_peek.py`; run under a live Codex with a held engine
  response on nexus-c6t9v.1.18 (closed).

### Failure Modes

- A lapsed lease makes every later prompt silent, and its notice goes only to
  a log. The only recovery observed on the earlier launcher was an App Server
  restart, which bound a new address and left the old mail at the old address
  (268-research-22). Under `nx-mcp-codex` the next tool call is expected to recover
  the lease (Idle delivery), and the likely result of a prompt on a lapsed identity is a
  401 on the read, which the tool reports as the failed-read line. Both were inferred,
  not run, until the Step 17 lapsed-lease run (nexus-c6t9v.3.10, closed 2026-12-18).
- A refused, hung or failing engine leaves the prompt usable and the mail
  pending. A hang costs the whole budget. A 502 injected at the HTTP transport
  outlived the hook by 14 seconds, because the spike set no deadline
  (268-research-21).
- A rebind after the fetch returns 409 with no mail, and expiry returns 401.
  Each affected prompt saw four 401 responses (268-research-8, 268-research-10).
  A resume on the engine's bind route, with the tenant credential and
  synthetic process evidence, made each ended identity live again. Its
  owner-only read and claim then reached the old mail (268-research-17).
- On an engine older than v0.1.213 `GET /version` has no `mailbox_peek_supported`
  flag and the route answers 404 (268-research-9). The tool reads the flag, not the
  404, says once that mail could not be checked, and the prompt completes
  (nexus-c6t9v.1.3; `tests/mcp/test_mailbox_peek.py` pins it with a stand-in
  engine). A live run against a real engine older than v0.1.213 is owed.
- A hook whose definition is edited needs new trust before it runs
  (268-research-2).
- A never-ready MCP server was seen once, on the earlier launcher: with that
  launcher unchanged, Codex reported the server as starting and never ready, the
  hook failed at once, and the prompt went out without mail
  (`evidence/rdr-268/outage.md:237-241`). That launcher is gone. A never-ready
  server was run on a real 0.1.213 engine on nexus-c6t9v.3.8 (closed): the hook
  ended at 3001 ms with a usable prompt and no reads. Cold starts were first measured
  with a stand-in for `nx-mcp` (268-research-21), then with the shipped command
  (nexus-c6t9v.1.6).
- A synthetic tool call that ran five seconds hit the three-second hook timeout,
  and the prompt continued without its output (268-research-4).
- A send to an ended ephemeral identity returns success with no notice, and no
  bounce reaches the sender (268-research-17).
- A deny that carries a key Codex rejects lets the command run
  (268-research-20).
- A generated role with a Claude-only key is dropped whole, and the reason is
  recorded only on App Server stderr (268-research-18).
- A running channel kept the old sender code after the change. The research
  calls for testing after reconnect (Investigation, Verified in the local
  preview).
- A flagged scratch entry is lost if the server is killed, or if the engine is
  slow past the drain bound; the engine's 24-hour idle sweep removes it (Scratch
  (T1) under Codex).
- Mail from a Codex thread reads `[unverified]` on a receiver without the
  sender-label fix, and unresolved after the sender's lease lapses (Sender
  labels).
- A hook-initiated call inside a child uses the child's own scratch, not its
  parent's (Scratch (T1) under Codex).

## Implementation Plan

### Minimum Viable Validation

Phase 1 is the Minimum Viable Validation (MVV). It is done when a fresh thread
that has made one nexus tool call (its identity and mailbox begin there,
amended 2026-12-24, nexus-fban1), in the normal Codex desktop entry point, with
the trusted native `UserPromptSubmit` hook and the production owner-only read,
shows a Claude peer's message on the next prompt with no manual inbox poll, and
the thread replies through its own mailbox. Reviewers (Step 13), guards (Steps 12 and 17)
and restart continuity (Steps 8 and 15) are outside it. Steps 3 and 5 depend
on Open Questions 4 and 8, both decided.

### Phase 1 (CLOSED, 2026-12-18): Prompt hook and owner-only mailbox read (MVV)

#### Step 1: Install and verify trust

In a clean Codex profile and linked test worktree, install through the local
marketplace, verify trust behavior, and record the desktop and CLI versions
tested. Repeat the research probe through the normal desktop install and trust
flow with the production owner-only read.

#### Step 2: Cold start of nx-mcp-codex

Measure the cold start of `nx-mcp-codex`, the server the plugin starts
directly, on a loaded machine and against a remote engine. The research used a
copy of the earlier launcher with its version check changed and a stand-in for
`nx-mcp` (268-research-21). That launcher and its version floor are gone
(nexus-hxa24). nexus-ehyt4 keeps only the check that the first tag's client
carries `nx-mcp-codex`. The result feeds Open Questions 5 and 8.

#### Step 3: Owner-only engine read

Implement the dedicated owner-only engine read as specified under Session
context and mail in Technical Design. Open Question 4 is decided
(nexus-c6t9v.1.1): a per-thread cursor the route takes as `since`, no age-out, a message
pending until it is read and acknowledged. Done in nexus-c6t9v.1.8 (engine-service
v0.1.213).

#### Step 4: Production mailbox read tool and native UserPromptSubmit hook

Add the argument-free `mailbox_peek` tool to the production Nexus MCP server,
and bundle the native `UserPromptSubmit` MCP hook that calls it, declared in
the portable manifest. The tool returns a bounded MCP text result with fixed,
attributed notices and message references, and keeps message bodies out of
automatic context. A call that passes any argument is refused before the tool
body runs, so it reads nothing and leaves the cursor alone (nexus-c6t9v.1.19). A
call the model makes itself moves the same per-thread cursor as the hook's. The tool joins the nexus server's plugin-counted specs
(8,000 bytes each, 64,000 shared; Tool budget) unless the user-level block is
installed, and it needs a `readOnlyHint` entry in `CODEX_ANNOTATIONS`
(`codex_profile.py`) or Codex prompts for it. The tool is in the source
(dd31f48a18, with its annotation in 04d75d3b6c). This step depends on Step 3.

#### Step 5: Deadline below the hook timeout

Run the engine read under a data-token deadline set below the hook timeout, so
a hung engine does not hold the prompt past the budget. Open Question 8 set the
values: a 1.5 s read, probe included, under a 3 s hook timeout, with a breaker
after three consecutive failures that skips the engine for 60 s. Done in
dd31f48a18 (the tool) and 88524654ea (the declared timeout).

#### Step 6: No-token notice

When the tool finds no usable token, return the fixed notice that mail could
not be checked, without a network call. Sam's ruling on Open Question 9 (2026-12-14,
nexus-c6t9v.1.3) set the rule for the other paths: the same line covers a read that
fails. A thread with no identity yet is not one of these: the tool adds nothing
(nexus-fban1; Session context and mail). The Technical Design applies it to a read past the deadline and an open breaker
as failed reads, and the paths that fail before the tool runs get no tool notice.
Step 8 extends the line by one variant, chosen by the RDR-268 lead (nexus-c6t9v.2.16):
a thread whose identity another live process holds shows the same opening with
the holder's pid (`...checked: this thread's identity is held by pid N. It is
taken up here when that process ends.`). The pid and host are validated to a
fixed shape, and anything else falls back to the plain line. It names no action
to take, in keeping with Open Question 1's rejection of a notice that tells the
user to restart.

### Phase 2: Session hooks, generated profiles and enforcement (CLOSED, 2026-12-19)

#### Step 7: Session and continuation hooks

Register the trusted `SessionStart` and compaction handlers, and the bounded
continuation hook for a missing required review. Built (nexus-c6t9v.2.11, .2.12):
SessionStart adds the Codex guidance and the thread's threads-board entry and, after
a compaction, restores the checkpoint PreCompact wrote (Codex lets PreCompact add
no context: its output parser, `output_parser.rs:241-248`, reads no context field
and the generated pre-compact output schema has none); Stop continues a turn that edited files without both reviews, at most
twice per thread and turn, when `NX_CODEX_REQUIRE_REVIEWS=1` (an environment
switch for now); SessionEnd flushes flagged T1 rows to T2 within 1.5 s. Only the
checkpoint is scoped to the thread and its binding generation; the Stop counter is
keyed by thread and turn, and SessionEnd keeps no state. A fork resolves its
identity on its own. Test each handler through the real hook parser, and check that
the board entry loads on a resumed, cleared, forked and compacted thread and that a
new thread gets guidance only. The `compact` source is verified
live at 0.177.4 (SessionStart runs again on the first turn after a compaction with
`source` `compact`; `tests/test_codex_hook_parser_live.py`), and the identity a desktop thread supplies
is verified by source and a live run but not on a desktop thread (API
Verification; Open Question 2).

#### Step 8: Address recheck after reconnect

Recheck the address after a reconnect, so replies route to the active mailbox
(built, nexus-c6t9v.2.16). After a rebind of the same identity, the default
sender, a reply's `from`, the `from_address` check, `mailbox_send`, the
`mailbox/<identity>` subscription and `mailbox_peek` all name the active
identity with the new token. When the engine has ended the thread's identity, a
new process binds a new address, replies come from it, the old id is refused as
`from_address`, and mail left at the old address is not shown (it is not
recovered). Rows: `tests/identity/test_codex_address_recheck_engine.py`, real
engine.

The two-process case, which the Open Question 3 ruling did not decide, was
decided by the RDR-268 lead (colophon, 2026-12-18, nexus-c6t9v.2.16). Before the
change, a second process for a thread met 409 `held` on its resume and minted a
second ephemeral identity: the thread's mail split across two addresses, the
session index followed whichever process started last, and the first address's
mail was stranded once its process ended. A thread let go for the cap that
returned split the same way, because each lease presented a new `started_at`.
The options were:

- A. The newest process takes the identity over and the older one goes inert.
  This needs the engine to let the data credential displace a live same-host
  holder, which loosens the RDR-253 holder fence (the session id is derived from
  the thread id) and needs an engine release. Held for Sam if takeover is ever
  wanted.
- B. Each process keeps its own address. This pins the split.
- C. The live holder keeps the identity (chosen). A process whose resume meets
  409 `held` stays unbound, mints no second identity, shows `Nexus: mail could
  not be checked: this thread's identity is held by pid N. It is taken up here
  when that process ends.`, refuses sends as having no active identity, and
  takes the same identity up at the back-off once the holder's process is gone.
  One process presents one `started_at` per session, so a thread let go for the
  cap returns to its own identity. Client only.

Eviction releases the identity (Sam, 2026-12-18, board ask `rdr268-held-thread`,
option 2). A process that lets a thread go at the cap hands the thread's lease to
a background worker, so no serving call waits on the engine. The worker sends
`release` for the thread's ephemeral identity, which goes to `unheld` at the same
generation with its address, mail and session index kept; another process that
serves the thread then resumes the same identity at once. They are kept for 30
days: an identity that nothing takes up in that time is removed with all three,
and a send to its id is refused (Sam, 2026-12-25, nexus-fban1; RDR-253). The worker retries an
engine outage, a 5xx or a token the lease can mint again (1, 2, 5, 15, then every
30 seconds), and the lease keeps renewing, so the identity stays held, not
lapsed, until the release lands. A thread that returns to the first process
cancels a pending release and waits for one already sent; it then takes the
identity up again (at the next generation if the release landed). Process exit
cancels the workers and starts no release; a send already on the wire may still
land, which only frees the identity for the next process. A transient failure is
retried for as long as the process lives (every 30 seconds once backed off).

The engine accepts the release from either credential only when the request
names the holder's own process: the host must be the holder's (`other_host`
otherwise), and host, pid and `started_at` must match the holder (`held`
otherwise); a `holder_gone` verdict opens no other way. The data credential must
also present the identity's own live token at the current generation. This
widens the data credential's scope in RDR-253 (Technical Design, the callers
of `bind`), which listed `release` among the events it may not send; RDR-253 is closed, so the
change is recorded here. Stale evidence (an old pid or `started_at`) is refused
as `held`. Exact evidence is not secret (`show` returns the holder), so a caller
holding the tenant credential can name it and release any ephemeral identity.
That adds no power: the tenant credential can already `end` any identity and
take one over, which yields its token, and RDR-253 records that a forged
`holder_gone` verdict lets a data-credential `resume` take a held identity. A
released identity is resumable by any bearer of either credential in the tenant,
with no verdict, until the thread's next server resumes it or retention removes
it 30 days after the release (nexus-fban1); a seat behaves the same after its
release, and is never removed. Keeping the address and the mail is the client's doing:
the engine would also resume an ended identity. Seat release and the RDR-253
verdict rules are unchanged. Java tests: `IdentityDataReleaseTest`; real-engine
rows for the data and the tenant (local install) credential, and for an engine
that is down at eviction, in `tests/identity/test_codex_address_recheck_engine.py`.

Bound, accepted by Sam as a recorded limit (2026-12-19, board ask
`rdr268-live-holder-bound`): a holder whose pid lives while its renewals have stopped
keeps the thread until its process exits. Two paths reach it:

- A release the engine refuses for good, after which the worker closes the lease
  and the identity stays held by the live pid: an engine older than this change
  (403 on the event, or 400 `not_a_seat`), or a thread identity promoted to a seat
  under the data credential (403 `forbidden`).
- A stalled process. No path to it is known: the lease renews on its own thread,
  so a blocked stdio read or event loop keeps renewing, and only a stopped
  process or a native call that holds the GIL would stop it.

The engine frees a same-host holder only on a verdict that its process is gone,
and a live pid gives none. Rows pin both, the second past the reservation
(300 s lapse plus 600 s). Freeing the holder on a lapse was rejected by the
RDR-268 lead: it needs an RDR-253 fence change, and after a laptop sleep or an
engine outage it would let a newcomer take over while Codex still routes to the
first process.

#### Step 9: Generate profiles and install them (built, nexus-c6t9v.2.6)

Generate the Codex agent profiles from the shared role sources and copy them
into `$CODEX_HOME/agents` (`nx codex install-agents`; `--project DIR` for one
project's `.codex/agents`). Emit only role-file keys Codex accepts, rewrite
Claude-form tool names and protocol steps that a restricted reviewer cannot run,
and test that each generated role loads (268-research-18). Step 10 depends on
this step.

#### Step 10: The two named review agents

Add the code review expert and the substantive critic as the two named agents.
Each gets a brief with the active task, the exact worktree, the revision, the
acceptance condition, the expected verdict and a pinned digest of any
uncommitted input, and no forked conversation history. Each child checks its
target before review. The parent collects both verdicts as messages addressed by task path and waits
for any missing handback (built: `nx codex review-brief`, `review-check` and
`review-collect`; nexus-c6t9v.2.7). The dispatch skills pass `agent_type` when
the profile is listed and fall back to the role skill when it is not (Agents and
enforcement). A loopback test drives the bundled binary through a parent that
dispatches both reviewers, checks that each child gets only its own profile,
effort and brief, and that the parent holds across both verdicts. The
fail-closed case is tested too: a verdict with a bare `TARGET_OK`, a marker in a
sentence, quote or code span, or the line for another revision is held as
unchecked, and the exact line for the brief's revision is let through. This step
depends on Step 9.

#### Step 11: Codex hook-response adapter

Build the adapter that emits only fields in Codex's hook response schema, and
test each response through the real hook parser. The guards that run through
the adapter are checked in Step 17.

#### Step 12: MCP-write restriction for reviewers

Restrict the reviewers' Nexus writes by the route Open Question 6 chose: an
advisory rule (built, nexus-c6t9v.2.18). Codex 0.177.4 offers no per-role
restriction (268-research-19); an approval policy would be thread-wide, so it
would cover the parent too (inferred, not read). The rule is in the reviewer
profiles and role skills, the brief repeats it, and a `memory_put` row or a mail
that breaks it carries the child thread's identity. `tests/identity/test_codex_reviewer_attribution.py`
checks the identity token a child's `memory_put` sends, at the identity layer and
through the real tool. The attribution of the stored memory row still rests on
the engine code (`MemoryHandler`, `IdentityFence`). Other write routes are not
attributable (Agents and enforcement). The rule binds only the reviewer
profiles, role skills and brief, so the parent's own Nexus writes are
unrestricted and unchanged; whether an approval policy would bind the parent
stays inferred, not read, since it was not adopted.
On 2026-12-19 a reviewer in the bundled App Server sent test mail through
the released MCP server to a disposable engine. Its sender identity and
session were the child's. This checks attribution of mail only. See the
[acceptance runs](../mcp-hosts.md#codex-acceptance-runs).

### Phase 3 (CLOSED, 2026-12-19): Desktop acceptance and failure checks

#### Step 13: End-to-end workflow in the desktop entry point

Run one end-to-end workflow in the normal Codex desktop entry point. The
peer-message part is the MVV: a new thread loads project context, receives a
Claude peer's message on the next prompt, replies through its own mailbox, and
shows the sender labels of both hosts, with no manual inbox poll. The Codex
sender's label is correct only on a receiver carrying nexus-didxm, so run the
step from a receiver on the branch (Sender labels). Parent
mode: workspace-write, with the approval policy recorded for the run.
268-research-19 shows that the approval policy, not the sandbox, decided
whether MCP writes landed.

The reviewer part runs under the advisory route. A parent
dispatches the code review expert and the substantive critic on the same
revision and records both verdicts. Parent mode: read-only, which
268-research-12 showed stops the reviewers' filesystem writes. It does not stop
their Nexus writes (268-research-19); the advisory rule covers those. The parent
collects with `nx codex review-collect --revision <the brief's revision>` in its
stateless form, which writes no file; a read-only parent's zsh cannot create a here document's temporary file, so
the messages are piped in with `printf` (268-research-24).

The [reviewer part of Step 13](../mcp-hosts.md#codex-acceptance-runs)
passed in Desktop on 2026-12-19. A workspace-write session handed the pinned guide to a new
read-only project chat. The OS denied write access to a test file for the
parent and both reviewers. Each reviewer returned a verdict on the same
revision and file digest. The stateless collector returned `DONE`. This run
did not exercise MCP write permissions.

#### Step 14: MCP reload with unchanged configuration (must pass)

Reload the Codex MCP server with an unchanged configuration while the identity
is live, then send a peer message. Delivery must continue. Research-22 found
that a reload with an unchanged configuration did not restart the MCP process
or recover a lapsed identity, so this check covers only the live case. Parent
mode: workspace-write, the mode of the Phase 1 thread. The sandbox does not
gate the MCP identity for reads (268-research-19).

#### Step 15: App Server restart (documented behaviour, deferred)

Restart the App Server and assert the behaviour of the resumable lease: once
the old process is gone, the resumed thread takes its identity up again with its
mailbox, and mail queued during the gap is delivered (engine row
`lease_wiring::`). The earlier launcher's new address and stranded mail
(268-research-15, -22) is the contrast. The rebind is decided (Open Question 3,
Sam, 2026-12-14, nexus-c6t9v.2.3) and run against a real engine (nexus-c6t9v.2.20).
The two-process case is decided in Step 8 (option C, nexus-c6t9v.2.16): a restart
that overlaps the old process waits for it to end, then takes the identity up.
Parent mode: workspace-write, as in Step 14.

#### Step 16: Resume, compaction and fork checks

Repeat the prompt check after resume and after compaction. A second thread and
a fork must be denied fresh access through the owner-only read. T1 is not
mailbox authority: a `spawn_agent` child reads and writes its parent's scratch
by design and keeps its own identity and mailbox. Also check that an unrelated
root does not read the tree's scratch (by convention, not by authority), and
that a hook-initiated call inside a child sees the child's own tree store
(`test_codex_tree_scratch.py`). A thread that Codex starts as a new root (a
user-level fork, with a new `sessionId`) is unverified. A stale or
revoked binding must yield no data, including when superseded before the final
authorization check. An interrupted or repeated prompt must leave unread mail
recoverable (268-research-14). Parent mode: read-only. 268-research-19 showed
that a child under a read-only parent reached its own Nexus identity, so reads
need no write mode. Under `nx-mcp-codex` the child has its own identity and
mailbox and the same T1 scratch as its parent (`thread_identity.tree_of`).

#### Step 17: Failure checks

Test unavailable Nexus, cold start (the Step 2 result), an untrusted or
modified hook (268-research-2), a lapsed lease (268-research-22), a timeout
at the 1.5 s read and 3 s hook values Open Question 8 set, a never-ready MCP server, a dropped role
(268-research-18), and a rejected write against the primary checkout. Record
hook latency. The timeout check is pinned by the stalled-transport tests of
`tests/mcp/test_mailbox_peek.py`; a hung engine under a live Codex was run on nexus-c6t9v.1.18 (closed).
The [write checks](../mcp-hosts.md#codex-acceptance-runs) ran on 2026-12-19.
The sandbox refused the primary writes. The adapter passed the real parser
with the guards registered separately. The 8.10.6 Codex plugin registered
no Git guard; nexus-e7rm4 added one on 2026-12-20. Parent mode for the rejected write: read-only or workspace-write,
never full access. Under full access a child's edit, commit and plain push
landed. Under the other two modes only the sandbox stopped the writes
(268-research-20).

#### Step 18: Disable hooks and check the Claude distribution

Verify that disabling the hooks leaves the existing skills and explicit MCP
workflow usable, and that the Claude distribution continues to load its
existing hooks. Record which guardrails are enforced and which are advisory on
each tested surface. Broader role coverage and idle wake are separate
decisions.

The [guardrails table](../mcp-hosts.md#codex-guardrails) records tested
surfaces and gaps (nexus-c6t9v.3.13). One advisory check is the reviewer
check line. `nx codex review-collect` trusts its
children's output, so a child that knows the revision can still print the check
line without running the check. Requiring the revision closes a stale or
wrong-target check, and it is advisory, not enforced.

## Open Questions

- Decided for the rule on 2026-12-14 (Sam; nexus-c6t9v.3.1), open for the
  data-credential run: how does a lapsed lease recover, and how is the user
  told? A lease lapses
  when its own clock passes its token's expiry, as a sleep would, under either
  credential, and under a data credential on any expiry (268-research-22).
  Delivery then goes silent, and the only notice is a log line
  (`TOKEN_LAPSED_NOTICE` in `src/nexus/mcp/identity_lease.py`). A reload with an
  unchanged configuration did not recover it. The only recovery observed on the
  earlier launcher was an App Server restart, which bound a new address and
  stranded the old mail. RDR-253 has a lapse recovery path that this draft
  cites as a precedent and does not adopt: a `startup` that names a seat whose
  holder is lapsed and still running starts an ephemeral identity; a `clear` or
  `fork` revives a lapsed seat in its own process; and after an expired token, a
  SessionStart bind writes a fresh token into the file
  (rdr-253-session-identity.md, the startup table and "Renewal, refresh, lapse
  and sleep"). Sam's ruling is to rebind in process. When the lease lapses, the
  MCP process runs the thread bind of Open Question 3 again at the next prompt,
  gets a fresh token at the same address, and delivery resumes with no App Server
  restart. Until the rebind succeeds the prompt shows the fixed "mail could not
  be checked" line of Open Question 9. Rejected: a notice that tells the user to
  restart, and an earlier token refresh, which cannot cover a sleep past the
  token's life or an expiry under a data credential (nexus-c6t9v.3.1). The MCP
  process makes the call, and the ruling names no role for the hook.
  Under `nx-mcp-codex` the shipped lease already recovers at the next tool call:
  `IdentityLease.ensure_live` does the heartbeat's work at once, and at most once per
  5 seconds while the lease stays unready (`identity_lease.py`, `ensure_live`), and
  `tests/identity/test_codex_thread_identity.py:284`, run against the in-memory
  engine of `tests/identity/fake_engine.py`, steps the clock past the token's life
  and sees the next call return the same identity with a new token. Built and run
  against a real engine in nexus-c6t9v.2.21
  (`tests/identity/test_codex_rebind_engine.py`): a stepped lease clock, an
  engine-only expiry under the data credential and a failed rebind each recover
  at the next prompt, the last at most once per 5 seconds. An engine-only expiry
  now recovers at the refused prompt itself when that prompt's read deadline
  holds, and otherwise at the next one (nexus-c6t9v.3.10). A lapsed identity's
  read is refused (the engine answers 401: `IdentityMailboxPeekTest`). That
  refusal, or a 403 `identity_token_required`, marks the process-owned lease
  whose token was refused; the mark is noted where the read ran, so it
  survives the read deadline (`mail_peek.py`, `_note_refusal`;
  `tests/identity/test_codex_lease_edges.py`). The prompt that met the refusal
  then starts the same identity again and, when that gave a new token for the
  same identity, reads once more with it, in the worker the read deadline
  bounds (`_read_noting_refusal`, `thread_identity.rebind_current`). If that
  fits, the refused prompt delivers the waiting mail and shows no notice. There
  is no second retry. A 401 on another fenced request marks the lease only when
  it outlives the store's own data-credential re-mint and retry, and starts
  nothing by itself (`token_header.note_refusal_survived`, called from
  `_refreshable_client._request`, so only the stores on
  `RefreshableHttpStoreMixin`: the tuple, memory and other T2 stores; a fully
  pinned store's first 401 counts, as it makes no retry). The T1 scratch store,
  `groups.py` and sends, which are resent once without the token, do not mark
  the lease. A wall clock stepped back owes a process-owned lease a refresh at the
  next tick (`identity_lease.py`, `_observe_wake`). A lapse that leaves no usable
  token makes the tool return the fixed line without a network call.
  Evidence for the fit, stated exactly: the fake engine runs the flow at the real
  1.5 s deadline (`tests/identity/test_codex_peek_rebind.py`), and the real local
  engine runs it at a 10 s deadline (`test_codex_rebind_engine.py`, the row that
  delivers). One more real-engine row runs the refused prompt at the shipped 1.5 s
  deadline and records its elapsed time: 0.01 s and 0.06 s in two runs, both delivered without the notice. That is a loopback
  engine. On a cloud engine the refused read has already spent a data-token
  re-mint and retry in `_refreshable_client` before the rebind starts, and the
  rebind adds the start bind and the second read, so a miss is expected to be
  common there, and a prompt that misses behaves as it did before this change.
  The Step 17 run (nexus-c6t9v.3.10) records those numbers.
  Residuals, each leaving the fixed "mail could not be checked" line with the
  mail still at its address:
  - a deadline miss: the worker goes on, and when the rebind used up the
    deadline it usually makes no second read; the cursor does not move, so no
    mail is lost, and the next prompt delivers it once the worker has finished.
    A worker still running past its deadline holds the lease's `_ensure_lock`
    and `_tick_lock`, so the next call can wait on them, time out and count
    toward the breaker;
  - the 5-second `ENSURE_RETRY_S` back-off: a refusal inside the window finds
    the token unchanged and makes no second read;
  - a 401 that is not about the identity token (any 401 counts, as the 401 body
    is a bare `unauthorized`): one needless start of the same identity, at most
    once per window;
  - the 404 or 409 fallback of `_recover_lapse`, which binds a new identity:
    the mail stays at the old address. That is how it was before this change;
    the refused prompt does not read the new, empty mailbox with the old cursor
    (`rebind_current` gives no token when the identity changed).
  The Step 17 lapsed-lease run (nexus-c6t9v.3.10, closed 2026-12-18) checks
  recovery where it used to check silence.
- Closed: can users discover and trust the generated hook in the normal desktop
  UI, and what is the supported version floor? Sam decided on 2026-12-15 (comments
  on nexus-c6t9v.2.1 and nexus-c6t9v.1.4), ahead of the measurements. The identity
  source is `_meta.threadId` on each tool call, recorded by Sam as built
  (`thread_identity.py`, reviewed, live in his Codex app). `CODEX_THREAD_ID` is not
  in an MCP child's environment (268-research-3; Session context and mail), so the
  precondition that nexus-c6t9v.2.3 set, that the desktop app supplies it, is met
  by `_meta.threadId` instead (inferred from those two records). The trust path is
  to install, then review the hooks in Codex. Check trust after each upgrade.
  Even a version-only change can reset it. `nx doctor` reports an untrusted
  or changed hook. The floor is
  Codex 0.177.4, the tested build, and `nx doctor` and the Codex `setup_status`
  warn below it (`FLOOR` and `_version_row` in `src/nexus/codex_doctor.py`;
  `src/nexus/mcp/_first_run.py:159-162`). The desktop-bundled binary and portable
  package were first run in disposable App Server profiles. Graphical Desktop
  checks subsequently passed for installation and trust (nexus-c6t9v.1.5),
  peer mail (nexus-c6t9v.1.20) and independent review (nexus-c6t9v.3.4).
- Decided for the rebind on 2026-12-14 (Sam; nexus-c6t9v.2.3), open for two
  processes: does the resumable lease keep a Codex thread's mail across every
  restart? Sam's ruling is to rebind the thread's identity. On start the MCP
  process resumes the identity keyed by a session id derived from the thread id,
  through the engine's bind route, in place of starting a new ephemeral one, so the
  address stays, nothing is stranded and peers' replies keep working. He set two
  preconditions: that the desktop app supplies the thread id (the bead names
  CODEX_THREAD_ID; met by `_meta.threadId`, inferred, see Open Question 2), and that a rebind works with the managed
  data credential, because only the tenant credential was tested
  (268-research-17). If the data-credential rebind fails, the fallback is to
  forward pending mail to the successor. Rejected: a named seat per thread
  (Alternative 6). Under `nx-mcp-codex` a later process for the same thread
  already takes the identity up again with its mailbox (for 30 days,
  nexus-fban1), and a process exit leaves
  the identity open (Session context and mail): `_resume_process`
  (`identity_lease.py:614-640`) binds with event `resume`, and
  `tests/identity/test_codex_thread_identity.py:118` pins the same address with a
  new generation after an app restart, against the in-memory engine. The earlier
  launcher bound a new ephemeral address after a clean exit, and its client claimed
  nothing from the old one (268-research-15); a resume on the engine's bind route
  with the tenant credential reached the old mail (268-research-17). What stays
  was the data-credential precondition, now run against a real engine
  (nexus-c6t9v.2.20, `tests/identity/test_codex_rebind_engine.py`), and the
  two-process case, which the ruling did not decide. The RDR-268 lead decided it
  on 2026-12-18 (Step 8, option C, nexus-c6t9v.2.16): a second live process waits
  for the holder and mints no second identity, and a thread let go for the cap
  returns to its own identity. A send to an ended ephemeral address returned
  success with no notice (268-research-17).
- Closed: how does a pending reference leave the owner-only read window? Sam
  decided on 2026-12-14 (nexus-c6t9v.1.1): a per-thread cursor, acknowledged on
  read. The prompt hook shows only references newer than the last ones it showed for
  that thread, and the route takes the cursor as `since`. A message stays pending
  until the model reads it through the mail tool, which acknowledges it; a restart
  resets the cursor and shows pending mail again once. There is no age-out. Rejected:
  claim and acknowledgment at the hook, which loses references the model ignored,
  and an age-out after N prompts, which still blocks and where N is a guess. The
  spike's read returned the oldest eight with no cursor, and a message seen but not
  acknowledged kept its slot (268-research-16). RDR-208 and RDR-245 describe the
  drain this read replaces (a hook that claims, acknowledges and renders at each
  prompt). Step 3 was built on this decision (nexus-c6t9v.1.8).
- Decided with Open Question 8: what latency is acceptable against the supported
  engine deployments? Sam decided on 2026-12-15 (nexus-c6t9v.1.2), ahead of the
  measurements, a 1.5 s engine read under a 3 s declared hook timeout with a breaker
  (Open Question 8). The figures behind it: on loopback a successful warm read took 7
  to 40 ms, and a cold hook ran 0.6 to 2.2 seconds by its own duration. The fixture's
  three-second timer starts at `hook/started`, and the stand-in for the earlier
  launcher left about one second of it (268-research-21). Step 2's measurements of
  `nx-mcp-codex` on a loaded machine and against a remote engine were run on
  nexus-c6t9v.1.6 and .1.18 (closed; a lab-host engine and a fixture model). Cloud
  latency is not measured. The runs can move the budget.
- Decided for the route on 2026-12-14 (Sam, nexus-c6t9v.2.2).
  The reviewers' MCP writes are restricted by an advisory rule
  (nexus-c6t9v.2.18); the approval-policy route is not adopted, because it
  would be thread-wide and cover the parent too (inferred, not read), and the
  decision is revisited if Codex adds a per-role MCP restriction. Step 13 verified
  the handoff to a read-only Desktop parent with both generated reviewer
  profiles installed. Full profiles load (268-research-18). Codex 0.177.4 has
  no per-role Nexus write restriction: the
  role file's `disabled_tools` is ignored, and a profile or thread configuration
  removes a tool from the parent as well as the child (268-research-19). The
  approval policy decided whether the reviewers' MCP writes landed
  (268-research-19); that it is thread-wide, so it covers the parent as well, is
  inferred, not read. A layout that lets a workspace-write child commit
  in its own worktree remains a separate question (268-research-20).
  One live dispatch ran on 2026-12-15 against the
  bundled 0.177.4 binary and the signed-in account's model (`gpt-6-luna`): a
  parent at `low` effort dispatched `nexus-code-review-expert` by `agent_type`;
  the child's instructions held the whole generated profile and the parent's did
  not, the child ran at `high`, ran `nx codex review-check`, saw the `TARGET_OK` line, and
  ended with the verdict and gate-record blocks (268-research-24;
  `tests/test_codex_reviewers_live.py`, run with `RDR268_LIVE=1`). The child had
  no Nexus tools there. The later [mail and guard runs](../mcp-hosts.md#codex-acceptance-runs)
  used the bundled App Server and a scripted model.
- Closed: which step is the Minimum Viable Validation? Phase 1 (Steps 1 to 6),
  as stated under Minimum Viable Validation.
- Closed: what timeout does the prompt hook get, and does it need a breaker? The
  three seconds in the research fixture is its configured hook timeout
  (`evidence/rdr-268/run.py:409`; `evidence/rdr-268/outage.md:32`), not a Codex
  limit. The package declares hook timeout 3 s (Codex timeouts are whole seconds,
  `protocol/src/hooks.rs:159`; the 2.5 s design budget of nexus-c6t9v.1.2 cannot be
  declared; Sam approved 3 s on 2026-12-15 on nexus-c6t9v.1.2). The engine read has
  a 1.5 s deadline, the `/version` probe included, with at most 0.5 s more for
  sender lookups. A breaker opens after three consecutive failures and skips the
  engine for 60 s; a success resets the count and a call with no token neither
  calls nor counts (`mail_peek.py`, dd31f48a18; the declared timeout, 88524654ea).
  A 502 injected at the HTTP transport outlived the hook by 14 seconds because the
  spike set no deadline (268-research-21); stalled-transport tests now bound the
  read and the probe, and a hung engine under a live Codex was run on
  nexus-c6t9v.1.18 (closed). Steps 5
  and 17 take these values.
- Closed: which common notice, order and capability check apply to the paths that
  now deliver nothing silently? Sam decided on 2026-12-14 (nexus-c6t9v.1.3): one
  fixed "mail could not be checked" line when the tool has no usable token or the read
  fails, a capability probe, and the engine first. The tool probes `GET /version` for
  `mailbox_peek_supported` on its first call (the RDR-253 `identity_self_seat_supported`
  precedent) and says once when the engine is too old; the engine carrying the route
  (v0.1.213) ships before the client. An untrusted or edited hook, a server that never
  becomes ready and a hook timeout fail before the tool runs, so they are documented as
  Codex-side with no tool notice. `nx doctor` and the Codex `setup_status` report an
  untrusted or modified hook; no in-thread notice for it was seen (inferred, not read:
  discovery.rs pushes no warning when it drops the hook, and the host's own display was
  not checked). Rejected: client first, and no notice. Step 6's common notice and the
  failure rows follow this decision (nexus-c6t9v.3.2).
- Closed: which alternatives need a recorded comparison? Two, each added when
  its question was decided: claim and acknowledgment at the hook against a cursor
  read (Alternative 5; Open Question 4) and a named seat per thread against
  resuming the thread's identity (Alternative 6; Open Question 3). Source:
  nexus-c6t9v.4.
- Decided and built: how does a push from a Codex thread get attributed to the
  thread's identity? Sam, 2026-12-20 (nexus-o5x5r): the Codex-side Nexus MCP server
  writes the push record with the thread's in-memory token, no credential goes to
  disk, and the engine changes so that the thread can own a CI failure it pushed.
  As built: the push script writes the sha256 of a one-time code into the push
  record and prints the code last. The thread calls the Codex-only tool
  `ci_push_claim` with it, which writes a second push row stamped by the thread. The
  engine takes the claimer as the pusher when the code matches the hash, and mails
  the thread a notice when it owns a red. A delegated agent's claim is refused; its
  parent claims from the lines the agent hands back. An unclaimed push goes to the
  board leader with reason `codex_push_unclaimed`. The code grants no access, and
  it does stay in Codex's own session files, because the thread's tool output holds
  it. A recorded run with Codex 0.178.0, a real engine and a scripted model covered
  push, claim, red, notice, acknowledgment, fix and green, and the refusals
  (`tests/test_codex_push_claim_live.py`). It did not cover a live model, or the
  wake of an idle thread before its acknowledgment deadline. The engine half needs
  an engine release.
  The state before that work: A push made from a Codex shell is recorded unstamped, because the shell
  holds no Nexus session or token. `nx-mcp-codex` removes `NX_SESSION_ID`,
  `NX_T1_SESSION` and `NX_T1_SESSION_ID` from its environment
  (`src/nexus/codex_mcp.py:19-25`), the thread lease keeps its token in memory with
  no token file, and under `NX_MCP_HOST` the client finds a token only through a
  file that `NX_IDENTITY_TOKEN` names (`src/nexus/identity/token_header.py:122-131`).
  The thread's session id is a public `uuid5` of its thread id, so neither it nor a
  claimed sender can prove ownership. A red on such a tip goes to the board leader
  with reason `no_record` (`OwnerDecision.java:32, 385`). The bead records a
  fallback for now, a `docs/contributing.md` note and a test, neither pushed when
  the bead was written: after an unstamped push, mail the board leader the tip, its base and your identity
  (nexus-o5x5r, 2026-12-18). One design was found and not built: the Codex MCP
  server mints a delegated child of the thread identity, with the parent proven by
  its in-memory token, writes the child's token to a file with mode 0600 under
  `<config>/identity/delegated/`, and returns the path, and the pusher runs
  `NX_IDENTITY_TOKEN=<path> scripts/git-push-develop.sh`. It needs
  `DelegatedIdentity.begin` to pass a session id, because it sends `None`
  (`src/nexus/operators/delegated_identity.py:167, 229`) and the engine stamps the
  sender's session only from a binding row that has one (`IdentityFence.java:230-239`):
  without it the client prints `PUSH_RECORD_OK` while the engine stamps null. It
  writes a credential to disk and changes what the engine is sent, so colophon
  held it for a design of record (nexus-o5x5r, 2026-12-18, folded in here under
  nexus-c6t9v.4). The 2026-12-20 ruling does not take this design.

## Test Plan

- **Scenario**: Clean Codex profile and linked test worktree, install through
  the local marketplace, and check trust. **Verify**: The trust behavior is
  recorded, with the desktop and CLI versions tested (Step 1).
- **Scenario**: Cold start of `nx-mcp-codex`.
  **Verify**: First-prompt latency is recorded on a loaded machine and against a
  remote engine (Step 2).
- **Scenario**: New thread in the desktop entry point that has made one nexus
  tool call (which gives it its identity, nexus-fban1), with a Claude peer
  sending it a message, and no manual poll. **Verify**: The thread loads guidance and
  Codex's own `AGENTS.md`, receives the message on the next prompt, and replies through its own
  mailbox. This is the MVV (Steps 3, 4 and 13).
- **Scenario**: Session and continuation hooks. **Verify**: The context loads on
  a resumed, cleared, forked and compacted thread (a new thread gets guidance only),
  the checkpoint is scoped to the thread and generation (the Stop counter is keyed by
  thread and turn, and SessionEnd keeps no state), a hung engine costs a start at most 1.5 s, and each handler passes the
  real hook parser; the install gate loads the hooks in a real Codex and compares
  the doctor's trust answer with Codex's (Step 7).
- **Scenario**: Each generated role loads. **Verify**: Every generated profile
  loads and is offered to the model as an `agent_type`, with no Claude-only key
  that makes Codex drop it; a control role with one is dropped and reported
  (Step 9; `tests/test_codex_profiles.py`).
- **Scenario**: Two independent reviewers on one revision. **Verify**: Both are
  dispatched by `agent_type`, each child gets only its own profile, effort and
  brief, both verdicts are recorded, a `TARGET_MISMATCH` from either, or a verdict with no exact check line for the
  revision, holds the parent, and no manual inbox poll is used. The loopback test covers this
  against the bundled binary; the live run is behind `RDR268_LIVE=1` (Steps 10
  and 13).
- **Scenario**: Sender labels from a Claude and a Codex sender, received on a
  machine carrying nexus-didxm. **Verify**: Both labels are correct, a mismatched
  sender still warns, and a v8.8.0 receiver reads the Codex sender as
  `[unverified]` (Steps 4 and 13).
- **Scenario**: A spawned child and scratch. **Verify**: The child reads the
  parent's note and the parent reads the child's; an unrelated root reads
  neither; a flagged note reaches T2 when the server stops. Tests:
  `test_codex_tree_scratch.py` and the engine row `lease_wiring::`.
- **Scenario**: A second thread and a fork. **Verify**: Both are denied fresh
  access through the owner-only read (Step 16).
- **Scenario**: A stale or revoked binding, including one superseded before the
  final authorization check. **Verify**: No data is returned (Step 16).
- **Scenario**: An interrupted or repeated prompt. **Verify**: Unread mail stays
  recoverable (Step 16).
- **Scenario**: MCP reload with an unchanged configuration, while the identity
  is live. **Verify**: Delivery continues. This check must pass (Step 14).
- **Scenario**: App Server restart. **Verify**: Once the old process is gone,
  the resumed thread takes its identity up again and receives the mail queued
  during the gap. A restart that overlaps the old process waits for it to end,
  then takes the same identity up (Step 8, option C; real-engine rows in
  `tests/identity/test_codex_address_recheck_engine.py`).
- **Scenario**: Resume and compaction. **Verify**: The prompt check passes after
  each event (Step 16).
- **Scenario**: Per-role MCP write restriction. **Verify**: The reviewer rule
  forbids exactly the live non-read-only tools of the two Nexus servers, and no
  rendered reviewer skill or profile keeps a mandatory write step (Step 12). The
  dispatch skills tell the parent to store each reviewer's record, and the token
  a child's `memory_put` sends is tested. Whether a reviewer child's write is refused is not claimed: the route is
  advisory.
- **Scenario**: Unavailable Nexus, cold startup, an untrusted or modified hook,
  a lapsed lease, a timeout, a never-ready MCP server, and a dropped role.
  **Verify**: The prompt stays usable, the mail stays pending, and hook latency
  and timeout behavior are recorded. The timeout value is the one Open Question
  8 decided (Step 17); a hung engine under a live Codex was run on nexus-c6t9v.1.18 (closed).
- **Scenario**: A rejected write against the primary checkout, in a read-only or
  workspace-write parent. **Verify**: The sandbox refuses the write. Record separately
  what the installed package and the guards registered through the Step 11
  adapter deny ([Step 17 results](../mcp-hosts.md#codex-acceptance-runs)).
- **Scenario**: Hooks disabled. **Verify**: The skills and explicit MCP workflow
  remain usable, the Claude distribution still loads its hooks, and enforced and
  advisory guardrails are recorded for each tested surface (Step 18).

## Validation

### Testing Strategy

The loopback research covered the engine failure classes, cold start and expiry
(268-research-21 and -22). Run since: cold start of the shipped MCP command against
local and remote engines (nexus-c6t9v.1.6), and the guards through the packaged hook
with the Codex adapter (nexus-c6t9v.3.11). Cold start on a loaded machine was run on
nexus-c6t9v.1.6. Not run, and carried by no bead: a 503 and the shared gateway hold,
a real sleep, and a managed credential through the desktop reconnect path.
The done condition for the first release is the Minimum Viable Validation
(Phase 1).

### Performance Expectations

The fixture's hook timeout is three seconds (`evidence/rdr-268/run.py:409`);
the shipped values are a 1.5 s read under a 3 s hook timeout (Open Question 8). The loopback latency
figures are under Open Questions, and the Step 2 measurements that could move the budget were run (nexus-c6t9v.1.6 and .1.18, closed; Open Question 5). The draft sets
no throughput target.

## Finalization Gate

> Complete each item with a written response before marking this RDR as
> **Accepted**. Written responses prevent rubber-stamping and produce a review
> record.

### Contradiction Check

Tension: the Proposed Solution relies on the engine's expiry and recovery paths
(Session context and mail). The
research saw recovery under the tenant credential at the next scheduled refresh,
and a lapse under a data credential with no recovery observed (268-research-22).
The draft does not say what a data-credential lapse does. See Open Question 1,
which now records Sam's 2026-12-14 ruling (rebind in process at the next prompt,
the fixed notice until it succeeds; nexus-c6t9v.3.1). Whether the rebind holds
under a data credential against a real engine is not yet run (the rebind in
nexus-c6t9v.2.20, the lapse recovery in nexus-c6t9v.2.21).

### Assumption Verification

The draft has no Critical Assumptions section, so no assumption is marked
Verified or Unverified. The graphical Desktop acceptance checks now include
both live reviewer verdicts. Push attribution is separate.
The read window, the latency budget, the notice
and the version floor have since been decided (Open Questions 2, 4, 5, 8 and 9).
The data-credential rebind and the lapsed-lease run were run against a real engine
(nexus-c6t9v.2.20, .2.21), and the two-process restart case was decided and run
(Step 8, nexus-c6t9v.2.16); what stays open there is the held-by-a-live-pid bound
(board ask `rdr268-held-thread`).
Status: open.

#### API Verification

| API Call | Library | Verification |
| --- | --- | --- |
| `UserPromptSubmit` MCP hook declared in the portable manifest | Codex 0.177.4 | Spike (268-research-2, 268-research-6) |
| Argument-free `mailbox_peek` tool on the Nexus MCP server | Nexus MCP server | Spike (268-research-9). In the source (dd31f48a18) and read-only annotated. In the Codex profile it joins the plugin-counted specs (8,000 bytes each, 64,000 shared) unless the user-level block is installed, and needs a `readOnlyHint` entry in `CODEX_ANNOTATIONS` (`codex_profile.py`) or Codex prompts for it |
| Dedicated owner-only engine read | Nexus engine, engine-service v0.1.213 | Spike (268-research-7, 268-research-8); shipped as `POST /v1/tuples/mailbox_peek` with `mailbox_peek_supported` in `GET /version` (nexus-c6t9v.1.8), pinned by the engine tests |
| `SessionStart`, including source `compact` | Codex 0.177.4 hooks | Verified live at 0.177.4: `SessionStart` runs on the first turn after a compaction with `source` `compact` (`tests/test_codex_hook_parser_live.py`). Step 7 |
| `_meta.threadId` on an MCP `tools/call` (the calling thread) | Codex 0.177.4 | Verified by source and the live Codex run of round 5 (`mcp_tool_call.rs:1544-1546,1725-1740`). No desktop-thread run is recorded here; Sam recorded it as built and live in his Codex app on 2026-12-15 (comment on nexus-c6t9v.2.1). `CODEX_THREAD_ID` is not in an MCP child's environment (268-research-3). Open Question 2 (closed) |
| `_meta.sessionId` on a `tools/call` (the root thread's id, shared by every descendant) | Codex 0.177.4 | Verified by source at rust-v0.177.4 and the live Codex run of round 5 (`core/src/session/session.rs:729,1107`) |
| `_meta.sessionId` on a hook-initiated call | Codex 0.177.4 | Absent, by source (`hook_mcp_executor.rs:41-44`); only `threadId` is sent |
| `sessionId` of a thread that Codex starts as a new root (a user-level fork) | Codex 0.177.4 | Unverified |
| Continuation hook for a missing required review | Codex 0.177.4 hooks | Verified live at 0.177.4: a Stop `decision: block` with a reason continues the same turn, and `stop_hook_active` is true on the next Stop (`tests/hooks/test_codex_stop_review.py`). Step 7 |
| `disabled_tools` in a role file | Codex 0.177.4 | Spike (268-research-19): ignored in the role file; effective in the profile or thread configuration |
| Hook response with a `reason` key | Codex 0.177.4 | Spike (268-research-20): rejected by Codex. The adapter drops it; the live parser tests run the adapted and the raw response |
| Custom agent profiles from project configuration | Codex 0.177.4 | Spike (268-research-11) |
| A plugin package carrying agent profiles | Codex 0.177.4 | Inferred, not read: the build writes `codex/<plugin>/agents/*.toml` only as the source `nx codex install-agents` copies from, and whether Codex loads or ignores a plugin's agents directory is untested, so the profiles are copied into the user layer |
| Custom agent profiles from `$CODEX_HOME/agents` | Codex 0.177.4 | Loopback run (`tests/test_codex_profiles.py`): all eleven generated roles offered in `spawn_agent`'s `agent_type`, a role with a `color` key dropped |
| A role file's `model_reasoning_effort` against `spawn_agent`'s `reasoning_effort` | Codex 0.177.4 | Loopback run (`tests/test_codex_reviewers_loopback.py`): the role's own value wins, so profiles set none |

### Scope Verification

Phase 1 (Steps 1 to 6) is the Minimum Viable Validation, and its scope is the
prompt-time mail path only. Reviewers, guards and restart continuity are
outside it (Minimum Viable Validation; Open Question 7, closed).

### Cross-Cutting Concerns

- **Versioning**: The tested build is Codex 0.177.4 (268-research-2), and it
  is the supported floor (Sam, 2026-12-15, nexus-c6t9v.1.4). `nx doctor` and the
  Codex `setup_status` warn below it (`FLOOR` in `src/nexus/codex_doctor.py`;
  Open Question 2).
- **Build tool compatibility**: Not addressed in the draft.
- **Licensing**: Not addressed in the draft.
- **Deployment model**: The package installs through the local marketplace and
  the `nx-mcp-codex` console script (Step 1; Relationship to Prior RDRs). The owner-only
  read route, `POST /v1/tuples/mailbox_peek`, is in engine-service v0.1.213, the floor
  for the mail check; an older engine answers 404 and has no `mailbox_peek_supported`
  flag (268-research-9). The engine ships before the client (Open Question 9, closed).
  conexus 8.9.0 carries the Codex package (skills, servers, `nx codex install-servers`).
  The release after it adds the five hooks, `mailbox_peek` with its engine route, and the
  agent profiles (`nx codex install-agents`).
- **IDE compatibility**: The desktop-bundled binary and the portable package
  were exercised in disposable App Server profiles. Step 1 also passed in
  the normal Desktop UI. We verified Step 13 there in two sessions, peer
  mail in workspace-write mode and reviewer dispatch and collection in
  read-only mode. Check hook trust after upgrades (Open Question 2).
- **Incremental adoption**: The skills and MCP package remain usable with hooks
  disabled, under the conditions in Tool budget (Step 18; Alternative 1).
- **Secret/credential lifecycle**: The prompt path exports no credential and
  runs no command hook; the other hooks run `nx-hook` commands that mint a data
  token the way `nx` does (Session context and mail). The engine checks a tenant
  credential and a data credential, and tokens expire (268-research-17,
  268-research-22). Lapse recovery is decided and its data-credential case is not yet run
  (Open Question 1). Generation, storage
  and rotation are not addressed in the draft.
- **Memory management**: Not addressed in the draft, beyond keeping message
  bodies out of automatic context (Session context and mail).

### Proportionality

The draft has 22 Key Discoveries entries, several of them long. No
entry was trimmed when the draft was restructured for the gate. Trimming is a
later decision. The template sections this draft does not use are
omitted: Dependency Source Verification, Critical Assumptions, Existing
Infrastructure Audit, Decision Rationale, Prerequisites, Day 2 Operations and
New Dependencies.

## References

- [Packaging test](../../tests/test_codex_distribution.py) and the Codex
  launcher, since removed (find the deleting commit with
  `git log --diff-filter=D -- scripts/codex/codex_session.py`, then
  `git show <that commit>^:scripts/codex/codex_session.py`)
- [Plugin packaging](https://developers.openai.com/plugins/build/plugins),
  [Hooks](https://learn.chatgpt.com/docs/hooks),
  [Subagents](https://learn.chatgpt.com/docs/agent-configuration/subagents),
  [Codex App Server](https://learn.chatgpt.com/docs/app-server)
- Evidence: `evidence/rdr-268/prompt-hook-research.md`,
  `evidence/rdr-268/engine-mailbox-read.md`,
  `evidence/rdr-268/combined-hook-engine.md`,
  `evidence/rdr-268/native-reviewers.md`, `evidence/rdr-268/continuity.md`,
  `evidence/rdr-268/reviewer-profiles.md`, `evidence/rdr-268/outage.md`
- Nexus memory project `nexus_rdr`, records 268 and 268-research-1 to
  268-research-24; catalog note `research-rdr-268-codex-integration`.

## Close Record

Closed 2026-12-19 as Implemented, with named exceptions. Sam decided this on
2026-12-19 in the colophon session: bead the guard, close with exceptions. Each
exception is open, carried by the bead named, and does not block the close:

- nexus-e7rm4, the Codex Git guard. Gap 2 requires that repository safeguards
  still apply when Codex delegates work. The Codex package registers no Git
  guard (no `PreToolUse` hook), and under a full-access parent nothing stops
  primary writes or pushes (docs/mcp-hosts.md, Codex acceptance runs, Adapter).
  This part of Gap 2 is unmet. Update 2026-12-20: the package now registers a
  guard that denies a delegated agent's destructive Git commands. Sam accepted
  that its plain commits and pushes pass, as for a Claude subagent.
- nexus-o5x5r, push attribution when the shell has no Nexus session stamp.
  Blocked; the supported route is a design held for a decision. Update
  2026-12-20: decided and built (Open Questions); it takes effect with the next
  engine and client releases.
- nexus-u7020, eval on the Desktop app's own model.
- nexus-6n1kh, eval against the real Java engine.
- nexus-wifcx, the peer-messaging case with relayed consent.
- nexus-5movx, seat recovery across restarts, deferred by Sam until the engine
  supports guarded thread operations.

Not run, carried by no bead, and not among the six exceptions: a live run against
an engine older than v0.1.213; the data-credential rebind against a real engine; a
503 and the shared gateway hold; a real sleep; a managed credential through the
desktop reconnect path; cloud-engine latency. This close does not accept them. Sam
decides whether they become exceptions or beads.

Found and fixed before close: Codex truncated the selected mailbox skill before
its claim, reply and consent checks. Fixed under nexus-kw1qs (develop d72675c42c),
with follow-ups ea8d291017 and 903c029138.

## Revision History

| Date | Change |
| --- | --- |
| 2026-12-13 | Initial draft covering local Codex hooks, native agents, and prompt-time mail. |
| 2026-12-13 | Recorded the prompt-hook scope, portable packaging, trust, reconnect, compaction and timeout research. |
| 2026-12-13 | Recorded the engine owner check, stale tokens, binding changes after fetch and the point at which the engine authorizes a response. |
| 2026-12-13 | Connected the packaged prompt hook to the experimental read and recorded route recovery, rebind, expiry and retry behavior. |
| 2026-12-13 | Recorded native reviewer dispatch, the parent permission comparison and the independent review of the fixture. |
| 2026-12-13 | Recorded session continuity, mail left at the old address after a restart, the crash case, sends to an ended address, rebinding, interrupted prompts and the read window. |
| 2026-12-13 | Recorded full generated reviewer profiles, MCP authority, repository guards failing open, cold start, engine faults, retries and token lapse, and revised the design sections to match. |
| 2026-12-13 | Restructured into the RDR template for the gate; no change in findings or decisions. |
| 2026-12-14 | Gate round 1 fixes: gated blob `0de0164dc62a` to fixed blob `c8ba36e6f9a1`; fix check `nexus_rdr/268-fix-check-c8ba36e6f9a1`, PASS in all three dispatches; the source quotes for the fixes are in 268-research-23. |
| 2026-12-14 | Gate round 2 — PASSED (0 Critical, 6 Significant, 0 ship-blocker(s)); blob `c8ba36e6f9a1`; critique `nexus_rdr/268-gate-critique-2026-12-14-r2`. |
| 2026-12-15 | Amended to match reviewed code (status stays accepted): the server starts through the `nx-mcp-codex` console script and the launcher is gone; thread identity comes from `_meta.threadId` and `_meta.sessionId`; the lease is resumable and recovers at the next tool call; T1 is scoped per thread tree with a flag drain (JDR-001 amendment 2026-12-15); the sender-label condition on the receiver (nexus-didxm); dispatch through skills; the tool budget. Source: nexus-hxa24 fix rounds 1 to 6 and their reviews. |
| 2026-12-15 | Amended to match the reviewed hooks code (status stays accepted): Codex hooks registered in the package manifest; SessionStart loads the board entry within 1.5 s and the checkpoint is keyed by thread and generation; hook timeout 3 s because Codex timeouts are whole seconds; the adapter passes the real parser and turns `ask` into a deny; the trust check recomputes Codex's hashes and never starts `codex app-server`; the `compact` source and the Stop continuation are verified live. Source: nexus-c6t9v.2.4, .2.5, .2.11, .2.12 and their review. |
| 2026-12-15 | Amended to match reviewed code (status stays accepted): agent profiles are built and installed in the user layer by default (`--project` for one project; `nx upgrade` refreshes both), dispatch passes `agent_type` and `reasoning_effort` with a role-skill fallback, the reviewer rule is advisory and derived from tool annotations, `review-brief`, `review-check` and `review-collect` scope and collect the two reviewers, and a loopback test and one live run exercise the dispatch. Source: nexus-c6t9v.2.6, .2.7 and .2.18 and their review round. |
| 2026-12-15 | Amended after the review of that round (status stays accepted): the advisory route carries its decision date and bead (2026-12-14, nexus-c6t9v.2.2) and its revisit condition; the approval policy's reach over the parent is marked inferred; a read-only parent filters filesystem writes only; live attribution of a child Nexus write is marked owed; the live dispatch is recorded as 268-research-24; the stateless `nx codex review-collect`, DELETED pins and conditional `reasoning_effort` are described in the sections above. Source: nexus-c6t9v.2.6, .2.7 and .2.18, round 3. |
| 2026-12-15 | Amended after the merge review (status stays accepted): the shipped route and its probe-and-notice behaviour are described, Open Questions 4 and 9 are closed with Sam's 2026-12-14 decisions (nexus-c6t9v.1.1, nexus-c6t9v.1.3), Open Question 5 is decided with 8, engine-service v0.1.213 is named as the floor, and the text says that conexus 8.9.0 carries the package and the release after it adds the hooks, `mailbox_peek` and the profiles; the lapsed-identity claim is marked inferred, not run, with the Step 17 run owed. Owed live runs stay marked owed. Source: nexus-c6t9v.1.8, .1.9. |
| 2026-12-15 | Amended to match the reviewed mailbox_peek code (status stays accepted): the prompt hook's read is 1.5 s with the probe included under a declared 3 s timeout (Sam approved 3 s on 2026-12-15), with a breaker after three consecutive failures that skips the engine for 60 s, so Open Question 8 is closed and the text no longer says the design has no breaker or that the bounded read was not run; the 2.5 s is named the design budget. Source: nexus-c6t9v.1.2 and .1.9, dd31f48a18, 88524654ea, 5bad8024ab. |
| 2026-12-15 | Wording changed in commit b95efe435f (the Gap 1 hooks sentence in 40a29d64b7) and recorded at close. Gap 1 now covers resumed, cleared, forked and compacted threads: the SessionStart and compaction hooks load their threads-board entry (Step 7). A new thread has no identity yet and gets Codex guidance only. Project instructions come from Codex's own `AGENTS.md` load, which no hook repeats. This narrows the accepted Gap 1 scope, which read "a fresh or resumed Codex thread needs ... threads-board entry". Gap 2's own paragraph is unchanged; its Context impact sentence was reflowed in the same commit. The decision to build Step 7 is unchanged. |
| 2026-12-18 | Amended to record decided Open Questions (status stays accepted): Open Question 1 (rebind in process, Sam 2026-12-14, nexus-c6t9v.3.1), 2 (identity source, trust path and the 0.177.4 floor, Sam 2026-12-15, nexus-c6t9v.2.1 and .1.4) and 3 (rebind the thread's identity, Sam 2026-12-14, nexus-c6t9v.2.3, with the two-process case left undecided); Alternatives 5 and 6 compare claim and acknowledgment at the hook and a named seat per thread with the chosen routes; the never-ready server cites `outage.md:237-241`; the `SubagentStart` claim is dropped, since the package registers no such hook; a new undecided Open Question records the Codex push attribution (nexus-o5x5r). Source: nexus-c6t9v.4 and the beads cited in each place. |
| 2026-12-18 | Amended to match reviewed code (status stays accepted): the Lease glossary entry says a 403 `identity_token_required` on refresh stops refreshing only for a Claude-owned lease, and that a Codex process-owned lease starts the same identity again in the same tick; Open Question 1 records the lapse recovery as built and run, and the peek's 401 or 403 `identity_token_required` as the mark that makes the next prompt rebind. Source: nexus-c6t9v.2.21 and its tests. |
| 2026-12-18 | Amended to match reviewed code (status stays accepted): `nx codex review-collect` fails closed (the collector hold, nexus-c6t9v.2.10: a verdict whose check never finished is held) and now requires `--revision` and the exact `TARGET_OK worktree=<path> head=<revision> pins=<n>` line (the review round after it; a bare marker, a marked-up one and one for another revision hold); the remedy is a new reviewer for the unchecked child only; the child starts its final message with the check line; the limit that the collector trusts its children's output (advisory beyond a stale or wrong-target check) is recorded under Step 18. |
| 2026-12-18 | Amended to match the reviewed mailbox_peek fix (status stays accepted): Step 4 says a call that passes an argument is refused before any read, and that a model's own call moves the hook's cursor (nexus-c6t9v.1.19). |
| 2026-12-18 | Amended to match reviewed code (status stays accepted): the advisory reviewer rule names the routes where a stray write is attributable (a `memory_put` row and a `mailbox_send` or `tuple_out` sender carry the child thread's identity; a `store_put` row, a default-scope `scratch` write and an `nx` command do not; the Codex-layer test checks the token a child's `memory_put` sends, and the row and sender stamps rest on the engine's own code), the parent stores each reviewer's gate record as itself, and builds one from the verdict when a reviewer returns none, the parent-facing skills no longer credit the reviewer with a write, and the `mcp__nexus_catalog__` name form is marked inferred (nexus-c6t9v.2.18). |
| 2026-12-18 | Amended to match reviewed code (status stays accepted): Step 8 is built (nexus-c6t9v.2.16). Replies, the subscription and `mailbox_peek` follow the active identity after a rebind or a new address. The two-process case is decided by the RDR-268 lead: option C, the live holder keeps the identity and a second process waits with a notice naming the holder pid, over A (newest takes over, an RDR-253 fence change, held for Sam) and B (pin the split). A thread let go for the cap returns to its own identity. Step 6 records the held notice as an extension of Open Question 9. A same-host holder whose process lives is never taken over, after an eviction (a release needs an engine change) and for a holder whose renewals stopped; the bound is open with Sam (board ask `rdr268-held-thread`). |
| 2026-12-18 | Amended to match reviewed code (status stays accepted): eviction releases the thread's identity (Sam chose option 2 on board ask `rdr268-held-thread`) from a background worker that retries a transient failure while the lease keeps renewing; a returning thread cancels it. The engine accepts `release` of an ephemeral identity from the data or tenant credential only when the request names the holder's own process, the data credential also with the identity's live token; this widens the data credential's scope in RDR-253 (closed), and the forgery and resume exposure is stated. Seat release and the RDR-253 verdict rules are unchanged. The bound narrows to a holder whose renewals stopped while its pid lives: a release refused for good (an older engine, a promoted seat) or a stalled process. |
| 2026-12-18 | Amended to match reviewed code (status stays accepted): Open Question 1 recovery (nexus-c6t9v.3.10). The prompt that meets an engine-only token refusal marks the lease, starts the thread's identity again and, for the same identity with a new token, reads once more in the read's worker, so it delivers the waiting mail when its deadline holds and otherwise shows the notice as before. The fit is evidenced by the fake engine at 1.5 s, the real local engine at 10 s and one real-engine row at 1.5 s (0.01 s and 0.06 s in two runs, both delivered without the notice); a cloud engine is expected to miss often, and the Step 17 run records it. A 401 that survives the data-credential re-mint marks the lease (mark only), and a backward wall-clock step owes a process-owned lease a refresh. Residuals named: a deadline miss (and its worker holding the ensure and tick locks), the 5 s back-off, a 401 not about the identity token, and the 404/409 fallback that binds a new identity. |
| 2026-12-19 | Phase 2 closed. Steps 12, 17 and 18 link the child mail, sandbox, adapted guard and hooks-off runs. The graphical read-only parent is a separate Step 13 check. |
| 2026-12-19 | The reviewer part of Step 13 passed in a read-only Desktop project. Step 18 records the filesystem denial separately from the advisory Nexus rule. |
| 2026-12-19 | Step 8's live-holder bound (a holder whose pid lives while its renewals stopped keeps the thread until it exits) is accepted by Sam as a recorded limit (board ask `rdr268-live-holder-bound`, "2. accept"); no code change. |
| 2026-12-19 | Closed as Implemented, with named exceptions (see Close Record). The sentences that said the Step 17 lapsed-lease run, the Step 2 measurements and the cold start and guard runs were owed now cite the closed beads that record them (nexus-c6t9v.3.10, .1.6, .1.18, .3.11). The Codex Git guard (nexus-e7rm4) is the unmet part of Gap 2. |
| 2026-12-20 | Amended after the close (status stays closed): the Codex Git guard is built and denies a delegated agent's destructive Git commands only (Sam, nexus-e7rm4), so Gap 2, Agents and enforcement, Consequences, Step 17 and the Close Record say so; the push-attribution question is decided (Sam, nexus-o5x5r), not built. |
| 2026-12-20 | Amended after the close (status stays closed): push attribution is built (nexus-o5x5r), so the Open Questions entry and the Close Record say what was built and what the recorded run did not cover. |
| 2026-12-24 | Amended after the close (status stays closed): the prompt's mail check never creates an identity (nexus-fban1). A thread gets one on its first nexus tool call, so a thread that has only taken prompts cannot be mailed (Session context and mail, Step 6, Idle delivery, Consequences). The review round added: the heartbeat creates nothing after a peek finds nothing, and threads with no identity take no cache slot (Session context and mail); the Minimum Viable Validation and its Test Plan scenario start from a thread that has made one nexus tool call. `docs/mcp-hosts.md` (the `mailbox_peek` contract), `docs/codex.md` (Identity and mail) and the Codex skill guidance say the same. |
| 2026-12-25 | Amended after the close (status stays closed): retention removes a released or lapsed ephemeral identity after 30 days (Sam's rulings of 2026-12-24 and 2026-12-25, nexus-fban1; RDR-253 history), so Session context and mail, Risks, Step 8 and Open Question 1 say that a thread's identity, address and queued mail are kept for 30 days and not for good. |
| 2026-12-27 | Amended after the close (status stays closed): the Lease glossary entry says a Claude-owned lease whose token is refused binds its identity again itself, instead of waiting for a SessionStart hook (nexus-m1e8q; RDR-253 history). |
