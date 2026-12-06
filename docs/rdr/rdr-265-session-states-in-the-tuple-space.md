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
state post needs the same bound, and a failed post must cost the session
nothing.

#### Gap 3: The board's log is the wrong shape for a current state

The interim option is the existing append-only `board/<topic>` template:
one row per post, 500 live rows per topic, 7 days retention
(`service/src/main/resources/tuples/templates/board.yaml`). A row per state
change fills 500 rows quickly. Past the cap the engine refuses every write
to the topic, so the newest states would be the ones dropped. The reader
would also need to sort and keep only the newest row of each session. What
the panel needs is one current row per session, which an engine replace
gives directly (265-research-6, 265-research-7).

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
the panel's two amber dots.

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
- The script already compares the new state with the stored one before it
  writes, and it resets the since time only when the state changes
  (265-research-3). A post on change can use the same comparison.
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
`265-research-1` to `265-research-14`. Numbers below match those titles.

1. States and their hook events (verified, source search). See Background.
2. The script posts nothing to the engine (verified). Its writes are tmux
   options and one terminal report, and it exits 0 on every branch. `hold`
   and `need` never read stdin; hooks get a closed stdin.
3. The script already compares states before writing (verified).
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
13. A detached background post from the hook (assumed, spike). No such poster
    exists in the repo to read. Whether a detached child survives the harness's
    10 s kill, and how long its spawn takes, is not known. Phase 0 tests it.
14. A literal template name wins over a parameterised one (verified).
    `resolveIn` (`TemplateRegistry.java`, around lines 216 to 226) matches
    exact segments first, so `session/state` does not collide with
    `board/<topic>` or `mailbox/<address>`.

### Key Discoveries

The engine already has the one operation the design needs: a replace on a
`keys+nonce` template rewrites the live row of one session in place, and a
replace of a live row adds nothing to the cap (265-research-6, -7). The
board-ci token already shows how a token can be confined to one template
(265-research-9). The gap is therefore a template, an admission rule and a
hook, with no new tuple semantics.

The `seen` flag cannot be posted from the state script alone (265-research-4).
That is a Sam decision about `~/.tmux.conf`, which is his configuration, not
the repository's.

### Critical Assumptions

- A1: A detached background post from the hook returns the prompt in well
  under a second and survives the harness's kill (assumed; 265-research-13).
  Phase 0 measures it. If it fails, the post moves to a long-lived helper
  process, which this RDR does not design.
- A2: The state hook is registered in the user's settings, not in the plugin
  (assumed; 265-research-12). If it is in the plugin, every user gets the post.
  The post then needs the nexus data token, and a user without one must skip it
  silently.
- A3: A replace restarts `created_at`, so a `wait` with a cursor sees the
  replaced row as new (inferred from the `outReplace` javadoc, not tested).
  The Phase 1 test checks it.
