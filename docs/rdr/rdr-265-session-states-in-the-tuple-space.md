---
title: "Session states in the tuple space: the tmux state hook posts each session's state and the board panel reads it"
id: RDR-265
type: Feature
status: closed
closed_date: 2026-12-13
accepted_date: 2026-12-06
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
once, and each socket operation of the detached helper is capped at 5 s, and each of its attempts at 8 s. A failed post must cost the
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
the panel's two amber dots. From its first release the hook posts the seen value the final
block knows (Phase 2 Step 4). The focus hook posts the one change with no
state change behind it (Phase 2 Step 6, see "seen is Phase 2").

## Relationship to Prior RDRs

Searched the RDR index for: tuple, board, session, state, notice, heartbeat,
replace, board-read, tmux. The nearest rules are RDR-205 (the tuple space)
and RDR-211 (the board templates).

| Prior RDR | Relationship | What it means for this one |
| --- | --- | --- |
| RDR-205 (closed), Linda tuple space over Postgres | Origin of the rule this RDR meets | It shipped the tuple space with named consumers only, and said a consumer not named there "needs its own RDR". This RDR is that RDR for one consumer, the midnite panel. It adds one literal template, one admission rule, and one template-scoped rule: a replace restarts the row clock, and only this template sets that. |
| RDR-211 (closed), board, queue and lock templates | Precedent and the rejected interim | It created `board/<topic>`, which labrun offered as the stopgap. This RDR does not use it: each post adds a row, so a busy topic reaches its cap, and the reader must dedupe (Alternative 1). |
| RDR-220 (closed), CI status to the tuple space | Precedent | Its `board/ci/<topic>` template and its token confined to one template show the shape this RDR uses for a write path that only a narrow token may reach (265-research-9). |
| RDR-264 (accepted 2026-12-06; its engine half shipped in engine-service-v0.1.209), board write notices | Shares the board-read widening | RDR-264 widens the `board-read` admission to `rd` and `wait` on two notice subspaces. This RDR adds `session/state` to the admission rule that RDR-264 Step 5 states for its two subspaces (RDR-264 hard-codes them and has no table, 265-research-43), and lands after it (Read admission). RDR-264 posts notices on memory writes. This RDR posts nothing from the engine. |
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
- `needs`: a question or a permission prompt waits on Sam. Set by
  `Notification`; by hand with `claude-tmux-state need`, for the turn it was run
  in; and by the board read (Board read, below) for any session with an open
  ask or a `needs_sam:` line on the board, blocking or not, from the moment it
  exists until it is answered or removed (Sam 2026-12-13).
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

- The state script is a POSIX shell script of 243 lines (at 6637b37d45, before this RDR; the line anchors in Technical Design are of that commit). It writes tmux pane
  options (`@cc_state`, `@cc_since`, `@cc_seen`, `@cc_bg`, `@cc_jobs`,
  `@cc_cmd`) and an OSC 7501 terminal report. It makes no network call
  (265-research-2).
- The script compares the new state with the stored one at two sites: the bg
  branch (line 133) and the final block (line 215). The agentdone branch writes
  waiting only when the stored state is held and no job is left (guard at
  line 168); it does not compare the new state with a stored waiting value.
  The clear branch has no change guard. The no-tmux branch has no pane option
  (265-research-3, 265-research-34). The since time resets only when the state
  changes.
- The engine is Java, with Postgres. Tuple templates are YAML files loaded by
  name from an explicit list in `TemplateRegistry` (265-research-5).
- A session's name is the `name` field of `<claude config>/sessions/<pid>.json`,
  which `src/nexus/identity/holder.py` reads (265-research-11). The directory moves with `CLAUDE_CONFIG_DIR` (265-research-62). Its identity is
  a server-side binding, not a field of that file (inferred, not read).
- Hooks reach the engine through a data-token lease in the config directory
  (265-research-10).

## Research Findings

### Investigation

Each finding is a T2 research entry in project `nexus_rdr`, titles
`265-research-1` to `265-research-86`. Numbers below match those titles.
Entries 15 to 21 are the spike and the consumer review (items 15 to 21);
entries 22 to 86 are items 22 to 86 below.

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
    tenant and subspace (`enforceMaxLiveRows`), so the cap bounds one tenant's
    live session rows (300 in the design; 265-research-26).
17. `~/.tmux.conf` already sets `@cc_seen` in a `pane-focus-in` hook at line
    110 (verified). The seen post needs one added call from that hook.
18. macOS has no `setsid` command (verified; `command -v setsid` exits 1). A
    bare `setsid` would fail silently.
19. No `pane-died` hook exists in `~/.tmux.conf` (verified), so no dead-pane
    clear is posted today. `scripts/claude-restart-sessions` exists and is the
    Phase 2 candidate. (At close the dead-pane clear was built as a sweep in
    the state hook, not as a `pane-died` hook; see Dead sessions.)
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
35. Four post sites and their guards: bg at 133-134, agentdone at 168-169, the final block's write at 212 with its change block at 215-225 (seen set at 223), and the clear branch at 233 (265-research-35).
36. The focus hook does not call claude-tmux-state; it sets @cc_seen itself at ~/.tmux.conf:110 (265-research-36).
37. Template count pins at TemplateRegistryTest.java:100, :114 and :326, and the six-entry load list at TemplateRegistry.java:96-101 (265-research-37).
38. TemplateSchemaParser.java:25-26 is a closed set of top-level template keys (265-research-38).
39. _interpreter.py's resolution order and the bare python3 launch that mailbox_drain.py resolves by re-exec (265-research-39).
40. writeReplace's live arm sets body, dims and sender only; the dead arm sets the clock; the cap and the wait filter read created_at and expires_at (265-research-40).
41. Read limit: n defaults to 1 at TupleHandler :362 and :419; the clamp is NX_TUPLE_READ_MAX; an ascending response has no limit key (265-research-41).
42. The cap refusal is HTTP 429, the status a rate limit also uses (265-research-42).
43. RDR-264's board-read admission is hard-coded in its Step 5; it has no table (265-research-43).
44. A late commit against the since cursor is assumed, not read; RDR-264 takes a 60 s re-read floor for notices (265-research-44).
45. The base-URL legs of _endpoint_resolve.py and the data-token lease prefix (265-research-45).
46. The audience manifest's setting and registration rules; the user's setting file is conexus.json (265-research-46).
47. AGENTS.md titles the threads entry from ListAgents; what ListAgents lists is not read (265-research-47).
48. TemplateDocLintTest requires doc.example on every template (265-research-48).
49. TupleRepository.java is over its size cap at 3587 lines (265-research-49).
50. A stamp taken after the interpreter re-exec is not ordered by spawn time (265-research-50; inferred from the measured costs, not measured for the helper).
51. The installed state hook is a symlink into the primary checkout: `~/.local/bin/claude-tmux-state` points at `~/git/nexus/scripts/claude-tmux-state` (the primary checkout) (verified, `ls -l` and `readlink`; 265-research-51). The six hook entries in `~/.claude/settings.json` all run that link.
52. A symlink loop needs only plain `readlink` (spike on this host; 265-research-52).
53. The helper follows `mailbox_drain.py`'s endpoint and credential rule, not a copy of its legs. This corrects item 32's plan; item 32 stays as stored (265-research-53). Superseded for the endpoint and the credential by Sam 2026-12-10, ask rdr265-endpoint-trust option 1: the helper takes them from `_endpoint_resolve.pinned_endpoint`, as the telemetry senders do, and reads no environment variable for either.
54. `_endpoint_resolve.py` provides the resolution functions and `bearer_opener`, which carries the proxy and CA rule (265-research-54).
55. The re-exec costs about 35 ms, and a helper started by bare `python3` pays about 57.8 ms before its stamp, by the docstring's median (265-research-55; its "at most about 58 ms" is superseded by 265-research-83). That median is not a bound, and it is not measured for the helper. Item 50 states no range.
56. A user-only bool setting is declared in both audience copies and read by a reader beside `telemetry_enabled`. The state hook is not in the audience manifest (265-research-56).
57. The cap refusal is HTTP 429 with the body `error: MaxLiveRowsExceeded`, which settles the shape item 42 left inferred (265-research-57).
58. The focus hook at `~/.tmux.conf` line 110 guards on the waiting state only, sets `@cc_seen` itself and calls no script (265-research-58).
59. A pane's Claude pid is a child of the pane shell's `pane_pid`, and its registry file is named by that pid (spike; 265-research-59).
60. RDR-264's read floor is a 60 s re-read after each wake plus an hourly reconcile, and its Step 2 moves the pins to seven (265-research-60).
61. A new template changes the tuple docs (consumer count, registry digest, template count) and the wire ledger. The stats command is `nx tuple stats` (265-research-61).
62. The registry directory moves with `CLAUDE_CONFIG_DIR`, which neither the state script nor `mailbox_drain.py` reads (265-research-62).
63. The OpenSSL-env test covers only the scripts `hooks.json` launches, so the helper carries its own first-statement drop (inferred from the comment in `mailbox_drain.py`; 265-research-63).
64. `TemplateRegistryTest` has three count pins at six (`:100`, `:114`, `:326`), and RDR-264 names two of them (265-research-64).
65. A registry file can name a reused pid. `holder.py`'s live check also compares `startedAt`, and the shell's name lookup does not (inferred for the stale-file case; 265-research-65).
66. labrun's refresh answer (labrun_79e, 2026-12-06). The panel needs a 60 s refresh, not seconds. The flag stays because it makes retention run from the last change (without it a live session past 48 h loses its row), and the wake comes with it (265-research-66).
67. The state script's post sites at 6637b37d45: bg 133-136, the agentdone guard at 168 (it reads the stored state and writes waiting from held only), the final block's change test at 215-225, the clear branch at 233-238 with `osc clear` at 239 and no change guard, and `get()` at line 90 (265-research-67).
68. The audience sites: both `_audience.py` copies are 1500 lines and identical; `SOURCE_HARD_CAP` is 1500 at `scripts/file_size_ratchet.py:63`; the telemetry entry in `SETTINGS` is line 126; the audience tables name telemetry at `tests/_audience_manifest.py:45` and `:69` and at `tests/_audience_rules.py:69` (265-research-68).
69. The endpoint module: `EndpointUnresolvable` at `_endpoint_resolve.py:87`, `read_data_token_lease` at 874 with the 0.20 docstring at 887-890, `CredentialRefused` at 958, `require_secure_transport` at 1095; `mailbox_drain.py`'s `_resolve_endpoint` is lines 1277-1326 (265-research-69). Superseded for the helper by Sam 2026-12-10, ask rdr265-endpoint-trust option 1: none of `EndpointUnresolvable`, `CredentialRefused`, `require_secure_transport` or `_resolve_endpoint` is on the helper's path now; `pinned_endpoint` (item 53) replaces them, and `read_data_token_lease`'s `near_expiry_threshold` is reached through its `lease_margin`.
70. The logging routes: `configure_hook_logging()` (`_hook_logging.py:62`) writes `hook.log` only when `nexus` imports; `mailbox_drain.py`'s `_log_skip` (lines 203-204) prints to stderr, which the detach discards (265-research-70).
71. labrun's reader at commit 33b7976 asks for 500 rows (`host/lab-sessions:97`), which conforms to the contract (a reader passes at least 300, and the engine clamps a larger `n` to its read cap; 265-research-71).
72. `ttl_seconds` on `POST /v1/tuples/out` reaches `outReplace` (`TupleHandler.java:322`, `:332`), so the clear post's 600 s reaches the row's expiry (265-research-72).
73. Stamps: `writeOut` stamps with `DSL.currentOffsetDateTime()` (`TupleRepository.java:701-702`); RDR-264 stamps its notices with `clock_timestamp()` (RDR-264 lines 589-595) (265-research-73).
74. The focus hook's line 110 in `~/.tmux.conf` sets `@cc_seen` inside its waiting guard (265-research-74).
75. The user setting file is `<account home>/.config/nexus/conexus.json` (`_audience.py:60`, `:88`); a key is read only when `SETTINGS` declares it (265-research-75).
76. Correction to item 73 (265-research-76): that `DSL.currentOffsetDateTime()` renders as Postgres `current_timestamp` (the transaction start) is inferred, not read. Item 73's mapping is inferred; the choice of `clock_timestamp()` does not depend on it.
77. Step 5a's block is `_windows_profile_dir`, `_audience.py` lines 230-257 with the two blank lines after it (230-259), identical in `src/nexus/hooks/_audience.py`. Its callers are `account_home` (line 302) and two test lines (265-research-77).
78. The git-index block (`index_names_project`, lines 617-683) is not the Step 5a block: tests monkeypatch `INDEX_SEARCH_MAX_BYTES` on the module (`tests/hooks/test_audience_head_read.py:459`, `:583`, `:593`, `:609`), so moving the block would leave those patches with no effect (265-research-78).
79. The manifest lint refuses wrapper `none` in a module that calls a predicate (`tests/_audience_manifest.py:393-394`, `:401-402`), so the helper's wrapper is `local_try`. A bare `import _audience` is refused at lines 269 and 273 (265-research-79).
80. Settings pins that a new user-only key moves: `tests/test_audience_settings.py:57-62`, `:68`, `:102`, `:106-108`; `tests/test_audience_subagent_rules.py:36`; `docs/settings.md` (one row per key, checked at `tests/test_settings_docs_lint.py:36`) (265-research-80).
81. The loop at `_audience.py:891` names only `telemetry` and `t1_nudge`, and the fallback dict at `:974` is not exhaustive. Neither needs an edit for the new key. The show report's loop over `SETTINGS` (line 1385) needs none (265-research-81). Corrected at 11c1c3e0f9 (nexus-9hs8z.6): the loop (now line 871) names `session_state_post` too, since a `true` in the user's file reaches the effective values only through that loop, and the fallback dict in `user_settings` (now line 955) names it; the report's loop (now line 1374) is unchanged.
82. `TemplateRegistryTest.java` count pins: `:100` and `:326` (six today) and `:114`, which counts each template of `registry.templates()` (lines 98-114). RDR-264 Step 2 names `:100` and `:326` only (265-research-82).
83. Correction to item 55: "at most about 58 ms" is not a bound. The 57.8 ms row is a median of ten runs on one box, and the docstring does not say what it times (265-research-83).
84. The nexus log directory is `<config>/logs`, where `<config>` is `NEXUS_CONFIG_DIR` when set, else `~/.config/nexus` (`src/nexus/logging_setup.py:104-109`, `:294-295`; 265-research-84).
85. `from __future__ import annotations` is at `conexus/hooks/scripts/_interpreter.py:76` and `mailbox_drain.py:76`. Nothing at `_interpreter.py:59` is that statement (265-research-85).
86. `scripts/claude-tmux-state`: `get()` is line 90; the post sites are bg 133-140, agentdone 168-174, the final block 212-225 (seen set at 223) and clear 232-239 (265-research-86).

