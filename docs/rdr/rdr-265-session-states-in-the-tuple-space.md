---
title: "Session states in the tuple space: the tmux state hook posts each session's state and the board panel reads it"
id: RDR-265
type: Feature
status: draft
priority: medium
author: Hal Hildebrand
reviewed-by: self
created: 2026-12-06
related_issues: [nexus-kp0xx]
---

# RDR-265: Session states in the tuple space

> Revise during planning; lock at implementation.
> If wrong, abandon code and iterate RDR.
> Prose: see REGISTER.md beside this template. Write for a smart reader who
> may not know the jargon; define terms on first use; simplified, never
> simplistic.

## Problem Statement

Sam runs several Claude Code sessions at once, each in its own tmux pane (a
terminal multiplexer pane). A small status dot on each pane shows what that
session is doing: working, waiting on Sam, held on background work, or
blocked on a question that needs Sam. The state is computed by one script,
`scripts/claude-tmux-state`, which Claude Code hooks call on each turn.

A lab panel on chas, the "midnite" panel (labrun-916r), shows the same
signals for the sessions board, so Sam sees from one place which sessions
wait on him. The panel needs those states from the engine. Today the states
exist only as tmux pane options on Sam's laptop, so the panel cannot read
them. Labrun's design (T2 `labrun/midnite-session-states-design-2026-12-06`)
asks for the states to go into the engine's tuple space (the shared message
store, RDR-205), where a reader on chas can read them with the `board-read`
token (nexus-kp0xx). Sam chose this path on 2026-12-06: "there's a hook",
and "Hook writes the tuplespace".

The request has four parts: the hook posts each state change, the engine
keeps the newest state of each session, the reader reads and waits on those
rows, and a session's row clears when the session ends.

### Enumerated gaps to close

#### Gap 1: The session states exist only on the laptop

The five states (`needs`, `waiting`, `held`, `working`, `clear`) are tmux
pane options set by `scripts/claude-tmux-state` (265-research-1). A panel on
chas has no way to read them, and the laptop's tmux server is not reachable
from chas. The engine is the one place both hosts can reach, so the states
have to reach it.

#### Gap 2: A post must not slow the session it reports

The hook runs on every tool call, not only on a state change: its `bg` event
fires on each `PostToolUse`. A post on every call would flood the engine, and
a post that waits would hold the prompt. The one hook that already calls the
engine, `conexus/hooks/scripts/mailbox_drain.py`, caps each HTTP call at 2 s
and its whole prompt at 6 s, against a 10 s harness kill (265-research-10). A
state post gets its own bound: the post runs detached, the hook returns at
once, and the child's nx call is capped at 5 s. A failed post must cost the
session nothing.

#### Gap 3: The board's log is the wrong shape for a current state

The interim option is the existing append-only `board/<topic>` template:
one row per post, 500 live rows per topic, 7 days retention
(`service/src/main/resources/tuples/templates/board.yaml`). A row per state
change fills 500 rows quickly. Past the cap the engine refuses every write
to the topic, so the newest states would be the ones dropped. The reader
would also need to sort and keep only the newest row of each session. What
the panel needs is one current row per session, which an engine replace
gives directly (265-research-6, 265-research-7). A replace of a live row does
not move that row past a wait's cursor, because it leaves `created_at` alone
(265-research-24); the wait's since filter reads `created_at` and `id`
(`TupleRepository.java:1382`).

#### Gap 4: The board-read token cannot read or wait on session rows

The `board-read` scope admits only three GET routes on the memory handler,
for the `threads` and `asks` projects (265-research-8). A reader that waits
for session changes needs `rd` and `wait` on one new subspace and nothing
else. No such admission exists.

#### Gap 5: The `seen` flag changes without any hook event

The pane's `seen` flag (Sam has looked at a waiting pane) is set by a tmux
focus hook in `~/.tmux.conf`, not by the state script. The script header says
so (265-research-4). A post that fires only on a state change therefore does
not carry the step from waiting-unseen to waiting-seen. That step is one of
the panel's two amber dots. Phase 1 shows waiting without the split; Phase 2
closes the gap through the focus hook (see "seen is Phase 2").

## Relationship to Prior RDRs

Searched the RDR index for: tuple, board, session, state, notice, heartbeat,
replace, board-read, tmux. The nearest rules are RDR-205 (the tuple space)
and RDR-211 (the board templates).

