Part 2 of 3 of orchestration
This part ends with the line `Next: full-skill-3.md`. If this output begins with `Warning: truncated output`, or does not end with that line, it was cut: stop, and read the file again in line ranges.

## VERIFY Line Convention (MANDATORY)

Every implementation or review hand-back ends with a machine-checkable VERIFY block, one line per claim, never prose (hand-backs can arrive on time and still make false claims: a report can state a change that was never made, and a gate record can omit the one test that would have caught the defect. Delivery was never the gap; verification was).

Three line shapes, any number of lines, in any order:

```
VERIFY: commit=<sha>
VERIFY: <exact command> => rc=<code> <count> passed
VERIFY: t2=<project>/<title>
```

- `commit=<sha>` names the sha the change actually landed on — never "will land on" or a branch name.
- `<exact command> => rc=<code> <count> passed` names the command verbatim (copy-pasteable, not paraphrased), its exit code, and the count it reported.
- `t2=<project>/<title>` names a T2 write-back the orchestrator can `memory_get` to confirm.

An agent with nothing checkable to claim (a pure read, a recommendation with no code touched) says so explicitly rather than omitting the block, so an absent block is never silently indistinguishable from "nothing to verify."

The orchestrator re-runs each reported COMMAND once per round, before accepting the round — it never trusts the reported count. Reading the command line and re-running it yourself is the orchestrator's own job: a fabricated `rc=0 12 passed` line for a command that was never run, or a real but too-narrow command that would not have caught the regression it claims to verify, both read identically from the report alone.

A run that was disturbed (a peer deleted its temp directory, a process under it was killed, a shared path vanished) is killed and rerun clean; its numbers are never quoted, and the hand-back says it was disturbed.

## Review Gate (caller side, MANDATORY on every implementation)

The reviewers do not dispatch each other and the developer does not commit unless its brief tells it to, so you drive the gate. Do not stop at the developer's return.

1. **State the acceptance bar** in the relay's Context Notes before either reviewer runs: "Ship when <X>." X is the condition that ends the gate, never "no criticals" (unfalsifiable). Example: "Ship when an upgrade cannot wedge an install."
2. **Run both reviewers**; they catch mostly different things (over 10 paired reviews a quarter of the findings were shared). `code-review-expert`: line-level bugs, security, missing edge cases, convention violations. `substantive-critic`: unvalidated assumptions, silent scope reduction, vacuous test assertions, spec-vs-implementation drift. A clean code review never excuses skipping the critic.
3. **Round 1 is a full review and reports everything**: recall is the reviewer's job, triage is yours. In the Verdict block `ship_blockers` is the reviewer's answer to the bar: 0 means it ships, whatever `outcome` says. `outcome` and `significant_count` describe severity, so `partial` with `ship_blockers: 0` is a ship with follow-ups. Triage each finding as a ship-blocker against the bar, or a bead. Never both, never undecided, never re-litigated by a later round.
4. **Round 2 only if a ship-blocker was fixed**: ONE confirmation pass per reviewer (template below), never a second full review. Each reviewer's confirmation is its own T2 record, which you store from the reviewer's `## Gate record` section (a Codex reviewer writes none): pass `role` (`code-review-expert` or `substantive-critic`) to `gate_record`, so the two titles differ and both stay readable. Round 3+ needs the human to ask for it by name (§ Review Rounds). Dispatch the confirmation pass as soon as the fix is committed, naming that sha; do not wait for the fix's tests. The two run together and judge the same sha, and the gate ends when the confirmation is clean and the tests are green on it. A red test means another fix, which runs its own targeted tests; the confirmation is repeated only when that fix touched code the confirmation read (a test-only fix falls under step 5). A confirmation verdict on an older sha does not carry to a newer one. A fix round reruns its reds and the tests that the diff since the reviewed commit selects, not the whole suite or the whole affected set: the tests your project's affected-test selector names for that diff, or the touched modules' tests where it has none. The full affected run (the full suite where the project has no selector), and any full suite the project requires, runs once, on the tree you will push or merge; a red there is fixed like any other finding, and that run repeats on the new tree.
5. Test-only, comment-only and prose-only fixes do not re-enter review, EXCEPT a test change that weakens, removes or vacuates an assertion: that changes the gate and re-enters as a behavioral fix.
6. **Answer a finding in the product, not with a new check.** A finding is answered by fixing the behaviour and adding a behaviour test of the product, never by a new check. A new accounting check (a check of the repository, not the product: a count, size, list or exact text of files) lands in report mode (it reports instead of blocking routine pushes; a numeric one fails only past its alarm line), with an owner, the incident it answers and, if it has a numeric value, an alarm line (the value past which it fails). Any new check, gate, census or lint pastes its first live run into its bead before close, with the counts it examined and skipped, so a pass over unexamined input shows.
7. **Commit only after both reviewers are clean**: explicit paths, never `git add -A`, bead reference, then close the bead.
8. `test-validator` follows when coverage needs verifying; not automatic after Ship.