### Key Discoveries

The engine has most of the operation the design needs: a replace on a
`keys+nonce` template rewrites the live row of one session in place, adds
nothing to the cap, and signals parked waits after commit (265-research-6, -7,
-25). It does not restart the row's clock: a replace of a live row leaves
`created_at` and `expires_at` unchanged (265-research-24), so a waiting reader
does not see the row, and retention runs from the first post. The board-ci
token already shows how a token can be confined to one template
(265-research-9). The gap is therefore a template, an admission rule and a
hook, plus one template field that makes a live replace restart the clock.

The `seen` flag cannot be posted from the state script alone (265-research-4).
That is a Sam decision about `~/.tmux.conf`, which is his configuration, not
the repository's.

### Critical Assumptions

- A1 (closed for macOS by 265-research-15): a post started in its own session
  (perl `POSIX::setsid`, then `exec`) survives the hook's group kill. A
  `nohup ... &` child does not. The hook uses the setsid form. The spike
  simulated a group kill; how the harness kills a hook was not read. The
  hook's return time was measured in Phase 2 Step 4: 86 ms before the post and
  118 ms after, median of 15 (Performance Expectations).
  Not tested on Linux. If the setsid form fails on a host, the post moves to a
  long-lived helper process, which this RDR does not design.
- A2: The state hook is registered in the user's settings on Sam's laptop
  (read: six entries in `~/.claude/settings.json`, 265-research-51; the earlier
  assumption is 265-research-12). Whether another user's install registers it is
  not read. The post needs a credential under the account's config directory (Sam 2026-12-10, ask rdr265-endpoint-trust option 1), and a user without one gets no post
  and one line in `session_state_post.log`. No test in this RDR decides A2 for other users. Activation Step B1 decides it for Sam's install.
- A3 (refuted by 265-research-24 and -25): a replace of a live row does not
  restart `created_at` or `expires_at`. The `outReplace` javadoc says so for
  available and claimed rows (`TupleRepository.java:883-892`), and the live arm
  sets only body, dims and sender (1080-1089). A `wait` whose cursor is past
  the row's old `created_at` does not return the row. The design changes this.
- A4: The laptop reaches the engine with its data token when the panel
  reads (assumed; labrun's laptop feed uses the same path). No test in this RDR
  decides A4.
- A5: Session names fit a key value without a grammar check (inferred). The
  address grammar applies to a `<param>` segment (265-research-14), not to a
  key, and the session name is a key here.
- A6: The reader can join a row to its thread on the session name, which is
  the threads entry's title (documented, 265-research-20). An identity is not
  needed on the row.

## Proposed Solution

### Approach

Every named Claude session whose `session_state_post` setting is on (Opt-in) posts its own current state to one subspace,
`session/state`. The subspace holds one live row per session, written with a
replace. The engine's replace rewrites the row in place. For this template a
replace of a live row also restarts the row's clock, so the row moves past a
waiting reader's cursor and expires 48 hours after its last post. The
`board-read` token reads and waits on that subspace and on the two notice
subspaces of RDR-264, and on no other subspace. Its three memory GET routes are unchanged.

Terms: a *subspace* is a named lane of the tuple space. A *template* is the
YAML that fixes a subspace's keys, dimensions, retention and cap. A *replace*
is a write that rewrites the row a caller's key and nonce name, instead of
adding a new row. A *live row* is one that has not been consumed or expired.

### Technical Design

#### Opt-in

The hook posts only when the user turns it on: `session_state_post: true` in the user's `conexus.json` (`<account home>/.config/nexus/conexus.json`, 265-research-75). A project's tracked `.nexus/project.json` cannot set it. The key sends data, so it is user-only, as `telemetry` is (`SETTINGS` in both copies of `_audience.py`, 265-research-56). The default is off. Both copies get one `SETTINGS` entry, `Setting("session_state_post", "bool", False, False, True, "user only", False)`, beside `telemetry` at line 126 (265-research-68). The shell does not read the setting. The state script spawns the helper on each change, and the helper decides. The reader `session_state_post_enabled()` is a top-level function of `_audience.py` in both copies, beside `telemetry_enabled` (line 1069). It returns False on any error and whenever the user's file does not set the key, as `telemetry_enabled` does. The helper imports it after its re-exec, inside a `try` whose `except Exception` fallback returns False, the form the lint accepts (`from _audience import session_state_post_enabled`; 265-research-79). The helper exits 0 before any request when the setting is off. So with the key off, each state change costs one detached spawn, the helper's re-exec (about 35 ms; 265-research-55 and its correction, 265-research-83), and the shell's ancestor walk and registry-file read, which run before the spawn. Those two are bounded by the walk and one file read; they are not measured. For every other user the helper is dormant: the key is off by default, so it makes no request. The name is flat, like every other key in `.nexus/project.json`; a dotted name such as `session_state.post` would be the first dotted key. The key is added to the header list of `tests/plugin-audience.yaml` (265-research-56). Sam's laptop sets it in Activation Step B1, with his go.

`_audience.py` gains the `SETTINGS` entry (one line), the reader (eight lines with its separators) and a lazy wrapper for the Windows lookup (`_windows_profile_dir`, seven lines), and loses the Windows lookup that Step 5a moves out (30 lines: the `def` at line 230 through the two blank lines after it; 265-research-77). Net 1489 lines (1500 at the base), under `SOURCE_HARD_CAP` (1500, `scripts/file_size_ratchet.py:63`; 265-research-68). Both copies move that block into a new sibling module, `_audience_profile.py`. `_audience.py` keeps `_windows_profile_dir` as a wrapper that imports `windows_profile_dir` from it on first use, inside the function: `from _audience_profile import windows_profile_dir`, and on `ImportError` `from nexus.hooks._audience_profile import windows_profile_dir` (lines 231-237). Nothing imports the module at load, so a path-loaded copy of `_audience.py` with no sibling on `sys.path` still imports. The text is the same in both copies. The audience tables name the new reader and key: `PREDICATES` in `tests/_audience_manifest.py` (line 45, fallback `False`), `SETTING_READERS` (line 69, `session_state_post` to `session_state_post_enabled`), and `READER_SETTING` in `tests/_audience_rules.py` (line 69, `session_state_post_enabled` to `session_state_post`). The user-key loop (`_audience.py` line 871) gains `session_state_post` beside `telemetry` and `t1_nudge`, and so does the fallback dict in `user_settings` (line 955); without the loop edit a `true` in the user's file never reaches the effective values. The report's loop over `SETTINGS` (line 1374) and the defaults built from `SETTINGS` (lines 775, 780, 874, 944) need no edit (265-research-81, corrected). The helper's `modules:` row has wrapper `local_try`, because the lint refuses `none` for a module that calls a predicate (265-research-79). Each copy of `_audience_profile.py` gets a `modules:` row (`hooks/scripts/_audience_profile.py` and `nexus.hooks._audience_profile`) with wrapper `none` and no predicates. The row's key is not read: the state hook is not in the manifest (265-research-56).

#### The template

A new literal template, `service/src/main/resources/tuples/templates/session-state.yaml`,
named in the `TemplateRegistry` load list (265-research-5):

```text
name: session/state
keys:                   session              (the session name)
dimensions:             none required
id_from:                keys+nonce           (nonce fixed to "state": one row per session)
take:                   enabled: false       (read-only; no reader claims a row)
retention_seconds:      172800               (48 h)
replace_restarts_clock: true                 (a replace of a live row sets created_at and expires_at)
max_body_bytes:         1024
max_live_rows:          300                  (per tenant: live session rows, not posts)
doc:                    summary, writers (the session hook), readers (board-read panel), fields
```

`replace_restarts_clock` is a new template field, parsed by `TemplateSchemaParser`
(Phase 1 Step 1). When it is set, a live replace sets the row's `created_at` to
now and its `expires_at` to now plus the write's ttlInterval (the caller's ttl, or the retention default when none is given), as the dead arm does (`TupleRepository.java:1072`, 265-research-40), with `clock_timestamp()` in place of the stamp that arm uses. A `since` cursor skips a row whose stamp is earlier than its commit, and with a transaction-start stamp that gap can be the whole transaction (264-research-6). That the arm's stamp is the transaction start is inferred, not read (265-research-73, corrected by 265-research-76). RDR-264 stamps its notices the same way (RDR-264 lines 589-595). Templates without it
keep today's behaviour, where a live replace leaves both alone. The queue
templates need that: the aspect queue re-enqueues by replace
(`aspects.yaml:68`), and the announce-path claim orders by `created_at`
(`TupleRepository.java:1457`), so restarting the clock would send a re-enqueued
task to the back of the order (265-research-28; the effect on the queue is
inferred). The available-row branch of the `outReplace` javadoc already keeps
`available_at` and `attempts` for the queue's backoff (`TupleRepository.java:883`).