| Prior RDR | Relationship | What it means for this one |
| --- | --- | --- |
| RDR-205 (closed), Linda tuple space over Postgres | Origin of the rule this RDR meets | It shipped the tuple space with named consumers only, and said a consumer not named there "needs its own RDR". This RDR is that RDR for one consumer, the midnite panel. It adds one literal template and one admission rule, and no new tuple semantics. |
| RDR-211 (closed), board, queue and lock templates | Precedent and the rejected interim | It created `board/<topic>`, which labrun offered as the stopgap. This RDR does not use it: each post adds a row, so a busy topic reaches its cap, and the reader must dedupe (Alternative 1). |
| RDR-220 (closed), CI status to the tuple space | Precedent | Its `board/ci/<topic>` template and its token confined to one template show the shape this RDR uses for a write path that only a narrow token may reach (265-research-9). |
| RDR-264 (accepted 2026-12-06; on branch `docs/rdr-board-notices`, not yet on develop when this was written), board write notices | Shares the board-read widening | RDR-264 widens the `board-read` admission to `rd` and `wait` on two notice subspaces. This RDR adds a third subspace to the same rule. Both must use one admission table, or one RDR will overwrite the other's rule (Risks). RDR-264 posts notices on memory writes. This RDR posts nothing from the engine. |
| RDR-209 (closed), heat-based graduation | Constraint | Memory reads and writes carry heat. Session states are not memory, so this RDR keeps them out of the memory tier and its heat accounting (Alternative 2). |
| nexus-kp0xx (bead, closed; on develop as engine commit `1de72d4a2d`) | Prerequisite | It adds the `board-read` scope this RDR widens. Its `BoardReadGuard` and the check in `AuthFilter` are the place the new rule goes. |

## Context

### Background

A session's state is one of five values. The state script computes them
from the hook events that Claude Code fires (265-research-1):

- `working`: the session has the turn. Set by `UserPromptSubmit` and by any
  tool call (`PostToolUse`).
- `waiting`: the turn ended and the session waits on Sam. Set by `Stop`.
- `held`: the turn ended while background work is still running (a
  background shell or agent). Set by `Stop` when jobs are outstanding.
- `needs`: a blocking question or a permission prompt waits on Sam. Set by
  `Notification`, or by hand with `claude-tmux-state need`.
- `clear`: the session ended and the state is forgotten. Set by `SessionEnd`.

Two more facts appear on the tmux pane but are not hook states. `seen` says
Sam has looked at a `waiting` pane (Gap 5). `dead` says the pane no longer
runs Claude. The labrun design also shows a `dead` state. The state script
does not compute it. Its source is the tmux configuration, which was not
read for this RDR.

The panel's row shows the dot, the session name, the time in that state and
the main thread title from the sessions board. Labrun drops the waiting-on
tag and the live-only session set matches tmux (labrun design, T2).

### Technical Environment

- The state script is a POSIX shell script of 243 lines. It writes tmux pane
  options (`@cc_state`, `@cc_since`, `@cc_seen`, `@cc_bg`, `@cc_jobs`,
  `@cc_cmd`) and an OSC 7501 terminal report. It makes no network call
  (265-research-2).
- The script compares the new state with the stored one at two sites: the bg
  branch (line 133) and the final block (line 215). The agentdone branch sets
  waiting without a comparison, and the no-tmux branch has no pane option
  (265-research-3, 265-research-34). The since time resets only when the state
  changes.
- The engine is Java, with Postgres. Tuple templates are YAML files loaded by
  name from an explicit list in `TemplateRegistry` (265-research-5).
- A session's name is the `name` field of `<claude config>/sessions/<pid>.json`,
  which `src/nexus/identity/holder.py` reads (265-research-11). Its identity is
  a server-side binding, not a field of that file.
- Hooks reach the engine through a data-token lease in the config directory
  (265-research-10).

## Research Findings

### Investigation

Each finding is a T2 research entry in project `nexus_rdr`, titles
`265-research-1` to `265-research-34`. Numbers below match those titles.
Entries 15 to 21 are the spike and the consumer review (items 15 to 21);
entries 22 to 34 are items 22 to 34 below.

1. States and their hook events (verified, source search). See Background.
2. The script posts nothing to the engine (verified). Its writes are tmux
   options and one terminal report, and it exits 0 on every branch. `hold`
   and `need` never read stdin; hooks get a closed stdin.
3. The script compares states before writing, at two sites (verified; see 34).
4. `seen` changes without a hook event (documented, not read). The script
   header names the tmux focus hook in `~/.tmux.conf` as the setter. We
   recorded the entry as `verified`, but the focus hook itself was not read,
   so the honest class is `documented`. The entry stays as written and this
   text carries the right class.
5. `TemplateRegistry` loads only the templates in its explicit list
   (`TemplateRegistry.java`, lines 96 to 101). A new template joins that list
   (verified).