**Effort.** `code-review-expert` defaults to medium; pass `reasoning_effort: "high"` for cycle-level or architectural diffs.

**First-pass reviewer brief.** Friendly relays return friendly reviews, so name what to suspect:

- Suspect categories for the diff class: ordering/race for concurrency, lock scope for transactions, vacuity for tests, handshake/boundary shapes for APIs, silent fallback for error paths.
- The locked spec (RDR `## Decision`, plan, phase boundary), so both check implementation against spec, not style.
- What was NOT changed on purpose, so scope creep is flagged instead of recommended.
- Verification already run, so the reviewer checks claims instead of re-running suites.
- Destroys, where the diff touches a path, a value consumers derive from, or a plan: any consumer that deletes something derived from what moved (a `rmtree` of a moved printed path's parent once wiped a laptop's `TMPDIR`); what the plan destroys, not only what it produces (a plan that listed its costs and missed the accidental serialisation it removed); and a long walk or batch that emits no progress, which reads as hung and gets duplicated.
- Every added or modified test rated CAN FAIL or CANNOT FAIL, with the concrete production edit that would turn it red.

**Confirmation-pass brief.** It names the findings under confirmation and asks whether each is closed. It does not name new suspect categories or ask the reviewer to pressure-test, enumerate paths or find what was missed; those instructions manufacture findings on any artifact.

```markdown
## Relay: code-review-expert — CONFIRMATION PASS (round 2 of at most 2)

Confirming these findings, and nothing else:
  1. <finding, verbatim from round 1> — fixed at <file:line>

For each: emit CONFIRMED-CLOSED or NOT-CLOSED with the evidence line.
Do not open new attack axes. Observations outside this list go in a final
"For beads" section, one line each; they are never grounds for another round.
ONE exception: a defect INTRODUCED by the fix under confirmation that is
ship-blocking. Report it as a Critical and name the fix line that introduced it.
```

## Implementer and Debugger Dispatch

**Implementer brief checklist.** A brief that says only WHAT to change leaves these to the reviewer, and each cost a fix round when omitted. Answer them in the brief, or write `UNKNOWN: resolve first` and the agent resolves it before its first edit:

1. **Consumers.** Every caller and consumer of what changes, including any consumer that deletes something derived from it (grep for them before the first test run, and run any test that deletes a computed path under a throwaway `TMPDIR`), and which of them filter, re-rank or page after it.
2. **Final point.** Where the output's real final order or display is decided (after boosts, caps, paging), and that the change acts there, not on a proxy.
3. **Modes.** Behaviour in each mode the code runs in, and which was measured. A mode nobody measured is measured first or left unchanged.
4. **Bounds.** Which pool, permit, memory or thread limit the change draws on, and its size against that limit on small and large boxes.
5. **State.** Every cache or shared state touched, who invalidates it, the invalidate-versus-in-flight-fill race, the first-write and empty cases, the test reset hooks.
6. **Destroys.** Name what the action destroys, not only what it produces: a push produces a commit and can cancel or replace a verdict someone is waiting on, a branch switch can revert a peer's uncommitted files.

**Git in the brief.** The guard judges a subagent's git from the primary checkout, so the brief gives the worktree root (made before dispatch), the one git shape and who pushes: [reference.md](./reference.md) § Git in an implementer brief.

**Worktree base commit.** A dispatch into a worktree may not start at the primary's `HEAD`, so a dispatch whose work depends on a particular commit names that commit in the brief and has the agent check it first (`git merge-base --is-ancestor <commit> HEAD`), or the orchestrator creates the worktree at that commit (`git worktree add <path> <commit>`) and points the agent at it.

**Shared-host clauses.** Every developer, test or debugger brief that touches a test host or the laptop carries these four, verbatim or tightened, because the agent cannot infer them and a stop message arrives after the script has started:

- Delete only paths your own commands created and recorded, by exact name; use your own directory (`~/tmp/<owner>/`), never a shared filename prefix; never delete by glob or by modification time.
- No `pkill`, `killall` or `kill $(pgrep ...)` anywhere, the laptop included; signal only a pid you started yourself (from your own `$!` or background task id), found by its parent pid, after checking its parent and its working directory (`ps -p <pid> -o pid,ppid,args`, `lsof -a -p <pid> -d cwd`), never one picked out of `ps` by its command line.
- Run a real hook verb (`nx-hook`, a hook entry's `main`, `session_start`) only inside pytest or with `HOME` and `NEXUS_CONFIG_DIR` both pointed at a scratch directory; measure hook output through `render_session_start`.
- Scan only the exact roots your run wrote to, depth-bounded on shared roots; when a bead or RDR says to scan a whole home or volume, narrow it and correct its text.

**Debugger.** Defaults to high; pass `reasoning_effort: "medium"` for a single failure with a clear stack trace. Conexus agents do not get the shared Serena (their frontmatter denies it; a 30-day count found 4 uses in about 2,900 conexus-agent runs), so do symbol-level tracing with `$conexus:serena-code-nav` in the main session and put what it finds in the relay. Pass a failing test's error, hypotheses and what was tried in the relay.

**Developer effort.** A mechanical bead goes to the same agent (`developer`, or `worktree-developer` for a worktree dispatch) with `reasoning_effort: "low"`. Mechanical means all of: the brief names every file to edit by path, says what changes in each, adds no new file, and leaves no design choice (no `UNKNOWN` above). Typical cases are a rename, a string or doc edit, a version bump, a frontmatter flip, or a pin update the brief spells out; a test pin or ratchet fix whose fix still has to be found is not mechanical. Everything else keeps the agent's own model. Label the bead `dev-effort:low` or `dev-effort:medium` at dispatch so the two can be compared on completion and review rounds. A Low-effort developer whose work fails a review round is re-dispatched on Medium-effort, not retried on Low-effort. Either Medium-effort re-dispatch, after a failed round or after the debugger, also gives the bead `dev-effort:redispatched`. An `ESCALATION: Debugger Required` from a Low-effort developer follows the escalation rule below like any other; the developer re-dispatch after the debugger resolves runs on Medium-effort.

**Developer escalation.** If the developer returns `ESCALATION: Debugger Required` (scan for `<!-- ESCALATION -->`), its circuit breaker fired. Do not re-dispatch the developer. Guard first: `scratch(action="search", query="circuit-breaker-fired-for-<bead>")`. If found, this is the second firing: stop and report to the user that the debugger's fix did not hold and human investigation is needed. If not found, write that scratch entry (tag `escalation-guard`), then dispatch the debugger with the escalation's Failing test, Error, What I tried, Hypothesis and Diagnostic suggestion fields plus scratch entries tagged `failed-approach`. When it resolves, re-dispatch the developer with the debugger's one-sentence root cause, the files it touched, and "do not retry approaches listed under scratch tag `failed-approach`".

**Link context.** When the work references an RDR or bead, seed T1 scratch tag `link-context` before dispatch so patterns the agent stores to T3 auto-link (`$conexus:catalog`). Skip for ad-hoc work.

## Review Rounds (MANDATORY)

Before each reviewer dispatch, write the round marker:

```bash
nx scratch put "review-round bead=<id> n=<N> bar=<the acceptance bar, one line>" --tags "review,<id>"
```

Include `round N of at most 2` in the reviewer's brief (the cap is the `code-review` contract in the nexus wheel's `review-rounds.toml` table; plan audits and RDR gates have their own contracts there). A reviewer that knows
it is a confirmation pass behaves like one (see § Review Gate above, confirmation-pass brief). N >= 3 requires the human to have asked for it in this
session, by name; record the ask in the marker (`asked-by=human`). An
orchestrator may not self-authorize round 3, with ONE carve-out: a
ship-blocking defect INTRODUCED by the fix under confirmation (the
Confirmation Pass exception) may receive exactly one orchestrator-authorized
extension pass verifying that defect's fix, recorded in the marker as
`ext=fix-introduced`. The extension does not renumber the episode; anything
beyond it is round 3 and needs the human.

Counter-metric that travels with this bound (measured on the review
ratchet's history test): findings per round must
RISE while rounds per bead FALL. If both fall, the bound is suppressing
recall; about 20% of historical later-round Criticals were pre-existing
defects a confirmation-scoped pass would not have found. Revert to
full-review rounds and surface it, rather than celebrating the speed.

## Scope Discipline (cross-reference)

See [${PLUGIN_ROOT}/resources/agent-shared/CONTEXT_PROTOCOL.md](../../resources/agent-shared/CONTEXT_PROTOCOL.md) § Scope.
Deliver at the scope intended: a plan or bead graph is a record of intended
work, not a standing order; goal-met is a stop, not a license to continue; a
blast radius exploding mid-flight (more than about 20 tests broken by one
change, or a repair fleet forming) is a stop-and-surface point; narrowing
without a DEVIATION line is still silent scope reduction. Applies to every
dispatch below.



Next: full-skill-3.md