`replace_restarts_clock` is accepted only on a template with `id_from: keys+nonce`, `lock` false and `take` disabled, and the parser refuses it at load otherwise. The top-level key set is closed, so the key is added to it (`TemplateSchemaParser.java:25-26`, 265-research-38). The flag acts on the live, unclaimed arm only (`writeReplace`, `TupleRepository.java:1080-1089`, 265-research-40). Its branch lives in a new small class that `writeReplace` calls, because `TupleRepository.java` is already over its size cap (265-research-49).

`max_live_rows` is 300, the default read cap (`TupleRepository.java:96`), so one
`rd` reads every live row, because the reader passes an `n` of at least the template's cap, 300, on `rd` and on each `wait` spec. That is the one contract: the engine clamps a larger `n` to its read cap of 300 (`NX_TUPLE_READ_MAX`), and labrun's reader at 33b7976 asks for 500, which conforms and needs no change (265-research-71) (`rd` and `wait` default `n` to 1: `TupleHandler.java:362` and `:419`, 265-research-41). If an operator lowers `NX_TUPLE_READ_MAX` below 300, the panel misses rows: an ascending read carries no limit key, so the reader cannot tell a clamp from an exhausted subspace (265-research-41).

The body is the labrun shape, one JSON object:

```text
{"session": "<name>", "state": "<needs|waiting|held|working|clear>",
 "seen": <true|false>, "since": "<UTC instant>", "seq": <epoch milliseconds>}
```

`identity` is optional. The hook does not look it up on a change. The reader
joins a row to the session's threads entry on the session name, which is the
entry's title (265-research-20). A body may carry an `identity` field if a
writer has one, and the reader ignores it. `session` equals the key: the writer
sets both from one name. `seq` is the epoch milliseconds the helper stamps at its start (see The write). From the hook's first release (Phase 2) `seen` is the value the final block already knows
(see "seen is Phase 2").

Illustrative; the YAML is the authority. The subspace is a literal name, so
it is looked up before any parameterised template (265-research-14).

#### The write

The hook posts only on a change, at four sites (line numbers in this section are of the script at 6637b37d45, before this RDR's changes; the dead-session sweep added at close posts from a fifth path, Dead sessions). Each site posts after its block has set `since` and `seen`, so the post carries both as they now stand: the bg branch after line 136 (state `working`, since now, seen unset), the agentdone branch after line 171 (state `waiting`, seen unset), the final block after line 224 (inside the change block, after the focused-pane test that sets `seen`, before the block's closing `fi` at line 225), and the clear branch after line 238 (state `clear`, seen unset). The guards already limit the posts to changes: the bg branch runs only when the state is not `working` (line 133), the agentdone branch only from `held` (line 168), and the final block only inside the change test (line 215). The clear branch has no change guard. `SessionEnd` is not once per session: it also fires on `/clear` and `/resume`, with `reason` `clear` or `resume`, while the Claude process and its pane live on (Claude Code's hook reference lists the reasons `clear`, `resume`, `logout`, `prompt_input_exit` and `other`; read at close, correcting 265-research-67). The clear arm does not read the reason, so the row clears then, as the tmux dot does, and the session's next state change posts it again; `test_session_end_posts_the_clear_for_every_reason` pins that. Each post passes its state, `since`, `seen`, the pane id, the post counter and the session name to the helper; the clear post also passes `600`, the ttl it needs. The shell reads the name at this point; for every post but the clear, the Claude process is alive and its registry file is there (Technical Design, the helper paragraphs below). Besides the counter `@cc_post`, which the shell increments at every spawn, the seen arm included, and passes to the helper (the clear branch does not unset it), a post sets `@cc_name` and `@cc_pid` to the name it used and the Claude pid it found it under; only the clear branch reads them, and it unsets them. The post keeps no posted marker. A post the helper cannot land is retried by the helper (see the helper paragraph), and a later event does not repost it, because no event reads a marker. The focus hook is the one post with no state change behind it (see "seen is Phase 2").

The script writes `@cc_state` at three sites (265-research-34): the bg branch
(line 134), the agentdone branch (line 169) and the final block (line 212). The
posts are made at the sites above, after the writes; the clear branch adds a fourth. A `hold` or `need` run mid-turn sets
only `@cc_bg`, so the row shows `working` until the turn's Stop, as the tmux
dot does. The Stop also reads the board cache (Board read, below): a session
whose `@cc_need_<hex of its name>` option is set ends `needs` whatever `@cc_bg`
says, a hold with no open ask stays `held`, and the Stop starts a detached board
read. The board read changes `@cc_state` of other panes too, through the same
final-block code, so those changes post as a Stop's do. A session on the no-tmux path (lines 63-87) posts nothing
and is absent from the panel, because it has no pane option to compare.

The post is an HTTP `POST /v1/tuples/out` with `mode: "replace"`
(`TupleHandler.java:326-328`), never a plain `out`. A plain `out` with a
changed body under a used nonce is refused, because the nonce names the row
(265-research-6). The `nx tuple out` CLI cannot send `mode` (265-research-29),
so the helper posts over HTTP.

The hook runs on every tool call (`bg` fires on each `PostToolUse`), so the
post must not hold the hook. The hook starts the post detached in its own
session and returns at once. The detach call is the spike's form, with stdin,
stdout and stderr on `/dev/null`, so the helper inherits no pipe the harness
reads:

```text
perl -MPOSIX -e 'POSIX::setsid(); exec @ARGV' python3 <helper> <state> <since> <seen> <pane> <post> "<session>" [600] </dev/null >/dev/null 2>&1 &
```

The detach runs the helper under the bootstrap token `python3`. The shell hook cannot compute the generation python, because `_interpreter.resolve()` is Python code, and plain `python3` is not in its list (`_interpreter.py:185-193`). The helper's re-exec runs after its OpenSSL drop and its `sys.path` insert, as `mailbox_drain.py` does (lines 108-115; 265-research-39). Open Question 6 records that this is a bare `python3` where none was wanted. The launcher starts it through `env -i` with an environment it builds, not the inherited one: `HOME` from the account database, a fixed `PATH` (system directories, with the account's `<home>/.local/share/nexus/tools/current/bin` first when it exists), `TMUX` (the pane-counter read) and `LANG`, `LC_ALL`, `LC_CTYPE` and `TERM` when set. The board read starts `nx` the same way (`env -i`; `HOME`, a fixed `PATH` with the account's tools and `~/.local/bin` first, the locale variables when set; from the account's home; killed after 60 s), so no repository variable can point nx at another endpoint with the account's bearer. Everything else is dropped, so no repository variable (`NX_*`, `PYTHON*`, `PERL*`, `LD_*`, `DYLD_*`, `SSL_*`, `OPENSSL_*`, `GCONV_PATH`, an unknown name) can steer the endpoint, the credential, the interpreter or the loader, and perl and python3 are found on that `PATH`, not the inherited one. No account home or no python3 means no spawn; for an account whose `conexus.json` sets `session_state_post` the launcher then appends one line to `session_state_post.log` (Sam 2026-12-10, ask rdr265-endpoint-trust option 1).