6. `mode=replace` is allowed only on a template whose `id_from` is
   `keys+nonce` and which is not `lock: true` (`requireReplaceable`,
   `TupleRepository.java` lines 921 to 933). The caller's nonce names the row.
   A fixed nonce per session gives one live row per session (verified).
7. `max_live_rows` counts the live rows of one subspace. A row is live when it
   is unconsumed and unexpired (`enforceMaxLiveRows`, lines 776 to 791). With
   one row per session, the cap bounds the number of sessions, not the post
   rate (verified).
8. `BoardReadGuard` admits only GET on three memory routes, for two projects.
   `AuthFilter` runs it before `TupleHandler`, so every tuple route is refused
   to a `board-read` token today (verified).
9. The `board-ci` token is confined twice: `AuthFilter` admits only
   `POST /v1/tuples/out`, and `TupleHandler` refuses any template but
   `board/ci/<topic>` (verified). This is the precedent for a token that writes
   one template.
10. The one hook that calls the engine, `mailbox_drain.py`, caps each call at
    2.0 s and the whole prompt at 6.0 s, against the harness's 10 s kill
    (verified).
11. Session name from `<claude config>/sessions/<pid>.json` (verified; see
    Technical Environment).
12. Where the state hook is registered (assumed, not read). The header says
    Claude Code hooks call it. Grep of `conexus/hooks` and `.claude` finds no
    reference, so the registration is presumably in the user's
    `~/.claude/settings.json`. A plugin hook would reach every user, so this
    RDR must not depend on that registration living in the plugin.
13. A detached background post from the hook (assumed, spike). Superseded by
    item 15: the spike ran and closed the survival question on macOS. How long
    the spawn takes was not recorded, so Phase 2 Step 4 measures it.
14. A literal template name wins over a parameterised one (verified).
    `resolveIn` (`TemplateRegistry.java`, around lines 216 to 226) matches
    exact segments first, so `session/state` does not collide with
    `board/<topic>` or `mailbox/<address>`.
15. The detach method (verified, spike, macOS). A child started with
    `nohup ... &` dies when the hook's process group is killed. A child that
    calls `POSIX::setsid` and then `exec`s survives. The spike used that exact
    perl form (265-research-15). The spike did not run on Linux.
16. `max_live_rows` is per tenant (verified, source). The count filters on
    tenant and subspace (`enforceMaxLiveRows`), so 500 bounds one tenant's live
    session rows.
17. `~/.tmux.conf` already sets `@cc_seen` in a `pane-focus-in` hook at line
    110 (verified). The seen post needs one added call from that hook.
18. macOS has no `setsid` command (verified; `command -v setsid` exits 1). A
    bare `setsid` would fail silently.
19. No `pane-died` hook exists in `~/.tmux.conf` (verified), so no dead-pane
    clear is posted today. `scripts/claude-restart-sessions` exists and is the
    Phase 2 candidate.
20. The threads entry is titled with the session name (documented, CLAUDE.md,
    Cross-session board). The reader joins on that title.
21. The labrun_79e consumer answers (documented, labrun_79e mail 2026-12-06):
    48-hour retention, stale rows flagged past 12 hours, identity optional,
    seen in Phase 2 with Sam's go, detached post with a 5 s bound, and a
    per-tenant cap read in one `rd`.
22. Sam confirmed 48-hour retention from the last post (documented,
    265-research-22). Closes Open Question 4.
23. Sam gave the go for the focus hook to post `seen` (documented,
    265-research-23). Closes Open Question 3.
24. A replace of a live row leaves `created_at` and `expires_at` unchanged
    (verified, source search, lines in the entry). The `outReplace` javadoc
    says the same. Assumption A3 is refuted.
25. `outReplace` signals parked waits after commit (verified,
    `TupleRepository.java:916`).
26. One read returns at most `NX_TUPLE_READ_MAX` rows, default 300
    (verified, `TupleRepository.java:95-96`).
27. RDR-264's board-read admission: `/wait` only over its two notice
    subspaces, every spec, and a two-call park cap (documented, RDR-264 file
    lines 691-712 and 1042-1052).
28. The announce-path claim orders rows by `created_at` asc, `id` asc
    (verified, `TupleRepository.java:1457`); `aspects.yaml:68` re-enqueues
    with `out mode=replace`. That the aspect queue's order depends on
    `created_at` surviving a replace is inferred, not read.
29. The `nx tuple out` CLI has no `mode` option (verified,
    `src/nexus/commands/tuple_cmd.py:75-102`). Replace is an HTTP field,
    `mode`, read at `TupleHandler.java:326-328`.
30. Stats reads: `GET /v1/tuples/subspace_stats` (`TupleHandler.java:236`)
    and the `tuple_stats` command (`tuple_cmd.py:950`, takes a subspace)
    (verified).
