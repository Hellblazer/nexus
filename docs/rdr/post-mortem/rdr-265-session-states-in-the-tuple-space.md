# RDR-265 post-mortem: session states in the tuple space

## What the RDR set out to do

Sam's tmux panes show each Claude session's state (working, waiting, needs
attention, done), but only on the laptop: the `claude-tmux-state` hook kept
the state in tmux pane options and nowhere else. labrun's board panel, which
runs on chas, could not show it. The RDR put each session's current state in
the engine's tuple space as one row per session, written by the hook and read
by the panel. A post could not slow the session it reports, the row had to be
a current value (not a log the reader must reduce), the board-read token had
to be able to read and wait on those rows, and the `seen` flag, which changes
without any Claude hook event, had to reach the row too.

## Implementation status

Implemented. All thirteen beads under epic nexus-9hs8z are closed.

- Engine (Phase 1): the `session/state` template, a `replace_restarts_clock`
  flag so a live replace restarts the row's clock, and board-read admission
  for `rd` and `wait` on `session/state`. Shipped in engine-service-v0.1.210.
- Hook (Phase 2): `claude-tmux-state` spawns a detached post helper
  (`session_state_post.py`) on each state change, behind the user setting
  `session_state_post`; the focus hook's `seen` arm posts too.
- Reader (Phase 3): labrun's panel reads the rows (labrun-916r.25, labrun#266),
  on with `--states` on chas since 2026-12-12 16:26Z.
- Activation (Phase 4): on Sam's install since 2026-12-12. Check (a) passed at
  15:05Z (a waiting row posted on a state change). Check (b) passed on its
  second run at 22:34Z: ending a session turned its row from `working` to
  `clear` with a 600 s ttl.

## What diverged

**The session's name is gone by the time it ends.** The design posted the
`clear` row at `SessionEnd` under the session name read from Claude's session
registry file (`~/.claude/sessions/<pid>.json`). Research items 59 and 65
inferred, without reading it, that the file still exists when `SessionEnd`
runs. It does not. The first run of check (b) posted nothing: the hook found
no name and returned before starting the helper, so an ended session's last
row would have stayed lit for the full 48-hour retention. The fix
(nexus-9hs8z.12, develop 52af469680) has the hook remember the name in a pane
option (`@cc_name`) on every post, with the Claude pid that posted it
(`@cc_pid`). The clear uses the registry name when the file is there, and
otherwise the remembered name, but only when `@cc_pid` is an ancestor of the
hook process, so a name left by another Claude in the same pane is never used.
The RDR's section "Clear is a value, not a delete" was amended to match.

**The helper's environment and endpoint were tightened after review.** The
design started the helper with the hook's environment. Review of the endpoint
pin (Sam's option 1 on `rdr265-endpoint-trust`) moved the helper onto the same
pinned endpoint and credential path the telemetry senders use, and the
launcher now starts it through `env -i` with an allowlist (HOME from the
account database, a fixed PATH, TMUX, the locale names, TERM). A denylist was
tried first and missed loader variables such as `LD_AUDIT`.

**The dead-pane clear was deferred, then built at close.** The RDR labelled
it "Phase 2, not required", and Phase 2 closed without it, so a session that
died without `SessionEnd` kept its last row lit for 48 hours. The close
critique caught the label. A tmux `pane-died` hook was built first and dropped:
tmux fires it only with `remain-on-exit` on, an explicit `kill-pane` fires no
hook, and its liveness check raced a Claude still exiting. What shipped is a
sweep in the state hook. Every post records `<pid> <start time> <name>` in a
global tmux option keyed by pane, and a detached sweep, at most once every
30 s, posts `clear` for entries whose pane is gone, whose pid is dead, or whose
pid was reused. Two review rounds found three ways the first versions cleared
a live session or missed a dead one: a start time read in the pane's timezone
and locale, a same-name resume in another pane, and a reused pid shielded by
its own pane's options. Each was fixed with a test that failed first. The
first two fixes were confirmed by a second review pass; the last (5f56dd0e7c,
the reused pid) was verified by the orchestrator only, by its tests and a
mutation check, with no independent review. Five paths stay uncovered. Sam
accepted two on 2026-12-12: a killed tmux server, and a laptop crash or reboot.
Sam accepted the other three on 2026-12-13 at the close: a kill of the last tmux session or window (tmux exits
with the records), rows posted before the sweep existed, and any dead row while
every other session is idle, since the sweep runs only after another session's
state change. In each, a dead `needs` or unseen `waiting` row stays lit, because
the reader's fade exempts those two states, until it expires at 48 hours.

**The reader's fade rule changed.** The RDR said a row older than 12 hours is
faded. labrun's reader, as merged, shows the age past 12 hours but keeps `needs`
and unseen `waiting` rows lit, because those are the ones that ask for Sam.
The RDR was amended to the merged reader (develop 52af469680).

**Phase 2 wording was amended to the reviewed code** (develop 545385f432,
4a09dd6292, 781658d7c4): the user-key loop edit, the lazy audience-profile
wrapper, where the seen arm sits, the `@cc_post` race, the retry with no TMUX,
the log line when no credential is found, and the 40-link cap in the
helper-path sketch.

**Two more unread edges.** The hook's return time was expected under 50 ms
and measured at 118 ms (86 ms before the post); the RDR records the miss. And
`SessionEnd` was assumed to fire once per session; it also fires on `/clear`
and `/resume`, so the row clears there as the tmux dot does, and the next state
change posts it again. The detach (A1) is still untested on Linux; live posts
on Sam's macOS install show it works there.

## Drift classification

| Divergence | Category |
|---|---|
| Registry file gone at `SessionEnd` | Unvalidated assumption |
| Helper environment and endpoint pin | Missing cross-cutting concern |
| Fade rule | Over-specified code (the reader's rule belonged to the reader) |
| Phase 2 wording | Framework API detail |
| Dead-pane clear deferred under a closed phase's label | Deferred critical constraint |
| Start time read in the caller's timezone and locale | Unvalidated assumption |
| Hook return 118 ms against the expected 50 ms | Unvalidated assumption |
| `SessionEnd` also fires on `/clear` and `/resume` | Unvalidated assumption |

## For the next one

A claim about what exists at a lifecycle edge (shutdown, exit, a hook that
fires as something is torn down) is an assumption until a run at that edge
reads it. Research 59 was marked inferred, and the plan put the check in
activation, which is the only reason the miss was found by a hand check and
not by Sam noticing stale rows two days later. Put that kind of check in the
first phase that can run it.