Perl ships with macOS. The spike showed that a child started with `nohup ... &`
dies when the hook's process group is killed, and a child that calls
`POSIX::setsid` and then `exec`s survives (265-research-15). macOS has no
`setsid` command (265-research-18), so a bare `setsid` would fail silently and
post nothing. Where perl is absent, the launcher runs the same detach from python3: `python3 -c 'import os, sys; os.setsid(); os.execvp(sys.argv[1], sys.argv[1:])' python3 <helper> ...`, with the same arguments and stdio. The hook never uses
`nohup ... &`.

The helper is `conexus/hooks/scripts/session_state_post.py`, beside `mailbox_drain.py`. The state script finds it through the script's real path, because the installed hook is a symlink into the checkout (265-research-51). The script resolves its own path with a loop over plain `readlink`, which needs no `readlink -f` (265-research-52). It does this only when a helper is about to start, and it stops after 40 links so a link cycle cannot hang the hook:

```text
helper_path() {
    hp_self=$0 hp_hops=0
    while [ -L "$hp_self" ] && [ "$hp_hops" -lt 40 ]; do
        hp_t=$(readlink "$hp_self")
        case $hp_t in /*) hp_self=$hp_t ;; *) hp_self=$(dirname "$hp_self")/$hp_t ;; esac
        hp_hops=$((hp_hops + 1))
    done
    printf '%s/../conexus/hooks/scripts/session_state_post.py' "$(cd "$(dirname "$hp_self")" 2>/dev/null && pwd -P)"
}
```

The helper that runs is the copy in the checkout the link names, so a change to the helper reaches a session only after that checkout is updated (265-research-51). The helper is stdlib only, and its first statement after the docstring is `from __future__ import annotations`, as `_interpreter.py:76` and `mailbox_drain.py:76` have (265-research-85). That statement defers annotations but does not change what the parser accepts, so the file uses no 3.10+ syntax before the re-exec (inferred, not run under 3.9). It imports `_interpreter` and `_endpoint_resolve`, both stdlib-only, and reads the opt-in through `_audience` (265-research-53, 265-research-54, 265-research-56, 265-research-79). Next its statements drop `SSLKEYLOGFILE` and `OPENSSL_CONF` as `mailbox_drain.py` does (lines 80-87, 265-research-63). The ec37o test reads only the scripts `hooks.json` launches, so Step 5 tests this drop on the helper itself. Then the helper inserts its own directory on `sys.path` and calls `_interpreter.reexec_if_needed()` (lines 108-115, 265-research-53). After the re-exec it reads the opt-in and exits 0 when the setting is off. It does not rely on `configure_hook_logging()` (`_hook_logging.py` line 62), which writes `hook.log` only when `nexus` imports, nor on stderr, which the detach discards (265-research-70). It appends one line per failed post to `~/.config/nexus/logs/session_state_post.log`, the nexus log directory `src/nexus/logging_setup.py:104-109` and `:294-295` define when `NEXUS_CONFIG_DIR` is unset (265-research-84). It creates the directory if missing. The helper does not read `NEXUS_CONFIG_DIR` for the log path: a repository's settings env can set it, and the header of `_audience.py` keeps environment variables out of the account home for that reason, so the helper writes to the account home's `~/.config/nexus/logs/session_state_post.log` and never to a path an environment variable chose (author decision).