31. A session's registry name is `str | None` (`src/nexus/identity/holder.py:167`),
    and a blank key value is refused (`TupleShapeValidator.java:122`). The
    HTTP status of that refusal was not read (verified).
32. `mailbox_drain.py` imports only stdlib modules (lines 82-101) and also
    five sibling helper modules (lines 113-120); its call timeout is 2.0 s
    (line 129) (verified).
33. `TemplateDocLintTest` checks the templates directory against
    `TemplateRegistry.RESOURCE_TEMPLATE_PATHS` (`TemplateDocLintTest.java:116-149`)
    (verified).
34. `scripts/claude-tmux-state` writes `@cc_state` at lines 134, 169 and 212,
    and clears it at 233. The no-tmux branch (63-87) has no pane option, and
    a mid-turn `hold` or `need` sets only `@cc_bg` (verified).

### Key Discoveries

The engine has most of the operation the design needs: a replace on a
`keys+nonce` template rewrites the live row of one session in place, adds
nothing to the cap, and signals parked waits after commit (265-research-6, -7,
-25). It does not restart the row's clock: a replace of a live row leaves
`created_at` and `expires_at` unchanged (265-research-24), so a waiting reader
does not see the row, and retention runs from the first post. The board-ci
token already shows how a token can be confined to one template
(265-research-9). The gap is therefore a template, an admission rule and a
hook, plus the timestamp question above.

The `seen` flag cannot be posted from the state script alone (265-research-4).
That is a Sam decision about `~/.tmux.conf`, which is his configuration, not
the repository's.

### Critical Assumptions

- A1 (closed for macOS by 265-research-15): a post started in its own session
  (perl `POSIX::setsid`, then `exec`) survives the hook's group kill. A
  `nohup ... &` child does not. The hook uses the setsid form. The spike
  simulated a group kill; how the harness kills a hook was not read. The
  return time of the hook is not yet measured, and Phase 2 Step 4 measures it.
  Not tested on Linux. If the setsid form fails on a host, the post moves to a long-lived
  helper process, which this RDR does not design.
- A2: The state hook is registered in the user's settings, not in the plugin
  (assumed; 265-research-12). If it is in the plugin, every user gets the post.
  The post then needs the nexus data token, and a user without one must skip it
  silently.
- A3 (refuted by 265-research-24 and -25): a replace of a live row does not
  restart `created_at` or `expires_at`. The `outReplace` javadoc says so for
  available and claimed rows (`TupleRepository.java:883-892`), and the live arm
  sets only body, dims and sender (1080-1089). A `wait` whose cursor is past
  the row's old `created_at` does not return the row. The design changes this.