- A4: The laptop reaches the engine with its data token when the panel
  reads (assumed; labrun's laptop feed uses the same path).
- A5: Session names fit a key value without a grammar check (inferred). The
  address grammar applies to a `<param>` segment (265-research-14), not to a
  key, and the session name is a key here.

## Proposed Solution

### Approach

Every Claude session posts its own current state to one subspace,
`session/state`. The subspace holds one live row per session, written with a
replace. The engine's replace rewrites the row in place. A row that is not
rewritten expires 12 hours after its last post. The `board-read` token reads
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
retention_seconds: 43200              (12 h, from the last post)
max_body_bytes:  1024
max_live_rows:   500                  (live sessions, not posts)
doc:             summary, writers (the session hook), readers (board-read panel), fields
```

The body is the labrun shape, one JSON object:

```text
{"session": "<name>", "identity": "<id or null>", "state": "<needs|waiting|held|working|clear>",
 "seen": <true|false>, "since": "<UTC instant>"}
```

Illustrative; the YAML is the authority. The subspace is a literal name, so
it is looked up before any parameterised template (265-research-14).

#### The write

The hook posts only when the state or the `seen` value differs from what the
script last wrote. It reuses the comparison the script already makes
(265-research-3). The post is a `mode=replace` write, never a plain `out`.
A plain `out` with a changed body under a used nonce is refused, because the
nonce names the row (265-research-6).

The post runs detached, so the prompt does not wait for it. The post carries
the session's data token from the config directory's lease, as
`mailbox_drain.py` does (265-research-10). Its whole call is bounded at 2 s.
Any failure is silent and exits 0, as the script's header requires.

The session's name comes from the registry file for the Claude pid, which the
hook finds from its parent process (265-research-11). The identity comes from
`nx identity show` or an equivalent lookup. That lookup is a process spawn on
each change, so it is a cost the Phase 2 test measures (inferred, not read).

#### Retention is from the last post

`expires_at` restarts on each replace (265-research-6), so the 12 hours run
from the last post, not from `since`. A session that waits 13 hours with no
change drops out of the panel, though its state has not changed. Labrun's
design said "12 h past since". This RDR does not implement that wording,
because the hook posts only on a change and a row cannot be kept alive
without a heartbeat. Labrun must accept the difference, or Sam must choose
a longer retention (Open questions).

#### Clear is a value, not a delete

A `SessionEnd` posts `state: clear`. The reader drops a `clear` row. No row is
deleted, because the template's `take` is disabled and the design read no
delete route for such a template (inferred, not read). The `clear` row
expires with the rest.

#### Dead sessions

The hook cannot post a pane that has died, because the hook does not run. A
session that dies without a `SessionEnd` keeps its last row until retention
expires, up to 12 hours. The panel can show that row as stale using `since`.
Whether to show it is labrun's choice (Open questions).

#### The cap path

A post refused by `max_live_rows` is dropped and logged. The next change of
that session rewrites its row, so one refused post costs at most one stale
state, not a lost history. This is why no reconcile notice is needed, unlike
RDR-264: each row carries the whole current state.

#### Read admission

The `board-read` rule adds exactly one admission: `rd` and `wait` on the
subspace `session/state`, with no key pattern (the panel reads all sessions),
and a `wait` without `announce` (announce writes delivery rows, which a
read-only token must not do). `AuthFilter` and `TupleHandler` both judge it,
as the kp0xx guard does for the memory routes. RDR-264 needs the same two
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
| Turn-change comparison | Exists | script, `bg` branch and final block (265-research-3) |
| Replace on `keys+nonce` | Exists | `TupleRepository.outReplace`, `writeReplace` (265-research-6) |
| Literal template resolution | Exists | `TemplateRegistry.resolveIn` (265-research-14) |
| Board-read widening | Missing | `BoardReadGuard`, `AuthFilter` (265-research-8) |
| Detached hook post | Missing; assumed feasible | Phase 0 spike (265-research-13) |
| Session name and identity | Exists in part | `holder.py` registry fields; identity needs a lookup (265-research-11) |
| `seen` post | Missing; needs `~/.tmux.conf` | Gap 5 (265-research-4) |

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
  nothing, and its rows age out after 12 hours.
- One row per session makes the cap a session count. 500 live sessions is
  far above a laptop's concurrent sessions, but that is an estimate, not a
  measurement.
- The `board-read` admission table gains a third entry. It is one more place
  a wrong rule can admit too much, so the admission tests cover it.
- A post costs the hook one detached process spawn per change, plus an
  identity lookup. Phase 0 measures both.

### Risks and Mitigations

- **Detached post fails under the harness kill (A1).** Mitigation: Phase 0
  measures it before Phase 1 is gated. Fallback: a long-lived helper, not
  designed here.
- **Two RDRs overwrite one admission rule.** RDR-264 and this RDR both edit
  `BoardReadGuard` and the `AuthFilter` check. Mitigation: one shared table of
  admitted subspaces, and whichever RDR lands second adds its rows to it.
  Phase 1 Step 3 names the table.
- **A dead session lingers up to 12 hours.** Mitigation: the panel shows
  `since` and marks the row stale. Open question 3.
- **Retention from the last post hides a long wait.** Mitigation: a panel
  that shows `since` on every row. Open question 2.
- **`seen` is missing from the panel.** Mitigation: Phase 1 shows waiting
  without the seen split. The focus hook (Sam's configuration) adds it later.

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

Step 0.1: A detached post from a shell hook, on a laptop with a live engine.
Measure the time the hook takes to return, and whether the child survives a
10 s parent kill. Record the numbers on the RDR. This gates Phase 2
(Assumption A1).

### Phase 1: Engine, tests first

Step 1: Template and registration. Test first: the template loads from the
list; `session/state` resolves as a literal; the boot check passes (the claim
log is 180 days by default, which exceeds 12 hours).

Step 2: Replace semantics. Test first, against real Postgres: two posts for one
session leave one live row; a `wait` with a cursor from before the second post
returns it (A3); a plain `out` with a changed body under the same nonce is
refused; the 501st live session is refused and the 500 before it are not.

Step 3: Read admission. Test first: `board-read` may `rd` and `wait` on
`session/state` with no key pattern; it is refused `announce`, a write, any
other subspace, and the notice subspaces (unless RDR-264 has added them to the
shared table, which this step checks). Add the rows to the shared table.

### Phase 2: Hook, tests first

Step 4: The state script posts on change only. Test first, with a real local
listener on port 0: no post when the state and `seen` are unchanged; one post
when either changes; the script returns in under 50 ms with a listener that
never answers; it exits 0 with no token.

Step 5: The post helper. Test first: it sends the body in Step 2's shape, with
the nonce fixed to `state`; its whole call is bounded at 2 s.

### Phase 3: Reader (labrun)

The panel reads `rd` and `wait` on `session/state` and drops `clear` rows.
This phase is in labrun's repository, not nexus's.

### Phase 4: Activation

The engine release ships Phase 1. Sam cuts the release (releases are his).
The hook change ships in the nexus scripts. How the hook reaches a user's
settings was not read (A2).

### Day 2 Operations

A count of live `session/state` rows and of refused posts, read from the
engine's subspace stats, is the signal for the cap. The count is not yet
exposed in a tool this RDR can name (inferred).

### New Dependencies

None. The post helper is stdlib Python, as the mailbox hook is.

## Test Plan

- Java integration tests against real Postgres, as the rules require. No
  mocks of the tuple store.
- Shell test of the state script with a real listener on port 0. The test
  asserts at least one post in the change case, so an unwired post cannot pass
  as no post.
- Admission tests on both `AuthFilter` and `TupleHandler` (Phase 1 Step 3).
- A non-vacuity check: the Phase 2 test fails if the script posts on an
  unchanged state.

## Validation

### Testing Strategy

Each phase's tests land before its code. The Phase 0 numbers decide whether
Phase 2 starts.

### Performance Expectations

Expected, not measured: a hook returns in under 50 ms when the post is
detached. The whole post completes within the 2 s bound. Both are checked in
Phase 0 and Phase 2.

## Finalization Gate

### Contradiction Check

Gap 5 says `seen` is missing; the Phase 1 design shows waiting without the
seen split. That is consistent: the gap is named, and Phase 1 does not close
it. The retention wording in Alternative 1 and the design agree.

### Assumption Verification

A1 and A2 are assumed. A3 to A5 are inferred. Each has a test or a Phase 0
measurement that decides it. The research entries carry the classes.

### API Verification

The replace path, the literal resolution, the admission rule and the
template loader were read from source (265-research-5, -6, -8, -14). The
hook's call bounds were read from `mailbox_drain.py` (265-research-10).

### Scope Verification

One consumer (the midnite panel), one template, one admission row, one hook.
The `seen` post and the dead-session display are out of scope.

### Cross-Cutting Concerns

- **Both modes, local and cloud.** The engine and its templates are the same
  in both modes. The laptop's post path in cloud mode was not read (inferred).
- **Brief check.** Consumers: the labrun panel, through `rd` and `wait`; no
  other nexus code reads the subspace. Final order: the panel orders rows by
  `since` in its own code, after its own filter. Bounds: `max_live_rows` 500
  against the session count; the detached post has no shared pool. State: the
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

1. **For labrun_79e.** Does the panel accept retention from the last post
   (12 hours after a change) in place of "12 hours past since"? A session that
   waits overnight with no change drops out under the first wording.
2. **For labrun_79e.** Should a row older than its `since` threshold show as
   stale, or be hidden? And should a `dead` pane appear at all, given the hook
   cannot post it?
3. **For Sam.** Should the `~/.tmux.conf` focus hook call the state script so
   `seen` gets a post? That is his configuration. Without it, the panel shows
   waiting without the seen split.
4. **For Sam.** Is a 12-hour retention right, or does waiting need longer?
5. **For labrun_79e.** Is the identity needed on each row, given the lookup
   costs a process spawn per change?

## Revision History

- 2026-12-06: Draft created from labrun's design (T2) and source reads of the state script, the tuple templates, the repository write paths, the board-read guard and the drain hook.