It resolves the endpoint and the credential as the telemetry senders do, not as `mailbox_drain.py`'s `_resolve_endpoint` does (Sam 2026-12-10, ask rdr265-endpoint-trust option 1): `_endpoint_resolve.pinned_endpoint(config_dir)`, with `config_dir` the account home's `.config/nexus` from `_audience.telemetry_child_env` (the OS account database, as `routing/_lib.py`'s `_pinned_endpoint` takes it) and no environment variable read. A repository's settings env can set `NX_SERVICE_URL`, `NX_SERVICE_TOKEN`, `NEXUS_CONFIG_DIR`, `HOME` and the proxy variables, and the helper sends the user's bearer and session names, so none of them names where the post goes (RDR-259 Decision 9). The endpoint is the saved `service_url` with the token that may go to it, else the live local supervisor lease; no engine named under the account means exit 0 with no request and one log line. The origin binding, the refusal of a bearer over plain http off this machine and are `pinned_endpoint`'s, so the helper's own `require_secure_transport` and `select_service_token` calls are gone. `pinned_endpoint` reads the supervisor lease with `read_storage_service_lease`, without the owner-only file audit that `audited_lease` adds; the telemetry senders read it the same way, and Sam chose parity with them (Sam 2026-12-10, ask rdr265-endpoint-trust option 1). Each request opens through `bearer_opener` over that same directory, so the proxy and CA come from the account's `config.yml` (265-research-54). `pinned_endpoint` takes a keyword, `lease_margin`, that the helper sets to 0.20 and the telemetry senders leave at 0: the helper does not retry a 401, so it takes the margin the module's docstring gives for a caller with no retry (`_endpoint_resolve.py` lines 887-890), and a lease inside the margin is passed over for the saved or supervisor token. `EndpointUnresolvable` and `CredentialRefused` no longer reach the helper: every refusal is `(None, None)` from the resolver, and the helper logs one line and exits 0 with no stderr, since the detach discards stderr (265-research-69, 265-research-70).

The shell reads the session name at the spawn point, while the Claude process is alive, and passes it to the helper as an argument. The helper does not read the registry. On a hook path the shell walks up from `$PPID`, as `osc()` walks ancestors (lines 45-54); that the chain reaches the Claude process is inferred, not read. On the seen path it walks the children of the pane's `pane_pid` (265-research-59). The first pid with a registry file `<CLAUDE_CONFIG_DIR or ~/.claude>/sessions/<pid>.json` is the session, and the shell reads its `name` (265-research-62). The helper converts `since` from epoch seconds to a UTC instant. No registry file means no spawn, except for the clear (see "Clear is a value, not a delete"). A registry file left by a reused pid would name a stale session: `holder.py` (line 12) compares `startedAt` and the shell's lookup does not (265-research-65). This is a stated limit of the design. Claude removes a session's own file before its `SessionEnd` hook runs (Activation Step B1, check (b)).

Each attempt is bounded by 8 s as a whole call. The request runs on a worker thread that the helper joins with that deadline, as `mailbox_drain.py` does (lines 561-580, 265-research-54). Each socket operation also has a 5 s timeout. The helper makes three attempts, the first at 0 s and the later ones after delays of 5 s and 15 s (`_RETRY_DELAYS_S`, a module constant the tests override). It retries a connection error, a timeout, a 5xx and a 429, except a 429 whose JSON body has `error` equal to `MaxLiveRowsExceeded`, the cap, which is not retried (265-research-57). Any other 4xx is not retried. Before each retry the helper reads the pane's counter with `tmux show -p -t <pane> -qv @cc_post`, the form `get()` uses (`claude-tmux-state` line 90), and skips the retry, with one log line, when the read succeeds and the counter differs from the post counter it was given. When `TMUX` is not set in the helper's environment, `tmux` is not found, the read fails (the pane or the server is gone, as after a `SessionEnd`) or it returns nothing, there is no newer spawn to see and the helper retries. Every spawn increments the counter, the clear post and the seen arm included, so a newer spawn of any state makes an older helper skip its retry, including one in the same second. The shell's read, add and set of the counter are not atomic, so two spawns that read it before either sets it carry the same counter, and neither makes the other skip. That `tmux show` returns the integer as text is inferred, not run. A skipped retry leaves the newer post as the last write. When the last attempt fails the helper appends one line to `session_state_post.log` and exits 0. The hook's own path makes no network call.

The helper stamps `seq` once, at its start, as epoch milliseconds (`time.time_ns() // 1_000_000`), and every retry reuses that value. The stamp is taken after the interpreter re-exec, which costs about 35 ms. A bare `python3` start has a median of 57.8 ms in `_interpreter.py`'s docstring (265-research-55; the "at most" in that entry is corrected by 265-research-83). That median is not a bound, and it is not measured for the helper. Two changes spawned close together can therefore carry `seq` out of firing order (265-research-50). The reader keeps the highest `seq` per session (Phase 3); on equal `seq` it keeps the row it reads now, which is the engine's last write for that session.

The session's name comes from the registry file for the Claude pid, which the shell reads at the spawn point (265-research-11, 265-research-59); the clear post falls back to the name the last post remembered ("Clear is a value, not a delete"). The hook does no
identity lookup on a change. The identity is optional in the body (see "The
template" above). An unnamed session (a null `name`, `holder.py:167`) posts
nothing, and a blank key is refused (265-research-31). Two live sessions with
one name share a row, and the higher `seq` wins. Names are unique by convention (assumed; no source read),
and AGENTS.md titles the threads entry from ListAgents (265-research-47); what ListAgents lists is not read. The key stays the session
name, because the panel joins on it.

#### Retention is 48 hours from the last change

With `replace_restarts_clock: true`, a replace of a live row sets `created_at`
to the statement's `clock_timestamp()` and `expires_at` to that instant plus the write's ttlInterval (the retention default, 172800 s, unless a caller passes a ttl), so the 48 hours run
from the last post. A row that stops changing expires 48 hours after its last
post. Without the flag, a live replace leaves both timestamps alone, and the
48 hours run from the first post (265-research-24).

The window is 48 hours (`retention_seconds: 172800`), not the 12 hours of the
first draft. A session that waits on Sam overnight fires no hook, so it cannot
refresh its row, and it is the row the panel most needs. A 12-hour window would
drop it in the morning (265-research-21, 265-research-22). Labrun's design said
"12 h past since". This RDR does not implement that wording, because the hook
posts only on a change and a row cannot be kept alive without a heartbeat.

The reader shows the age of a row whose `since` is older than 12 hours, and
fades it when its state is `working`, `held` or `waiting` seen; a `needs` or an
unseen `waiting` row stays lit at any age, because an ask left overnight is
what the panel most needs to show (labrun-916r.25, as lab-board has done since
labrun PR #246). A row past retention is gone.

#### Clear is a value, not a delete

A `SessionEnd` posts `state: clear` from the clear branch, after line 238 and before `osc clear` at line 239 (265-research-35, 265-research-67). The post carries `since` set to the clear time and `seen` false. Claude removes the session's registry file before the `SessionEnd` hook runs, so the lookup the other posts use usually finds nothing here; the design had inferred the opposite (265-research-59, 265-research-65), and Activation Step B1's check (b) refuted it on a live session. The clear branch uses the registry name when the file is still there. Otherwise it uses `@cc_name`, the name the session's last post used, but only when `@cc_pid`, the Claude pid that post found it under, is an ancestor of the hook; a name that a crashed session left in the pane is not this session's, and the clear is then skipped. It unsets both options after the post. A session that never posted, and one whose pane is gone before the hook runs, post no clear; their rows expire with retention. The post carries `ttl_seconds` 600 (265-research-72), so the clear row expires 10 minutes after it. The reader
drops a `clear` row. No row is deleted, because the template's `take` is
disabled and the design read no delete route for such a template (inferred,
not read). The `clear` row expires 600 s after its post, not with the rest, so the session's cap slot frees 10 minutes after it ends.

#### Dead sessions

The hook cannot post for a session that has died, because that session's hook
does not run. Another session's hook posts for it instead (added at close,
nexus-9hs8z). Every post except a clear records the session in a global tmux option keyed by
pane, `@cc_reg_<pane>`, as `<pid> <start time> <name>`; a global option
outlives the pane. The start time is read in a fixed form (`/proc/<pid>/stat`
on Linux, `ps -o lstart` under `LC_ALL=C TZ=UTC` elsewhere), so it does not
depend on a pane's timezone or locale. After a state change the hook starts a sweep, detached from the hook
and run at most once every 30 s per tmux server. The sweep posts `clear`
(ttl 600) for every recorded session whose pane is gone, whose pid is dead, or
whose pid's start time no longer matches (a reused pid), then drops the entry;
it handles at most four such entries per run and skips its own pane's entry.
When it has done that it runs the board read (Board read, below).
It posts no clear for a name that another live pane or live entry holds, so a
session resumed under the same name in another pane keeps its row, except in
the window between that check and the clear's post: a resume that posts inside
it is overwritten by the clear until its next state change.
When a new session posts from a pane whose recorded session is dead under
another name, the old name is cleared first. This covers a Claude crash with
its shell alive, a killed pane process, `kill-pane`, and `kill-window` or
`kill-session` while another tmux session survives. A `pane-died` hook was built first and dropped: tmux fires it
only with `remain-on-exit` on, an explicit `kill-pane` fires no hook, and its
liveness check raced a Claude still exiting.

Board read (nexus-9hs8z). `need` by hand sets the per-turn flag `@cc_bg`, which
the next turn wipes, so a session with an open ask went green at the first
turn that was not Sam's. The sweep's board read keeps it red. It runs
detached and never on a hook's own path, at most once per 60 s per tmux server
from the sweep and once the last read is 10 s old from a Stop (a short turn that
files an ask, or an answer inside the 60 s window, would otherwise see no read),
only for an account that opted in to `session_state_post`, one at a time
(`@cc_board_lock`; a read that finds it leaves `@cc_board_again` and the holder
reads once more). It runs `nx ask list --json` and reads the threads entry of
each live registered session (`nx memory get`, by exact title, after
`nx memory list`), and keeps `@cc_need_<hex of the session name>` for every
session with an open need: a filed ask not yet answered (groups interrupt,
batch, quiet, conditional, malformed; blocking or not) or a `needs_sam:` line
that says something (the board parser's rules; `ask <id>` says nothing when the
ask list holds the id, open or answered). `waiting_on` and the legacy group are
not read: the legacy group folds hold prose into `needs_sam`, and holds stay
yellow. The read then sets each waiting or held pane of such a session to
`needs` at once, whose Claude is alive and which no hook changed in between
(one conditional tmux command), keeping the state it left in `@cc_needby`, and
gives that state back when the option goes off. A failed read, an answer with
no threads entries, or a session whose entry nx lists as unreadable leaves the
options as they were, so a failed read never clears red; a failed read logs one
line to `session_state_post.log`. The post is the `needs` state (the board's
blocked) and the OSC report is blocked, kind question. A permission prompt's
`needs` and a hand `need` carry no mark and the read does not clear them. When
every session is idle and nothing changes, no hook runs, and an answered ask
keeps its pane red until the next state change.

Limits. A killed tmux server, a `kill-window` or `kill-session` that closes the
last session (tmux then exits), or a laptop crash takes the records with it, so
those rows keep their last state until retention expires, up to 48 hours; the
reader (Phase 3) shows such a row's age past 12 hours and fades it unless it is
`needs` or unseen `waiting` (labrun_79e). A sweep needs another session's state
change, so when every other session is idle a dead row waits for the next one.
Where the start time comes from `ps` it has one-second resolution, so a pid
reused within the same second reads as the same process, and an entry whose
start time could not be read never detects a reused pid. A row posted before
the sweep was installed has no entry and waits out its retention. Two of these are accepted limits (Sam 2026-12-12, "accept both limits", in halcyon's session; recorded on nexus-9hs8z): a killed tmux server and a laptop crash or reboot leave the last rows until the 48-hour retention.

#### seen is Phase 2

From the hook's first release (Phase 2 Step 4), the post carries `seen` as the final block already knows it: true only when a turn ends in the focused pane (`claude-tmux-state` lines 220-223). The panel shows the seen split for those turns and waiting for the rest. Phase 2 adds the seen post, which covers a focus change with no state change (Gap 5).

Before Activation Step 6, the focus hook did not call the state script: line 110 of `~/.tmux.conf` set `@cc_seen` itself, guarded only by the waiting state (265-research-58, 265-research-74). The new call replaces that set: a call that ran after it would find `@cc_seen` already 1 and return. The waiting guard stays in front of the call, so a pane that is not waiting spawns nothing. Activation Step 6 (nexus-9hs8z.13, on Sam's go) changes that line to call the script's `seen` arm, which Phase 2 Step 6 adds with the pane id (`#{pane_id}`), and the arm does the flip. It reads `@cc_state` first and returns unless the pane is waiting, then reads `@cc_seen` and returns at once when the value is already 1, so a second focus posts nothing. Otherwise it sets `@cc_seen` to 1 and refreshes the client (`tmux refresh-client -S`) at once, as the hook it replaces does, then increments `@cc_post` as every spawn does and posts the row with `seen` true, carrying the pane's `@cc_state` and `@cc_since`. The no-tmux check at line 69, which reads `TMUX_PANE`, is skipped when `$1` is `seen`, because the focus call passes the pane id as an argument; the arm (line 248) needs tmux and that argument itself, and exits 0 without them. It finds the session as the helper paragraph describes, from `pane_pid` (265-research-59). A pane that is not waiting posts nothing and is not marked. A session with no name, or a pane with no valid `@cc_since`, posts nothing, but the pane is still marked seen and the client still refreshed. `~/.tmux.conf` is Sam's configuration; he gave the go on 2026-12-06 (265-research-23).

#### The cap path

A post refused by `max_live_rows` is dropped and logged. The next change of
that session rewrites its row, so one refused post costs at most one stale
state, not a lost history. This is why no reconcile notice is needed, unlike
RDR-264: each row carries the whole current state. A session's first post refused at the cap leaves no row for the panel until its next change, and the helper writes the refusal to `session_state_post.log`, as it writes every failed post (265-research-70).

#### Read admission

The `board-read` admission rule of RDR-264 Step 5 gains one subspace, `session/state`, next to the
two notice subspaces of RDR-264. Each entry is an exact subspace name (string
equality, not template resolution). `session/state` has no key restriction
beyond the template's, because the panel reads all sessions. The notice
subspaces keep RDR-264's `keys_pattern` rule. No `wait` carries `announce`,
which writes delivery rows (RDR-264). `BoardReadGuard` admits only GET on the memory
routes (265-research-8), so `AuthFilter` cannot judge a POST body. `TupleHandler`
must check each spec's subspace in the body, as RDR-264 splits it
(265-research-27).

This RDR amends RDR-264's Step 5 and lands after it. RDR-264's `/wait` rule is
that every spec names one of its two notice subspaces. This RDR extends it so
every spec names an admitted subspace. The panel uses one multi-spec `wait`
over the notice subspaces and `session/state`, within RDR-264's cap of two
parked calls per `board-read` bearer. Phase 1 Step 3 adds the subspace.

#### Writes from the hook are not refused

Unlike RDR-264's notices, `session/state` accepts writes from any tenant
token. The hook writes with the user's own token, and the template's readers
trust the row only as far as the tenant. A forged state can mislead a panel,
and nothing else; a forged `seq` can make a reader keep the wrong row. The
template's doc says "written by the session hook" and
does not say "the engine alone".

### Existing Infrastructure Audit

| Piece | Status | Source |
| --- | --- | --- |
| State computation | Exists | `scripts/claude-tmux-state` |
| Turn-change comparison | Exists at two sites | script, `bg` branch (line 133) and final block (line 215) (265-research-3, -34) |
| Replace on `keys+nonce` | Exists; a live row keeps `created_at` and `expires_at` | `TupleRepository.outReplace`, `writeReplace` (265-research-6, -24) |
| Literal template resolution | Exists | `TemplateRegistry.resolveIn` (265-research-14) |
| Board-read widening | Missing; RDR-264 Step 5 states the rule for its two subspaces | `BoardReadGuard`, `AuthFilter`, `TupleHandler` (265-research-8, -27) |
| Detached hook post | Missing; detach form verified on macOS | Spike (265-research-15); `perl POSIX::setsid` (265-research-18) |
| Session name | Exists | `holder.py` registry fields (265-research-11); identity optional, not looked up |
| `seen` post | Missing; Phase 2; Sam's go given 2026-12-06 (265-research-23) | Gap 5 (265-research-4), focus hook (265-research-17) |
| Dead-pane clear | Built at close as a sweep in `claude-tmux-state` (nexus-9hs8z) | Dead sessions |

### Decision Rationale

A replace on a per-session row is the smallest design that gives the panel
what it reads: one current row per session, a live-only set, and a cap that
counts sessions. It reuses the engine's replace. The one new rule is the clock
restart, and it applies only to templates that set `replace_restarts_clock`,
so no other template's order or backoff changes. The template is literal, so
it cannot collide with the board's templates. The read admission is one more
subspace in the rule RDR-264 Step 5 states.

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

Partly adopted (Sam 2026-12-13): the hook reads the board for open asks, in the
detached board read, and keeps the answer as a cache that its own Stop reads.
That makes `needs` follow the ask, which the hook alone could not do across
turns. The hook still derives every state and the engine derives none; the
rejection below stands for `working`, `seen`, `dead` and `held`.

Rejected. The engine sees asks and work rows, but not whether a turn is
running (`working`), whether a pane has focus (`seen`), or whether a Claude
process is alive (`dead`). The engine cannot see the tmux pane, so it cannot
derive those states. A hook is the only source with all of them.

### Alternative 4: Append-only per-change rows, the reader keeps the newest

Each change is a row with its own `seq`, under a 48-hour template, and the
reader keeps the newest row per session. This needs no clock flag and keeps the
wake. Declined. Every change adds a row, so the cap must cover
every change of every session over 48 hours. That count is not measured
(inferred), and a cap set too low refuses the newest changes, the failure
Alternative 1 already has. The reader also dedupes on every read.

### Alternative 5: The panel polls the row

The panel reads the row on a timer and needs no wake.
Declined. A timer sees a change only at its next read. A wait wakes on the
commit (265-research-25), so the panel sees a change when it happens.
labrun's panel needs a 60 s refresh, which a timer would meet (265-research-66); the decision rests on the wake. The flag stays whichever way the panel reads, because it is what makes retention run from the last change (265-research-24, 265-research-66).

## Trade-offs

### Consequences

- The panel reads the engine, not the laptop. A laptop that sleeps posts
  nothing. Its rows show their age after 12 hours (most also fade) and drop after 48.
- One row per session name makes the cap count names with a live row, per
  tenant: a name counts while its last change is within 48 hours (265-research-40). 300 such names is far above a laptop's concurrent sessions. The reader reads every
  live row in one `rd`. One `rd` returns at most 300 rows
  (265-research-26), so the cap is 300 (Technical Design). The session count
  is an estimate, not a measurement. A clear row counts for 600 s after its session ends (the clear post's ttl), so a name leaves the count 10 minutes after its end.
- The `board-read` admission rule gains one subspace. It is one more place
  a wrong rule can admit too much, so the admission tests cover it.
- A post costs the hook one detached process spawn per change, and with the opt-in off the helper ends at once after that spawn (265-research-55). With the opt-in off a change also pays the shell's ancestor walk and registry-file read, both before the spawn; they are bounded by the walk and one file read. Phase 2 Step 4 measured the
  hook's return time at 118 ms median, against 86 ms before the post (Performance
  Expectations).

### Risks and Mitigations

- **Detached post fails under the harness kill (A1).** Closed on macOS by the
  spike (265-research-15): the setsid form survives. Phase 2 Step 4 checks the
  return time. Linux is untested. Fallback: a long-lived helper, not designed
  here.
- **Two RDRs overwrite one admission rule.** RDR-264 and this RDR both edit
  `BoardReadGuard` and the `AuthFilter` check. Mitigation: this RDR amends the
  RDR-264 Step 5 rule and lands after it (Read admission).
- **A dead session lingers up to 48 hours.** Mitigation: the reader shows the
  age of a row past 12 hours and fades it unless it is `needs` or unseen
  `waiting`, which stay lit; the fade does nothing for those two states, which
  are the rows that ask for Sam, so a dead `needs` row stays lit until it is
  cleared or expires. The sweep (Dead sessions) clears a dead session
  while its tmux server lives. The risk remains for a killed tmux server, a
  laptop crash or reboot (both accepted, Sam 2026-12-12; the three below accepted, Sam 2026-12-13), a kill of the last
  tmux session or window (tmux exits with the records), a row posted before the
  sweep existed, and, until another session's next state change, any dead row
  while every other session is idle.
- **A session renamed mid-life leaves its old row.** The row is keyed by the session name, so after a rename the next post writes a new row and the old one stays until its retention expires, holding a slot of the tenant's cap meanwhile. Mitigation: none in this RDR; renames are rare and the old row ages out.
- **A wait longer than 48 hours drops off with no marker.** A row that expires
  while its session still waits is gone, and the reader cannot tell it from an
  ended session. Mitigation: the panel shows `since` on every row, and the
  48-hour window covers an overnight wait. A wait longer than 48 hours with no change is outside the window (inferred, not read).
- **Retries overwrite a newer post.** A retry is a late write, and the engine keeps the last write, so a retry that lands after a newer post overwrites it. Mitigation: before each retry the helper compares the pane's `@cc_post` with the counter it was given and skips the retry on a difference (Phase 2 Step 5 tests it). Residual: the check and the write are not atomic, so a retry that passes the check and lands after a newer post's write overwrites it until the session's next change.
- **A reader that asks for more rows than the read cap gets a silent clamp.** The engine clamps `n` to `NX_TUPLE_READ_MAX` (300 by default), and an ascending read carries no limit key (265-research-41). labrun's reader at 33b7976 asks for 500 (265-research-71). Mitigation: the reader passes an `n` of at least 300 (Technical Design), and labrun's 500 conforms.
- **`seen` is missing for a focus change with no state change until Phase 2 Step 6.** Mitigation: the final block posts `seen` from the hook's first release; Step 6 adds the focus-hook post. Sam
  gave the go (265-research-23).
- **An outage that covers the retries leaves a waiting row stale.** Each attempt that fails at once starts at 0 s, 5 s and 20 s, so an outage that covers those starts leaves the row stale. When each attempt runs to its 8 s deadline, the retries start at 13 s and 36 s and the last ends at 44 s. Either way, an outage that begins while the session waits leaves that row stale until the session's next change. Mitigation: none in this RDR.
- **Posts land out of order.** The engine keeps the last write, so a stale post
  can land after a newer one. Mitigation: each post carries `seq`, and the
  reader drops a row whose `seq` is lower than the highest it holds for that
  session. Residual: a running reader keeps the higher `seq` row it already holds, so when a lower-`seq` post is the last write, it shows a row the engine no longer holds until the session's next change. A reader that starts after the reorder sees only the engine's row, which is the lower one, until that change.

### Failure Modes

- **Engine unreachable**: the detached post fails silently. The pane keeps its
  tmux state, and the panel shows the last row, then ages it out.
- **Post fails**: the helper makes its three attempts and logs the failure once, to `session_state_post.log`. The next change of that session posts again; a later event that does not change the state does not repost. A row whose post never lands stays stale until that session's next change.
- **Cap reached**: a post is refused and logged. The next change repairs the row.
- **No engine or no credential under the account's config directory**: the helper sends no request and logs one line to `session_state_post.log`, which names the cause: no account home, or no saved `service_url` with a token it may carry, no local supervisor lease, or a data-token lease within the last 20% of its life (Sam 2026-12-10, ask rdr265-endpoint-trust option 1). An engine named only in the environment is not used.
- **Opt-in off**: the helper exits 0 after its re-exec, before any request (Technical Design, Opt-in).
- **Hook killed mid-post**: the row keeps its last value. The next change
  rewrites it.

## Implementation Plan

### Prerequisites

- nexus-kp0xx on develop (done, engine commit `1de72d4a2d`).
- RDR-264 Step 5 lands first. This RDR's Step 3 amends its Step 5 rule and
  lands after it.

### Minimum Viable Validation

One session, one replace, and one `rd` from a `board-read` token, against a
local engine. The panel is not needed for this.

### Phase 0: Spike (no code shipped)

Step 0.1: Done (265-research-15, macOS). A child started in its own session
(perl `POSIX::setsid`, then `exec`) survives the parent group's kill, and a
`nohup ... &` child does not. The hook's return time was not recorded here;
Phase 2 Step 4 measured it (Performance Expectations). Linux is not
covered. This closes Assumption A1 for macOS.

### Phase 1: Engine, tests first

Step 1: Template and registration. Test first: the template loads from the
list with `replace_restarts_clock` set, and the queue templates (`queue.yaml`,
`aspects.yaml`) load with it unset; `session/state` resolves as a literal; the
boot check passes (the claim
log is 180 days by default, which exceeds 48 hours). The template's name goes
on `TemplateRegistry.RESOURCE_TEMPLATE_PATHS`, which `TemplateDocLintTest`
checks against the templates directory (265-research-33). RDR-264's notice
template is on the same list. Step 1 also adds `replace_restarts_clock` to the top-level key set of `TemplateSchemaParser` (lines 25-26, 265-research-38), and the parser refuses the key at load on a template that is not `id_from: keys+nonce`, is `lock: true`, or has `take` enabled. The template's `doc` block gets an `example`, which `TemplateDocLintTest` requires (265-research-48). This RDR lands after RDR-264, so Step 1 moves the count pins `TemplateRegistryTest.java:100` and `:326` from seven to eight, because RDR-264 Step 2 moves them from six to seven (its line 1008; 265-research-37, 265-research-60, 265-research-82). `:114` counts the templates the registry loop examines (265-research-82). It is six today and moves with the count, to eight, unless RDR-264's implementer moves it first; RDR-264's text does not name it, and its bead was not read. Step 1 asserts the value each pin holds at implementation, plus one. `TupleRepository.java` is over its size cap (265-research-49), so Step 1 moves out of it at least as many lines as the flag's new class adds; `scripts/file_size_ratchet.py` checks the move. The check runs in report mode: it reports the change with its delta and fails only above Sam's alarm line (318,000 lines of total excess, AGENTS.md). The new field appears in the `registry()` output that clients read and in its template digest (`docs/tuple-space.md` lines 88-101), so Step 1 also updates `docs/tuple-space.md`: line 9, which names three consumers and says a fourth needs its own RDR (this RDR is that RDR), and the template count and table at lines 153 and 155 (265-research-61). The commit also gets a `## Unshipped` line in `docs/wire-contract-pending.md` (line 67), since it changes a shape clients read; whether the lint classes it as both-halves is not read.

Step 2: Replace semantics. Test first, against real Postgres. Two posts for one
session leave one live row. A live replace on a template with
`replace_restarts_clock` sets `created_at` and `expires_at`: a `wait` parked
with `since` at the cursor from before the replace wakes and returns the row
(the signal at `TupleRepository.java:916`, 265-research-25). A replace 40 h after the first post, on a template with the flag, sets `created_at` to the replace's `clock_timestamp()` and `expires_at` to that instant plus 172800 s; The test moves the first post's `created_at` and `expires_at` back by 40 h with an SQL UPDATE before the replace (no sleep). After the replace it asserts that `created_at` is later than the moved value, and that `expires_at` equals the row's own `created_at` plus 172800 s, both read from the row, so no clock is read after the replace. No hour probe is used. A second test posts with `ttl_seconds` 600 on the flagged live arm and asserts that `expires_at` equals `created_at` plus 600 s; the clear post's 600 depends on that arm honouring the caller's ttl (265-research-72).
A template without the flag keeps `created_at` and `expires_at` on a live
replace. A plain `out` with a changed body under the same nonce is refused.
The 301st live session of one tenant is refused, the 300 before it are not,
and a second tenant's post is accepted while the first is full (the cap is per
tenant, 265-research-16).

Step 3: Read admission, amending RDR-264 Step 5. Test first, on
`BoardReadGuard`, `AuthFilter` and `TupleHandler`: `board-read` may `POST`
`rd` and `wait` over `session/state` with no key pattern, and over each notice
subspace with its project pattern. A `wait` mixing a notice subspace,
`session/state` and `board/x` is refused with 403 naming `board-read`. A spec
with `announce`, a write, `/rdp`, `/out` or `/in`, and a subspace outside the admitted set, are refused. A third parked call by one bearer gets 429
`BoardReadParkCap` (RDR-264). The `session/state` subspace is added to the Step 5 rule of RDR-264 in one place.

### Phase 2: Hook, tests first

Step 4: The state script posts on change only, from each of its four post sites (bg, agentdone, final block, clear). The hook spawns the helper on each change whether or not the opt-in is on; the helper decides (Technical Design, Opt-in). Test first, with a fake helper executable (Test Plan): no spawn when the state is unchanged; one spawn per change from each of the four sites, and the final block's spawn carries `seen`; the clear spawn carries the session name, the pane id, state `clear`, and the ttl argument `600`, which only the clear arm passes; no spawn on the no-tmux path; no spawn for a session with no registry file, except a clear whose remembered `@cc_name` was found under a Claude pid that is the hook's ancestor, and no clear under a name whose pid is not. The test runs the hook with stdout and stderr as pipes; the return time was measured by hand and is recorded under Performance Expectations. The live check of the clear row is Activation Step B1, which runs after the engine release that carries the template.

Step 5a: audience, before Step 5, which imports the reader. Test first: the audience lint, `tests/test_audience_settings.py`, `tests/test_audience_subagent_rules.py` and `tests/test_settings_docs_lint.py` fail until the pins named in Technical Design move with the key. Move `_windows_profile_dir` (`_audience.py` lines 230-259) into `_audience_profile.py` in both copies, as `windows_profile_dir`, and leave `_windows_profile_dir` in `_audience.py` as a wrapper that imports it on first use, so `account_home` and `tests/hooks/test_audience_account_home.py` keep their names (265-research-77). Add the `SETTINGS` entry after `telemetry` (line 126), the reader beside `telemetry_enabled`, and the table rows of Technical Design. Move the pins that name the key set (265-research-80): the key order and the "fourteen" title in `tests/test_audience_settings.py:57-68`, the defaults at `:102` and `:106-108`, `tests/test_audience_subagent_rules.py:36` (`list(s)[-3:]` becomes `['telemetry', 'session_state_post', 't1_nudge']`), the expected-settings dicts at `tests/test_audience.py:72`, `:146` and `:172`, and the `docs/settings.md` row after `telemetry` (line 67). Each count is read at implementation.

Step 5: The post helper. Test first. The helper's own tests run against a local listener on port 0, with `_RETRY_DELAYS_S` set to zero and an attempt deadline (`_ATTEMPT_DEADLINE_S`) that the test shortens, so no wall-clock wait is needed. They cover: a 429 whose body is not the cap is retried; a 429 with `MaxLiveRowsExceeded` is not retried; another 4xx is not retried; a 5xx and a connection error are retried; an attempt that does not answer by its deadline is retried; no credential exits 0 with no request and one log line; the opt-in off exits 0 with no request. Also: an `EndpointUnresolvable` and a `CredentialRefused` each exit 0 with no request and no stderr line; a lease over non-loopback http sends nothing; a credential bound to another origin is refused with no request; the data-token lease is read at a 0.20 margin, passed as `pinned_endpoint(..., lease_margin=0.20)` (Sam 2026-12-10, ask rdr265-endpoint-trust option 1); the OpenSSL drop clears `SSLKEYLOGFILE` and `OPENSSL_CONF` before the first import of the helper; and a retry is skipped when the pane's `@cc_post` differs from the counter the post was given, for every state including clear. A newer spawn, a seen post included, makes an older helper skip its retry, also when both spawns fall in the same second. A retry goes ahead when `TMUX` is not set, when the pane has no counter, and when the pane or the server is gone. The clear body carries `ttl_seconds` 600 and no other body carries a ttl. Under Sam 2026-12-10, ask rdr265-endpoint-trust option 1, the endpoint tests set every endpoint, token, config-directory, `HOME` and proxy variable to a decoy engine and assert that the post reaches the account's engine and the decoy sees nothing, and that an account with no engine configured posts nothing; the `EndpointUnresolvable` and `CredentialRefused` cases above then read as `(None, None)` from `pinned_endpoint`. The retry tests run against a private tmux socket (`tmux -L`), as Step 6 does. The helper is started with the perl setsid form (or `os.setsid` as the fallback) with stdio on `/dev/null`. A test against the real engine asserts that the row lands, posted over `POST /v1/tuples/out` with `mode: "replace"`, the nonce `state`, and the body in Technical Design, The template.

Step 6: The seen post (Sam's go given, 265-research-23). Test first, against a real tmux server on a private socket (`tmux -L`). A focus of a waiting, unseen pane sets `@cc_seen` and posts `seen` true once; a second focus of that pane posts nothing; a focus of a pane that is not waiting posts nothing; a focus with no registry name posts nothing and still sets `@cc_seen`; every focus of a waiting, unseen pane refreshes the client once, right after the mark, with a name or without one, and a pane that is not waiting is not refreshed.

### Phase 3: Reader (labrun)

The panel reads `rd` once for the whole subspace (`n` at least 300, timeout 0, highest `seq` per session; labrun's 33b7976 reader asks for 500, which conforms, 265-research-71), then
`wait` for changes, and does a full `rd` every 60 s as a floor: a row whose `created_at` commits after the cursor has passed it is never returned by a wait from that cursor (265-research-44). RDR-264 takes a different floor for notices, a re-read of the last 60 s after each wake and an hourly reconcile (264 lines 97-101). This RDR has no reconcile notice, so its full read every 60 s is its only recovery for a missed wake (265-research-60). It drops `clear` rows, shows the age of rows older than 12 hours and fades them, except `needs` and unseen `waiting` rows, which stay lit (labrun-916r.25), and
drops rows past retention. Phase 3 keeps the row with the highest `seq` per session and drops a row whose `seq` is lower (Risks and Mitigations gives the residual). This phase is in labrun's repository, not nexus's. This paragraph is the contract labrun builds to (265-research-66). The `rd` timeout is 0, sent explicitly: a parked `rd` would take the second of the two parked waits RDR-264 allows a bearer, beside the notice wait; the 60 s floor, which runs at 60 to 95 s, and the `session/state` spec in the wait cover an empty subspace (labrun_79e, nexus-9hs8z.10). End to end on 2026-12-12 at 22:39:25Z, the board on chas (`lab-sessions` with `--states`, on since 16:26Z, labrun#267) showed session `wren` working, age now, with ten other live rows (labrun_79e, mailbox reply to wren, 2026-12-12).

### Phase 4: Activation

The engine release ships Phase 1. Sam cuts the release (releases are his).
The hook change ships in the nexus scripts. How the hook reaches a user's
settings was not read (A2).

Activation Step B1 (with Sam's go; it is his machine): after the engine release that carries the template is deployed, set `session_state_post` to `true` in his user `conexus.json` (265-research-75). Then the hand check on his laptop, against that live engine: (a) one state change of a live session produces a row in `session/state` in that state, which `rd` returns; (b) ending that session produces a row in state `clear`. Check (b) also tested the inferred claim that the registry file still exists when `SessionEnd` runs (265-research-59): it does not, so no clear was posted, and the clear branch now posts under the name the session's last post remembered (`@cc_name`, `@cc_pid`; nexus-9hs8z.12). The key and the checks together are the evidence for A2 on Sam's install.

### Day 2 Operations

A count of live `session/state` rows is the signal for the cap. The engine's
stats reads already expose it: `GET /v1/tuples/subspace_stats`
(`TupleHandler.java:236`) and the `nx tuple stats` command (`tuple_cmd.py:947`, handler at `:950`,
takes a subspace) (265-research-30, 265-research-61). Both need a tenant token; the `board-read`
scope does not admit them (265-research-8). Refused posts are not in that
census (inferred, not read).

### New Dependencies

None beyond the standard library. The post helper is stdlib Python. It imports `_interpreter` and `_endpoint_resolve`, both stdlib-only, and `_audience`, imported after the re-exec inside a `try` (265-research-53, 265-research-54, 265-research-56, 265-research-79).

## Test Plan

- Java integration tests against real Postgres, as the rules require. No
  mocks of the tuple store.
- Shell test of the state script with a fake helper that records its argv
  (Phase 2 Step 4). The test asserts at least one spawn in the change case, so
  an unwired post cannot pass as no post. The test against a real listener on
  port 0 is the helper's own (Step 5).
- Detach test, deterministic: the test copies the hook to `<tmp>/scripts/claude-tmux-state` and places a fake helper at `<tmp>/conexus/hooks/scripts/session_state_post.py`, so no environment variable names the executable; the fake records its session id and where fds
  0 to 2 point, then blocks until the test releases it. The test asserts that
  the session id differs from the hook's and that fds 0 to 2 are `/dev/null`.
  The hook must exit while the fake is blocked. A hook that waited would never
  exit, and the test's timeout fails it. The group-kill result stays the
  spike's (265-research-15); no wall-clock or `nohup` control test is added.
- Symlinked install: a second run calls the hook through a symlink, `<tmp>/bin/claude-tmux-state -> <tmp>/scripts/claude-tmux-state`, and the fake helper must still run, which tests the real-path loop (Technical Design).
- Opt-in: with `session_state_post` unset, the real helper makes no request for a change (Step 5); with it true in the user's `conexus.json`, it makes one request per change. A project file that sets the key has no effect.
- Admission tests on both `AuthFilter` and `TupleHandler` (Phase 1 Step 3).
- A non-vacuity check: the Phase 2 test fails if the script posts on an
  unchanged state.
- The dead-session sweep (added at close) is tested in `tests/scripts/test_claude_tmux_state_sweep.py` on real tmux servers with a fake helper: pane-gone, dead and reused pids, the timezone and locale of the start time, a same-name session elsewhere, the 30 s limit, the detach, and the four-entry cap. The Linux `/proc` branch is tested through a fake `/proc` root only.

## Validation

### Testing Strategy

Each phase's tests land before its code. The Phase 0 spike (265-research-15)
has decided the detach form on macOS; Phase 2 Step 4 records the hook's return
time.

### Performance Expectations

Expected before Phase 2: a hook returns in under 50 ms when the post is
detached. Measured in Phase 2 Step 4 (nexus-9hs8z.5, median of 15 runs): 86 ms
before the post was added and 118 ms after, so the post adds about 32 ms and the
hook's return is over the 50 ms expectation. The 32 ms is the spawn and the
shell's name lookup (inferred, not read); it is paid once per state change.
The dead-session sweep (Dead sessions, added at close) adds, measured the same
way (median of 15, three live entries, a blocked fake helper): about 20 ms per
state change when no sweep is due (the registry write and the sweep stamp
read), 45 to 75 ms when one is due (the stamp write and the detached launch;
the sweep itself runs detached, at most once every 30 s per tmux server and at
most four entries per run), and about 110 ms once per new session that starts
in a pane whose previous session died, where the old name's clear runs inline;
that last cost grows with the number of registry entries (inferred from the
code, not measured). The board read adds to the hook's own path only tmux
reads of its options (the cache at a Stop, and two more with a spawn when a
Stop starts a read), and a Stop's pane change is the same final block as before.
The read itself runs detached and costs `nx ask list --json` (about 4 s on
Sam's board, 2026-12-13), one `nx memory list` and one `nx memory get` per
registered session (about 0.4 s each), at most once per 60 s from the sweep and
once per 10 s from Stops. The
test asserts that the hook exits while the fake helper is blocked, not a
wall-clock bound. The detached post's bounds are the helper's 5 s socket timeout and its 8 s attempt deadline (Step 5).

## Finalization Gate

### Contradiction Check

Gap 5 says `seen` is missing. The hook (Phase 2 Step 4) posts the seen value the final block
already knows, so a turn that ends in the focused pane posts `seen` true. The
focus-hook step that Gap 5 needs is Phase 2, and the gap stays named until then.
The retention wording in Alternative 1 and the design agree.

### Assumption Verification

A1 is closed for macOS by the spike (265-research-15). A2 is read in part
(265-research-51). A3 is refuted (265-research-24, -25), and the design changes
it. A4 and A5 are assumed and inferred, and A6 is documented (265-research-20).
A1 is decided for macOS by the spike, and A3 is refuted, so neither needs a new
test here. A2 has the hand check in Activation Step B1 for Sam's install and no test for other users; A4, A5 and A6 have no test in this RDR. A5 is bounded only by the
engine's refusal of a blank key (265-research-31). The research entries carry the
classes.

### API Verification

The replace path, the literal resolution, the admission rule and the
template loader were read from source (265-research-5, -6, -8, -14). The
hook's call bounds were read from `mailbox_drain.py` (265-research-10). The
per-tenant cap was read from `enforceMaxLiveRows` (265-research-16). The
detach form was measured on macOS (265-research-15, -18). The replace field,
the stats routes, the template list test and the state script's write sites
were read (265-research-24 to -34).

### Scope Verification

One consumer (the midnite panel), one template, one template field, one
admission subspace in RDR-264's Step 5 rule, one setting key, one reader function in each audience copy, one block moved out of each audience copy (Step 5a), one hook and one helper.
The `seen` post is Phase 2, outside Phase 1; the dead-pane clear was added at close (Dead sessions). The
faded-row display is in the reader (Phase 3), outside this nexus RDR.

### Cross-Cutting Concerns

- **Both modes, local and cloud.** The engine and its templates are the same
  in both modes. The laptop's post path in cloud mode was not read (inferred).
- **Brief check.** Consumers: the labrun panel, through `rd` and `wait`; no
  other nexus code reads the subspace. Final order: the panel orders rows by
  `since` in its own code, after its own filter. Bounds: `max_live_rows` 300
  per tenant, the default read cap (265-research-26); the reader reads every
  live row in one `rd`; the detached post has no shared pool. State: the tmux
  pane options `@cc_state`, `@cc_post`, `@cc_name` and `@cc_pid`, and the pane options `@cc_needby` (the state a board need replaced), and the global options `@cc_reg_<pane>`, `@cc_sweep_at` and `@cc_sweep_end` (Dead sessions) and `@cc_need_<hex of session name>`, `@cc_board_at`, `@cc_board_lock`, `@cc_board_again`, `@cc_board_kick`, `@cc_board_off` and `@cc_board_end` (Board read), are written by the script; the helper writes no pane option, and the
  script's own comparison reads `@cc_state`; no cache in the engine,
  and a live replace on a flagged template sets the row's clock itself.
- **Recorded beside the design.** The tenant token is the security boundary.
  No row is trusted beyond the tenant (see "Writes from the hook are not
  refused").

### Proportionality

One literal template, one template field that a live replace reads, one
admission subspace, one setting key, one reader function, one block moved out of each audience copy, one hook change and one helper. The dead-session sweep added at close (Dead sessions) is the largest part of the hook change: a registry of global options and a detached sweep, about 400 of the script's 660 lines. The field is the one new tuple
rule, and it applies to one template. The design adds no notices and no new
table.

The flag is kept for retention. Without it a replace keeps the first post's `expires_at`, and a session live past 48 hours loses its row (265-research-24, 265-research-66). labrun's panel needs a 60 s refresh, not seconds (265-research-66); the wake comes with the flag.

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
   in the panel, because the hook cannot post it. The dead-pane clear was added at close as a sweep (Dead sessions).
3. **Closed (Sam, 2026-12-06; 265-research-23).** Sam said "yes, have the focus
   hook post seen". Phase 2 Step 6 may proceed.
4. **Closed (Sam, 2026-12-06; 265-research-22).** Sam said "48 hours is fine".
   The window is 48 hours (retention_seconds 172800), not 12.
5. **Closed (labrun_79e, 2026-12-06).** Identity is optional in the body. The
   hook does no lookup on a change, and the reader joins on the session name
   (265-research-20, 265-research-21).
6. **Closed (author, 2026-12-06).** The detach launches the helper under a bare `python3` (the bootstrap token), and the helper re-execs itself, after its OpenSSL drop and `sys.path` insert, under `_interpreter.resolve()` (Technical Design), the pattern `mailbox_drain.py` uses (265-research-39). The other form, computing the interpreter path with a second Python run in the hook, costs a process on every state change and is declined.

## Revision History

- 2026-12-06: Draft created from labrun's design (T2) and source reads of the state script, the tuple templates, the repository write paths, the board-read guard and the drain hook.
- 2026-12-06: Revised after labrun_79e's review and the detach spike (265-research-15). Retention 48 h from the last post; faded and dropped rows; identity optional; seen moved to Phase 2; the detached post uses the perl setsid form with a 5 s bound; the cap is per tenant.
- 2026-12-06: Gate round 1 — BLOCKED (2 Critical, 5 Significant, 2 ship-blocker(s)); blob `39f4254e5e24`; critique `nexus_rdr/265-gate-critique-2026-12-06-r1`.
- 2026-12-06: Gate round 2 — PASSED (0 Critical, 3 Significant, 0 ship-blocker(s)); blob `363b501f752a`; critique `nexus_rdr/265-gate-critique-2026-12-06-r2`.
- 2026-12-06: Gate round 3 — PASSED (0 Critical, 2 Significant, 0 ship-blocker(s)); blob `42e6b32c2405`; critique `nexus_rdr/265-gate-critique-2026-12-06-r3`.
- 2026-12-06: Accepted (Sam, ask rdr265-accept option 1). Residual dispositions: all 7 gate residuals to epic nexus-9hs8z, folded into phase-step beads by the planning chain.
- 2026-12-10: Endpoint pin (Sam, ask rdr265-endpoint-trust option 1): the helper resolves its endpoint and credential through `pinned_endpoint` as the telemetry senders do, and the launcher starts it through `env -i` with an allowlist (28081e92a1). Phase 2 wording amended to the reviewed code under grant 3 (545385f432, 4a09dd6292, 781658d7c4).
- 2026-12-12: Activation B1 check (b) refuted 265-research-59: the registry file is gone at `SessionEnd`. The clear posts under the remembered `@cc_name` when `@cc_pid` is the hook's ancestor (cf872d2663). The reader's fade rule amended to labrun's merged reader (52af469680).
- 2026-12-12: Close amendments under grant 3 (close critique `nexus/critique-81de6bde33-nexus-9hs8z-2026-12-12-r1`): the measured hook return time, the Test Plan's spawn test, the rd timeout 0 and the live-row record, the Activation Step 6 attribution, the stale RDR-264 row, and the dead-pane clear. The two `docs/wire-contract-pending.md` entries for this RDR's engine commits (1871366195, e47885d480) still read `engine-service-vNEXT`; the release skill's Step 4b moves a release's entries to `## Shipped` in its release commit, so the next conexus release moves them.
- 2026-12-13: Sam via labrun_79e: any open ask turns the session red, blocking or not, and it stays red across turns until the ask is answered or removed; holds stay yellow; working shows working; sessions file real asks. The board read (nexus-9hs8z) implements it; the RDR text amended to the reviewed code under grant 3.