- A4: The laptop reaches the engine with its data token when the panel
  reads (assumed; labrun's laptop feed uses the same path).
- A5: Session names fit a key value without a grammar check (inferred). The
  address grammar applies to a `<param>` segment (265-research-14), not to a
  key, and the session name is a key here.
- A6: The reader can join a row to its thread on the session name, which is
  the threads entry's title (documented, 265-research-20). An identity is not
  needed on the row.

## Proposed Solution

### Approach

Every Claude session posts its own current state to one subspace,
`session/state`. The subspace holds one live row per session, written with a
replace. The engine's replace rewrites the row in place. A row that is not
rewritten expires 48 hours after its last post. The `board-read` token reads
and waits on that one subspace, and on nothing else.

Terms: a *subspace* is a named lane of the tuple space. A *template* is the
YAML that fixes a subspace's keys, dimensions, retention and cap. A *replace*
is a write that rewrites the row a caller's key and nonce name, instead of
adding a new row. A *live row* is one that has not been consumed or expired.

### Technical Design

#### The template

A new literal template, `service/src/main/resources/tuples/templates/session-state.yaml`,
named in the `TemplateRegistry` load list (265-research-5):

```text
name: session/state
keys:            session              (the session name)
dimensions:      none required
id_from:         keys+nonce           (nonce fixed to "state": one row per session)
take:            enabled: false       (read-only; no reader claims a row)
retention_seconds: 172800             (48 h, from the last post)
max_body_bytes:  1024
max_live_rows:   500                  (per tenant: live session rows, not posts)
doc:             summary, writers (the session hook), readers (board-read panel), fields
```

The body is the labrun shape, one JSON object:

```text
{"session": "<name>", "state": "<needs|waiting|held|working|clear>",
 "seen": <true|false>, "since": "<UTC instant>"}
```

`identity` is optional. The hook does not look it up on a change. The reader
joins a row to the session's threads entry on the session name, which is the
entry's title (265-research-20). A body may carry an `identity` field if a
writer has one, and the reader ignores it. `seen` is posted from Phase 2 on
(see "seen is Phase 2"); Phase 1 bodies may omit it or send `false`.

Illustrative; the YAML is the authority. The subspace is a literal name, so
it is looked up before any parameterised template (265-research-14).

#### The write

The hook posts only when the state differs from what the script last wrote.
From Phase 2 it also posts when `seen` differs. It reuses the comparison the
script already makes (265-research-3). The post is a `mode=replace` write,
never a plain `out`. A plain `out` with a changed body under a used nonce is
refused, because the nonce names the row (265-research-6).

The hook runs on every tool call (`bg` fires on each `PostToolUse`), so the
post must not hold the hook. The hook starts the post detached in its own
session and returns at once. The detach call is

```text
perl -MPOSIX -e 'POSIX::setsid(); exec @ARGV' nx ...
```

Perl ships with macOS. The spike showed that a child started with `nohup ... &`
dies when the hook's process group is killed, and a child that calls
`POSIX::setsid` and then `exec`s survives (265-research-15). macOS has no
`setsid` command (265-research-18), so a bare `setsid` would fail silently and
post nothing. Python's `os.setsid` is the named fallback. The hook never uses
`nohup ... &`.

The detached post carries its own timeout: its `nx` call is bounded to 5 s.
The post carries the session's data token from the config directory's lease,
as `mailbox_drain.py` does (265-research-10). Any failure is silent and exits
0, as the script's header requires. The 5 s bound applies to the detached
child only. The hook's own path has no network call.

The session's name comes from the registry file for the Claude pid, which the
hook finds from its parent process (265-research-11). The hook does no
identity lookup on a change. The identity is optional in the body (see "The
template" above).

#### Retention is 48 hours from the last post

`expires_at` restarts on a replace only for a consumed, expired or dead row
(265-research-24). A replace of a live row leaves it, so the 48 hours run from
the first post, not the last. The design changes this. The window is 48 hours
(`retention_seconds: 172800`), not the 12 hours of the first draft.
The reason: a session that waits on Sam overnight fires no hook, so it cannot
refresh its row, and it is the row the panel most needs. A 12-hour window
would drop it in the morning. Labrun's design said "12 h past since". This
RDR does not implement that wording, because the hook posts only on a change
and a row cannot be kept alive without a heartbeat. labrun_79e chose the
48-hour window from the last post (265-research-21).

The reader shows a row whose `since` is older than 12 hours faded, with its
age. A row past retention is gone.

#### Clear is a value, not a delete

A `SessionEnd` posts `state: clear`. This covers the normal exit. The reader
drops a `clear` row. No row is deleted, because the template's `take` is
disabled and the design read no delete route for such a template (inferred,
not read). The `clear` row expires with the rest.

#### Dead sessions

The hook cannot post a pane that has died, because the hook does not run. A
session that dies without a `SessionEnd` keeps its last row until retention
expires, up to 48 hours. In Phase 1 the reader shows that row faded past
12 hours, with its age (labrun_79e). Phase 2, not required: a dead-pane clear.
`scripts/claude-restart-sessions` (or a tmux `pane-died` hook, none exists
today, 265-research-19) would post `clear` for a pane that no longer runs
Claude.

#### seen is Phase 2

Phase 1 posts `state` only, and the panel shows `waiting` without the seen
split (Gap 5). Phase 2 adds the seen post. `~/.tmux.conf` already sets
`@cc_seen` in a `pane-focus-in` hook (line 110, 265-research-17). That hook
calls `claude-tmux-state` with a seen event, which re-posts the row with
`seen` set, so the panel's amber dots match tmux's marker. `~/.tmux.conf` is
Sam's configuration; he gave the go on 2026-12-06 (265-research-23).

#### The cap path

A post refused by `max_live_rows` is dropped and logged. The next change of
that session rewrites its row, so one refused post costs at most one stale
state, not a lost history. This is why no reconcile notice is needed, unlike
RDR-264: each row carries the whole current state.

#### Read admission

The `board-read` rule adds exactly one admission: `rd` and `wait` on the
subspace `session/state`, with no key pattern (the panel reads all sessions),
and a `wait` without `announce` (announce writes delivery rows, which a
read-only token must not do). `BoardReadGuard` admits only GET on the memory
routes (265-research-8), so `AuthFilter` cannot judge a POST body. `TupleHandler`
must check the subspace in the body, as RDR-264 splits it (265-research-27). RDR-264 needs the same two
routes on two other subspaces, so the two RDRs share one table of admitted
subspaces (Risks).

#### Writes from the hook are not refused

Unlike RDR-264's notices, `session/state` accepts writes from any tenant
token. The hook writes with the user's own token, and the template's readers
trust the row only as far as the tenant. A forged state can mislead a panel,
and nothing else. The template's doc says "written by the session hook" and
does not say "the engine alone".

### Existing Infrastructure Audit

| Piece | Status | Source |
| --- | --- | --- |
| State computation | Exists | `scripts/claude-tmux-state` |
| Turn-change comparison | Exists at two sites | script, `bg` branch (line 133) and final block (line 215) (265-research-3, -34) |
| Replace on `keys+nonce` | Exists; a live row keeps `created_at` and `expires_at` | `TupleRepository.outReplace`, `writeReplace` (265-research-6, -24) |
| Literal template resolution | Exists | `TemplateRegistry.resolveIn` (265-research-14) |
| Board-read widening | Missing | `BoardReadGuard`, `AuthFilter` (265-research-8) |
| Detached hook post | Missing; detach form verified on macOS | Spike (265-research-15); `perl POSIX::setsid` (265-research-18) |
| Session name | Exists | `holder.py` registry fields (265-research-11); identity optional, not looked up |
| `seen` post | Missing; Phase 2; Sam's go given 2026-12-06 (265-research-23) | Gap 5 (265-research-4), focus hook (265-research-17) |
| Dead-pane clear | Missing; Phase 2, not required | `claude-restart-sessions` candidate (265-research-19) |

### Decision Rationale

A replace on a per-session row is the smallest design that gives the panel
what it reads: one current row per session, a live-only set, and a cap that
counts sessions. It reuses a path the engine already has. The template is
literal, so it cannot collide with the board's templates. The read admission
is one more row in the admission table, which is where kp0xx put the rule for
the memory routes.

## Alternatives Considered

### Alternative 1: Append-only `board/<topic>` with a reader-side latest

This is the stopgap labrun already accepted. Each change is a new row, and
the reader keeps the newest row of each session.

Rejected for the long run. Each change adds a row, so the 500 live rows of a
topic fill on a busy day, and past the cap every write to that topic is
refused. The reader must dedupe on every read. Retention is 7 days, so rows
for ended sessions stay visible for days. The topic is writable by any session
of the tenant, so a row's `from` is a claim, not a fact. It stays the stopgap
until this RDR's Phase 1 lands. Labrun's own design names it as one
(T2 labrun design).

### Alternative 2: A memory-backed session row, with RDR-264-style notices

Store each session's state as a memory row in a `sessions` project, and post
notices of its writes.

Rejected. Memory is the record tier: rows carry heat, access tracking,
quarantine and full-text search (RDR-209, RDR-207). A state change is not a
record, and a row per change would churn that tier. RDR-264's notices cover
memory writes to two projects, and a third project would widen that design
without need.

### Alternative 3: Engine-derived state, no hook

The engine could derive some states from data it already holds. An open ask
gives `needs`. A background work row could give `held`.

Rejected. The engine sees asks and work rows, but not whether a turn is
running (`working`), whether a pane has focus (`seen`), or whether a Claude
process is alive (`dead`). The engine cannot see the tmux pane, so it cannot
derive those states. A hook is the only source with all of them.

## Trade-offs

### Consequences

- The panel reads the engine, not the laptop. A laptop that sleeps posts
  nothing. Its rows fade after 12 hours and drop after 48.
- One row per session makes the cap a session count, per tenant. 500 live
  sessions is far above a laptop's concurrent sessions. The reader assumes a
  few dozen rows and reads them in one `rd`. One `rd` returns at most 300 rows
  (265-research-26), so a cap of 500 cannot be read in one call. The session
  count is an estimate, not a measurement.
- The `board-read` admission table gains a third entry. It is one more place
  a wrong rule can admit too much, so the admission tests cover it.
- A post costs the hook one detached process spawn per change. Phase 2 Step 4
  measures the hook's return time.

### Risks and Mitigations

- **Detached post fails under the harness kill (A1).** Closed on macOS by the
  spike (265-research-15): the setsid form survives. Phase 2 Step 4 checks the
  return time. Linux is untested. Fallback: a long-lived helper, not designed
  here.
- **Two RDRs overwrite one admission rule.** RDR-264 and this RDR both edit
  `BoardReadGuard` and the `AuthFilter` check. Mitigation: one shared table of
  admitted subspaces, and whichever RDR lands second adds its rows to it.
  Phase 1 Step 3 names the table.
- **A dead session lingers up to 48 hours.** Mitigation: the reader fades a
  row past 12 hours and shows its age. A dead-pane clear is Phase 2.
- **A wait longer than 48 hours drops off with no marker.** A row that expires
  while its session still waits is gone, and the reader cannot tell it from an
  ended session. Mitigation: the panel shows `since` on every row, and the
  48-hour window covers an overnight wait. That is the one case the window
  does not cover.
- **`seen` is missing from the panel in Phase 1.** Mitigation: Phase 1 shows
  waiting without the seen split. Phase 2 adds the focus-hook post. Sam
  gave the go (265-research-23).

### Failure Modes

- **Engine unreachable**: the detached post fails silently. The pane keeps its
  tmux state, and the panel shows the last row, then ages it out.
- **Cap reached**: a post is refused and logged. The next change repairs the row.
- **Token absent**: the post is skipped silently, as the mailbox hook does.
- **Hook killed mid-post**: the row keeps its last value. The next change
  rewrites it.

## Implementation Plan

### Prerequisites

- nexus-kp0xx on develop (done, engine commit `1de72d4a2d`).
- A decision on the admission table shared with RDR-264, before either RDR's
  admission code lands.

### Minimum Viable Validation

One session, one replace, and one `rd` from a `board-read` token, against a
local engine. The panel is not needed for this.

### Phase 0: Spike (no code shipped)

Step 0.1: Done (265-research-15, macOS). A child started in its own session
(perl `POSIX::setsid`, then `exec`) survives the parent group's kill, and a
`nohup ... &` child does not. The hook's return time was not recorded, so
Phase 2 Step 4 records it on a laptop with a live engine. Linux is not
covered. This closes Assumption A1 for macOS.

### Phase 1: Engine, tests first

Step 1: Template and registration. Test first: the template loads from the
list; `session/state` resolves as a literal; the boot check passes (the claim
log is 180 days by default, which exceeds 48 hours). The template's name goes
on `TemplateRegistry.RESOURCE_TEMPLATE_PATHS`, which `TemplateDocLintTest`
checks against the templates directory (265-research-33). RDR-264's notice
template is on the same list.

Step 2: Replace semantics. Test first, against real Postgres: two posts for one
session leave one live row; a `wait` with a cursor from before the second post
returns it (A3); a plain `out` with a changed body under the same nonce is
refused; the 501st live session of one tenant is refused, the 500 before it are not,
and a second tenant's post is accepted while the first is full (the cap is
per tenant, 265-research-16).

Step 3: Read admission. Test first: `board-read` may `rd` and `wait` on
`session/state` with no key pattern; it is refused `announce`, a write, any
other subspace, and the notice subspaces (unless RDR-264 has added them to the
shared table, which this step checks). Add the rows to the shared table.

### Phase 2: Hook, tests first

Step 4: The state script posts on change only. Test first, with a real local
listener on port 0: no post when the state is unchanged; one post when it
changes; the script returns in under 50 ms with a listener that never answers,
and the return time is recorded on the RDR; it exits 0 with no token.

Step 5: The post helper. Test first: it is started with the perl setsid form
(or `os.setsid` as the fallback), it sends the body in Step 2's shape with the
nonce fixed to `state`, and its `nx` call is bounded at 5 s. A test starts the
helper from a parent that is then killed by group, and asserts the row lands.

Step 6: The seen post (Sam's go given, 265-research-23). Test first: the
focus hook's seen event re-posts the row with `seen` true, and a second focus
event posts nothing new.

### Phase 3: Reader (labrun)

The panel reads `rd` once for the whole subspace (a few dozen rows), then
`wait` for changes. It drops `clear` rows, fades rows older than 12 hours, and
drops rows past retention. This phase is in labrun's repository, not nexus's.

### Phase 4: Activation

The engine release ships Phase 1. Sam cuts the release (releases are his).
The hook change ships in the nexus scripts. How the hook reaches a user's
settings was not read (A2).

### Day 2 Operations

A count of live `session/state` rows is the signal for the cap. The engine's
stats reads already expose it: `GET /v1/tuples/subspace_stats`
(`TupleHandler.java:236`) and the `tuple_stats` command (`tuple_cmd.py:950`,
takes a subspace) (265-research-30). Both need a tenant token; the `board-read`
scope does not admit them (265-research-8). Refused posts are not in that
census (inferred, not read).

### New Dependencies

None. The post helper is stdlib Python, as the mailbox hook is.

## Test Plan

- Java integration tests against real Postgres, as the rules require. No
  mocks of the tuple store.
- Shell test of the state script with a real listener on port 0. The test
  asserts at least one post in the change case, so an unwired post cannot pass
  as no post.
- Detach test: a helper started with the perl setsid form survives the kill of
  its parent's process group, and a `nohup ... &` control does not (the spike
  of 265-research-15, kept as a test).
- Admission tests on both `AuthFilter` and `TupleHandler` (Phase 1 Step 3).
- A non-vacuity check: the Phase 2 test fails if the script posts on an
  unchanged state.

## Validation

### Testing Strategy

Each phase's tests land before its code. The Phase 0 spike (265-research-15)
has decided the detach form on macOS; Phase 2 Step 4 records the hook's return
time.

### Performance Expectations

Expected, not measured: a hook returns in under 50 ms when the post is
detached. The detached post completes within its 5 s bound. Both are checked
in Phase 2 Steps 4 and 5.

## Finalization Gate

### Contradiction Check

Gap 5 says `seen` is missing; the Phase 1 design shows waiting without the
seen split. That is consistent: the gap is named, and Phase 1 does not close
it. The retention wording in Alternative 1 and the design agree.

### Assumption Verification

A1 is closed for macOS by the spike (265-research-15). A2 is assumed. A3 to
A5 are inferred, and A6 is documented. Each open one has a test or a Phase 2
measurement that decides it. The research entries carry the classes.

### API Verification

The replace path, the literal resolution, the admission rule and the
template loader were read from source (265-research-5, -6, -8, -14). The
hook's call bounds were read from `mailbox_drain.py` (265-research-10). The
per-tenant cap was read from `enforceMaxLiveRows` (265-research-16). The
detach form was measured on macOS (265-research-15, -18).

### Scope Verification

One consumer (the midnite panel), one template, one admission row, one hook.
The `seen` post and the dead-pane clear are Phase 2, outside Phase 1. The
faded-row display is in the reader (Phase 3), outside this nexus RDR.

### Cross-Cutting Concerns

- **Both modes, local and cloud.** The engine and its templates are the same
  in both modes. The laptop's post path in cloud mode was not read (inferred).
- **Brief check.** Consumers: the labrun panel, through `rd` and `wait`; no
  other nexus code reads the subspace. Final order: the panel orders rows by
  `since` in its own code, after its own filter. Bounds: `max_live_rows` 500
  per tenant against that tenant's session count; the reader reads a few dozen
  rows in one `rd`; the detached post has no shared pool. State: the
  only shared state is the tmux pane option, written by the script and read
  by the script's own comparison; no cache in the engine, and a replace resets
  the row itself.
- **Recorded beside the design.** The tenant token is the security boundary.
  No row is trusted beyond the tenant (see "Writes from the hook are not
  refused").

### Proportionality

One literal template, one admission row, one hook change, one helper. The
design adds no tuple semantics, no notices and no new table.

## References

- T2 `labrun/midnite-session-states-design-2026-12-06` (labrun-916r)
- `scripts/claude-tmux-state`
- `service/src/main/resources/tuples/templates/board.yaml`, `board-ci.yaml`, `lock.yaml`
- `service/src/main/java/dev/nexus/service/db/TupleRepository.java` (`outReplace`, `writeReplace`, `enforceMaxLiveRows`)
- `service/src/main/java/dev/nexus/service/tuples/TemplateRegistry.java`
- `service/src/main/java/dev/nexus/service/http/BoardReadGuard.java`, `AuthFilter.java`, `TupleHandler.java`
- `conexus/hooks/scripts/mailbox_drain.py`
- `src/nexus/identity/holder.py`
- RDR-264 (branch `docs/rdr-board-notices`, `docs/rdr/rdr-264-board-write-notices-in-the-tuple-space.md`)
- RDR-205, RDR-211, RDR-220

## Open questions

1. **Closed (labrun_79e, 2026-12-06).** Retention is 48 hours from the last
   post, not "12 hours past since" (265-research-21). The panel accepts it.
2. **Closed (labrun_79e, 2026-12-06).** A row older than 12 hours is faded with
   its age, and a row past retention is dropped. A `dead` pane does not appear
   in Phase 1, because the hook cannot post it. A dead-pane clear is Phase 2.
3. **Closed (Sam, 2026-12-06; 265-research-23).** Sam said "yes, have the focus
   hook post seen". Phase 2 Step 6 may proceed.
4. **Closed (Sam, 2026-12-06; 265-research-22).** Sam said "48 hours is fine".
   The window is 48 hours (retention_seconds 172800), not 12.
5. **Closed (labrun_79e, 2026-12-06).** Identity is optional in the body. The
   hook does no lookup on a change, and the reader joins on the session name
   (265-research-20, 265-research-21).

## Revision History

- 2026-12-06: Draft created from labrun's design (T2) and source reads of the state script, the tuple templates, the repository write paths, the board-read guard and the drain hook.
- 2026-12-06: Revised after labrun_79e's review and the detach spike (265-research-15). Retention 48 h from the last post; faded and dropped rows; identity optional; seen moved to Phase 2; the detached post uses the perl setsid form with a 5 s bound; the cap is per tenant.
