---
title: "The subagent git guard decides by resolved target: protect the primary checkout and shared state, allow the rest"
id: RDR-260
type: Architecture
status: accepted
priority: high
author: Hal Hildebrand
reviewed-by: self
created: 2026-11-28
accepted_date: 2026-11-29
related_issues: [nexus-3c92m, nexus-5y47c, nexus-s88vq, nexus-sby49, nexus-0l6zh]
related: [RDR-184, RDR-259, RDR-258]
---

# RDR-260: The subagent git guard decides by resolved target

> Revise during planning; lock at implementation.
> If wrong, abandon code and iterate RDR.
> Prose: see REGISTER.md beside this template. Write for a smart reader who
> may not know the jargon; define terms on first use; simplified, never
> simplistic.

Terms. **conexus** is the Claude Code plugin this repository ships. A
**subagent** is an agent the main Claude Code session dispatches; Claude Code
marks its tool calls with an `agent_id` in the hook payload, and the main
session's calls carry none. The **subagent git guard** is the PreToolUse hook
`conexus/hooks/scripts/routing/subagent_git_write_requires_orchestrator.py`,
which reads each subagent Bash command before it runs and may deny it. The
**primary checkout** (the primary) is a repository's main worktree, the
directory whose `.git` is a real directory; every `git worktree add` makes a
**linked worktree** that shares the primary's object store, refs, stash and
config. In nexus the primary keeps `develop` checked out and no session edits
it (AGENTS.md, worktree rule 3). **Shared state** is what every checkout of a
repository reads: refs, `refs/stash`, the common `.git/config`, the worktree
list, submodule and LFS storage, and the object store's reachability. **gh**
is GitHub's command-line client and **hub** an older git wrapper; both can
move a checkout's HEAD. The guard's modes come from the `subagent_git`
setting (RDR-259): **seatbelt**, the default, denies a short list of
unrecoverable forms; **strict** runs the full rule; this RDR adds **target**.

## Amendment 2026-12-20: the target and strict modes are deleted

Approved by Sam on 2026-12-20 (T2 `nexus/sam-ruling-delete-target-strict-guard-2026-12-20`). Bead nexus-h0krx.3.

**Change.** The guard has one mode, the seatbelt. The `target` rule, the proximity scan that `strict` ran, the segment
admission module, the soak oracle and the soak report script are deleted. This replaces Phase 3, which would have deleted the scan
and kept `strict` as a name for the target rule. Decision 3 no longer holds.

**The setting.** `subagent_git` stays a key with one legal value, `"seatbelt"`, which is also its default and the value
a bad one falls to. A file that still says `"strict"` or `"target"` is reported as a settings problem that names the
removal: the session notice shows it and `nx settings check` exits 1. The seatbelt applies.

**What a user loses.** A project or user that had set `strict` or `target` no longer has subagent writes in the primary
checkout blocked, only the seatbelt's short list. A settings file that cannot be read used to force `strict`; it is now
reported and its keys fall to their defaults. A seatbelt module that cannot be imported used to bring in the full scan;
the guard now records a hook error and passes the command.

**What stays.** `advice_block` still combines the working tree, the copy at `HEAD`, the checkout a command runs in and
the user file, so the `HEAD` read stays. `.config/nexus/remote-test-hosts` has no effect, and `nx settings show` says so.

**Going back.** Revert the deletion and release. The amendment of 2026-12-19 says when to reopen the question, and to
test a `git` wrapper before any more text rules.

Sections below that describe `target`, `strict` or the soak are kept as the record of what was built and tried.

## Amendment 2026-12-19: nexus returns to the seatbelt

Accepted by Sam on 2026-12-19 (T2 `nexus/sam-ruling-rdr260-seatbelt-only-2026-12-19`).

**Change.** nexus sets `subagent_git` back to `"seatbelt"`, row A retires, and Phase 2's soak ends without a pass.
A report-only check tells a session when the primary is no longer a clean `develop`.

**Why.** Row A cannot meet its own bar, and what it protects is mostly recoverable.

| Measured on nexus subagents | Row A (8.10.7) | Seatbelt alone |
| --- | --- | --- |
| Denials in the failed soak, 2026-12-17 to 2026-12-19 (replay) | 144, about 70 a day | 4, about 2 a day |
| Denials a day over the 30 days to 2026-12-18 (replay) | 124, inflated (see below) | 3.9 |

- The soak's bar is under 10 denials a day. Row A with two more fixes (unquoted variables in reads, a trusted `cd`)
  still leaves about 26 a day.
- Of the 28 denials in the soak outside the two largest causes, 7 were correct, all routine: `worktree remove --force`
  three times, `fetch --tags` twice, `update-ref -d`, and a fast-forward. The seatbelt stops 4 of those 7.
- The analysis of 2026-11-30 (T2 `nexus/analysis-subagent-git-guard-necessity-2026-11-30`) found no recorded incident the
  guard had prevented, and that its real catches were all recoverable.
- Row A reads shell text before the command runs. Each fix adds a reading rule, and reading rules have had holes:
  8.10.7 allows `git log --decorate-refs -- --output=<file in the primary>`.
- The 30-day figure for row A counts commands whose worktree has since been deleted, which replay as denied.

**What subagents can do again in the primary.** `add`, `commit`, `switch`, `checkout <branch>`, `merge`, plain `push`,
`fetch` and `worktree add`. In the 30 days, about 80 such commands aimed at the primary would have passed the seatbelt
(of 151 row A denied there). 14 were `git checkout --detach`, run by subagents that started in the primary: about one
every two days. Each would have moved the primary off `develop`, and changed its files, under every session rooted
there. `git switch develop` undoes it. This is the main cost of the change. No `add` or `commit` written plainly against the primary was among them;
one that reaches it because a `cd` failed is not counted here.

**What the seatbelt still stops.** Force and destructive pushes, branch and stash deletion, `worktree remove --force`,
history and reflog destruction, dangerous config writes, and `checkout -- <file>`, `restore`, `reset --hard`, `clean`
and `stash` when the checkout has something to lose.

**The check.** `scripts/git-push-develop.sh` gets one step after `PUSH_OK`. It reads the primary and prints a warning when
HEAD is not on `develop`, or when a tracked file is staged or modified, with the command that shows it. It never refuses
a push and never repairs anything. It needs no plugin release. It sees a problem only at the next push, so a change made
and undone between two pushes is missed.

**Steps, each its own commit:**

1. Add the check, with tests.
2. Set `"subagent_git": "seatbelt"` in `.nexus/project.json`. A session picks it up when the primary is fast-forwarded,
   with no plugin release. The strictest project copy wins, so a command run from a worktree whose copy still says
   `target` stays under row A until that worktree takes develop.
3. Close nexus-h0krx.2 and nexus-h0krx.8 as ended without a pass. Drop the unmerged row A work on
   `fix/h0krx-readonly-words`.

**Not part of this.** Deleting the `target` and `strict` code (about 4,900 lines of rule, 3,800 of target modules, and
their tests) removes public setting values, so it is a separate decision. Until then `target` stays available, with the
hole above open in it.

**Going back.** Revert step 2. Reopen the question if the check reports a subagent's write in the primary that cost work,
or more than one unexplained primary change in a week. If a block is wanted then, test a `git` wrapper that judges the
real arguments and directory when git runs, before any more text rules.

## Amendment 2026-11-30: row A only

Sam ruled that this RDR shrinks to row A (T2 `nexus/sam-ruling-rdr260-row-a-only-2026-11-30`, "go with A"). `subagent_git:
"target"` means **the seatbelt plus row A**: a subagent may only read the primary
checkout with git, and any git write aimed at the primary is denied (a closed
read-only list, fail closed). Everything outside the primary is allowed. The basis is
the necessity analysis (T2 `nexus/analysis-subagent-git-guard-necessity-2026-11-30`: the guard's catches were all
recoverable, its false-denial share was at least 96%, and it was present for two
damaging incidents and stopped neither), the propagation test (T2 `nexus/test-native-isolation-subagent-propagation-2026-11-30`: Claude
Code's native isolation reaches non-isolated subagents for file-tool writes and for git
aimed at the main checkout, but only when the session itself is isolated, and not for
plain shell writes), and the retirement of `strict` (T2 `nexus/sam-ruling-retire-strict-guard-2026-11-30`).

What is built, and what is not:

| Part | Status |
|---|---|
| Row A: a target that is the primary, off the closed read-only allowlist, with the resolver (real paths, symlinks, `-C`, `env -C`, `--git-dir`, `--work-tree`, `GIT_DIR`, `GIT_WORK_TREE`, `GIT_INDEX_FILE`, `cd` chains, a link made by the same command, `HOME`), unresolvable counting as the primary | built |
| The seatbelt (`_user_git_seatbelt.decide`), run first under `target`, judged from the payload cwd | built, as it is today |
| The failure path (FAIL): a parse failure, a git that cannot be run or hangs, or an error in the rule, denies a command that has a git word | built |
| The soak oracle, the Git row of the SubagentStart text, the setting | built |
| Rows G, W, E, B2 to B7 and C, and the seatbelt state rows applied to every `-C` target of a linked worktree | **not built** |

Not built means the code and its cases are removed, not left dormant. The consequence
is stated, not hidden: a hidden command (`bash -c`, `eval`, a pipe into a shell, a
runner, an expansion glued to the word), `gh` and `hub`, a flag that writes a file inside
the primary, the other `GIT_*` variables (a variable hidden inside `sh -c`, `bash -c` or `xargs` is unjudged, like the hidden command itself), and shared state (another worktree's branch,
`refs/stash`, notes, submodule and LFS storage, shared config) are not judged. The text
below that describes those rows records the design that was accepted and is no longer
the plan; each is marked "not built". The `strict` setting keeps its code in this change
(it runs the old scan and then row A instead of the whole target rule); retiring it is a
separate step under T2 `nexus/sam-ruling-retire-strict-guard-2026-11-30`.

Two rulings still apply to row A. The escape: a `# routing-allow: <reason>` comment
passes no command under `target` (Decided at accept, item 9). The Windows ceiling: the
hook's p95 on native Windows stays 1,000 ms, to be re-measured on an idle host before the
soak (item 10). Both are in T2 `nexus/sam-ruling-rdr260-escape-and-windows-ceiling-2026-11-30`. The Phase 1 deny text for row A says that
the target counts as a main checkout, not a linked worktree (which covers the fail-closed
placements, where the guard could not resolve the target and counts it as a main checkout),
names the fix for a `cd` that was not chained ("In your worktree, use && after cd or git -C."), tells the agent to stop and
hand back otherwise, and tells it not to reword or reroute (T2 `nexus/sam-ruling-8513-shakeout-followups-2026-12-01`; the
fix sentence was added 2026-12-16, nexus-h0krx.7). The target label in the text is cut to its last 28 bytes so that the forced-strict
clause keeps its room. When the payload cwd is the main checkout and the text has no `cd`, `-C`, `env -C`, `--git-dir`, `--work-tree`,
`GIT_DIR`, `GIT_WORK_TREE` or `GIT_INDEX_FILE`, the text says instead that a `cd` from an earlier call does not carry over in a
subagent (Claude Code's sub-agents page: each Bash call starts in the main conversation's cwd), so the command runs in a main
checkout, and names `git -C <worktree>` and `cd <worktree> && git` in one call; it leaves the target out, which the routing log
carries (nexus-h0krx.22).

**Precedence.** This amendment governs wherever later text disagrees with it. The sections
below describe the design that was accepted on 2026-11-29; where they name a row, a
phase condition or a measure that this amendment does not build or that its accepted
gaps make unreachable, the amendment wins and the older text is history.

**Accepted gaps.** These are known misses, accepted by the ruling, not closed:

- Hidden commands (a shell string, a pipe into a shell, a runner, an expansion glued to the
  word, a command in an interpreter's program, ssh to this machine) are not read. That includes a
  command word that is a variable the command does not set: `$G commit` is allowed in the
  primary when the command does not assign `G` (`G=git; $G commit` is denied, because the
  assignment is in the text).
- `gh` and `hub` are not judged. The one real catch in the necessity sample (T2
  `nexus/analysis-subagent-git-guard-necessity-2026-11-30`: a reviewer's `gh pr checkout` in a
  primary) is now a known miss.
- A flag that makes git write a file inside the primary (`--output`, `format-patch -o`) is not
  read, and the other `GIT_*` variables are not read; `GIT_DIR`, `GIT_WORK_TREE` and
  `GIT_INDEX_FILE` are read as targets.
- State every checkout shares (another worktree's branch, `refs/stash`, notes, submodule and
  LFS storage, shared config) is protected only by the seatbelt's short deny list.
- The seatbelt judges its state rows (checkout of a path, restore, `reset --hard`, clean,
  stash push) from the payload cwd and from `git -C`, as it does everywhere. A command that
  moves with `cd` to a worktree with changes and then discards them, from any cwd outside
  that worktree (`cd <worktree> && git checkout -- f`), is allowed by `target`. This is **pre-existing**:
  the seatbelt module on `origin/develop` is the same file as this branch's (identical
  checksum), and run on that file the command is allowed (`git -C <worktree> checkout -- f`
  is denied). The earlier build of `target` closed it with a per-target seatbelt row; the
  ruling dropped that row.

**Phase 1 preconditions** (before the first push of Phase 1): (a) the `link:dotdot` cases
pass on native Windows, where the rule treats a path whose part before its first `..` is
missing as unplaceable (denied on both systems), and what git itself does with `<link>\..`
on Windows is checked on qwent as a separate fact; (b) the hook's p95 on native Windows and on
macOS is measured on an idle host on the row-A hook **with the oracle on**, against the 400 ms
and 1,000 ms ceilings. The latency numbers recorded before 2026-11-30 (target p95 about 1.7 to
1.8 s on qwent, taken while a CI rehearsal job ran, and the earlier 269 ms start-up figure)
measured a different rule and are void for row A.

Phases after this amendment. **Phase 1**: `target` = seatbelt + row A, with its case
table, the Windows native run and the latency measure. **Phase 2**: nexus switches to
`target` and the soak runs with the oracle and the hand sample, over row A's denials only;
the soak's precondition adds the idle-host Windows re-measure (item 10). **Phase 3**
(delete the proximity scan, `_git_admit.py`, the gh/hub matchers and the remote-host
carve-out) is decided by the retirement of `strict`, not by this amendment.

## Problem Statement

The strict guard denies about 170 subagent git commands a day in nexus, and
almost none of them were aimed at the primary checkout or at shared state.
It costs more than it catches (R1, R2, R3). The cause is its design: since
nexus-3c92m round 4 (2026-08-20) it does not read command structure at all.
It denies whenever the text `git` appears and a write-verb word appears
anywhere after it, and then admits a fixed set of shapes. The question it
answers is "does this text look like a git write", when the question that
matters is "will this command change the primary's tree, index or HEAD, or
state every checkout shares".

### Enumerated gaps to close

#### Gap 1: The guard denies by text, not by what the command touches

A commit in a linked worktree, `git log -- scripts/git-push-develop.sh`, a
python heredoc whose regex mentions `git`, and `git -C "$W" add f` after
`W=<worktree>` are all denied. In the 9.85 days after v8.5.0, 96% or more of
strict denials were not aimed at the primary (R1). Each denial is one wasted
round trip plus about 2.7 KB of deny text, and agents loop: 115 agents hit the
guard 4 or more times in the 11-04 to 11-25 window, and at least 20 final
reports stopped uncommitted or blocked (R2).

#### Gap 2: The strict rule's growth is unbounded

The guard is 4,863 lines plus `_git_admit.py` at 1,281, with at least 6,280
lines of tests, 47 commits to `routing/` since 11-09 and its own Windows CI
job (R3). Each false-denial fix adds an admitted shape to `_git_admit.py`;
each admitted shape is a new place a bypass can hide, which is what drove
nine review rounds in nexus-3c92m (R4). Neither direction converges.

#### Gap 3: The shared-state and HEAD-mover rules live inside the code being deleted

*Accepted, not closed (amendment 2026-11-30): the seatbelt's short list is the only shared-state protection that remains.*

Today's strict guard does protect shared state from a linked worktree: its
config rules and side-effect rules (`_config_hit`, `_sidefx_hit`) still run
on a command the literal `git -C <linked worktree>` carve-out admits, and
the nexus-0l6zh rules deny gh and hub commands that move HEAD. All three live
in the proximity-scan module this RDR deletes. A rule keyed on the target has
to carry each of them as a named row, or deleting the scan deletes the
protection with it.

#### Gap 4: Hidden git cannot be read and must still not reach the primary

*Accepted, not closed (amendment 2026-11-30): row C is not built, so hidden git is not read.*

`bash -c '...'`, `eval`, a pipe into `sh`, `xargs git`, a variable as the
command word, an interpreter's inline program (a program-running variable set
inside one is unjudged, like the command), and git's own command-running
options (`rebase --exec`, a `!` alias, `-c core.fsmonitor=...`) carry
commands the hook cannot resolve. A target rule must deny them deliberately
when they could reach the primary, and say how to spell the command so it
can be read.

#### Gap 5: Changing the rule must not change plugin users

conexus's development process ships to every user ("the plugin's process is
product" hot rule). Plugin users run the seatbelt today. A change made for
nexus must arrive as a setting nexus turns on, keep the seatbelt as the
default, and keep RDR-259's tighten-only order: a project file can never make
a user's guard weaker.

## Relationship to Prior RDRs

Searched the RDR index for "git", "guard", "worktree", "subagent", "index",
"seatbelt"; read RDR-184 and RDR-259 in full, and the nexus-3c92m round history
in the guard's docstring and T2 `nexus/3c92m-code-review-round4-2026-08-20`.

| Prior RDR | Relationship | What it means for this one |
| --- | --- | --- |
| RDR-184 (closed 2026-07-22) | Origin | Gap 4 there: "the git index is a shared mutable singleton"; one agent's staged files were swept into the orchestrator's whole-index commit. Its Decision 4 says agents in a shared tree never `git add`/`git commit` and hand back diffs. That rationale still holds for the primary, which every session shares. In a linked worktree it holds only where the main session and its subagents share that worktree. This RDR keeps the rule mechanical in the primary and leaves it to guidance in a session's own worktree (Sam's ruling 2), delivered by an amended SubagentStart Git row (Decision 4). |
| nexus-3c92m round 4 (2026-08-20, Hal/coordinator ruling recorded in the guard docstring) | Reversed | Ruling: "three rounds of add-a-case is the signal to change the design"; the guard stopped parsing structure and scans raw text, accepting false positives as cheap. This RDR reverses it, with evidence and a narrower reason (Decision Rationale). |
| RDR-259 (closed 2026-11-27) | Precedent, amended | Created the `subagent_git` key with `seatbelt` < `strict`, strictest wins, and the failure table (Decision 4) that reads any unknown value as strict. This RDR adds `target` between them and, after the soak, changes what `strict` means, which loosens a forced strict (Decision 3). RDR-259 Decision 2's `remote-test-hosts` file retires. |
| RDR-258 (accepted) | Precedent | Its argument that an apparatus must protect more than it costs, judged on measured trips, is the frame here; its one-epic, one-bead-per-phase layout is the bead layout here (Sam's ruling 5). |

## Context

### Background

The guard began as RDR-184 Gap 4's mechanization (nexus-s88vq, 2026-07-22)
after an agent committed in the shared tree. On 2026-08-20 a reviewer's
`git checkout -- <file>` in the primary wiped three uncommitted production
fixes (nexus-3c92m). The structural parser of the time missed the command
because a newline, not `&&`, separated it from the line before. Three review
rounds found three more parser bypasses; round 4 replaced the parser with the
raw-text scan, and rounds 5 to 9 closed bypasses in the scan itself
(backslash fusion, flag padding past a window, expansions spliced into a
word, chained expansions). Since then the false denials have been answered by
admitting shapes: read-only exemptions (nexus-7mgnd), the literal
`git -C <linked worktree>` shape (2026-11-18), the remote test host carve-out
(nexus-yc7fs), gh and hub HEAD-movers (nexus-0l6zh), and 8.5.9's removal of
the "linked worktree from the primary cwd" message (nexus-5y47c).

RDR-259 made the full rule opt-in: only `.nexus/project.json`'s
`subagent_git: "strict"` turns it on, so the cost now falls on nexus alone.
On 2026-11-29 an audit (R1) measured that cost, a planner sampled it again
(R1), and Sam ruled on five questions (T2
`nexus/sam-ruling-process-fixes-2026-11-29`, items 1 to 5).

### Technical Environment

- Command hooks are stdlib-only Python 3.12 scripts run by `uv run`; they
  must work without nx installed (RDR-259 Terms).
- The guard's registration has a 5-second timeout (`conexus/hooks/hooks.json`,
  the `subagent_git_write_requires_orchestrator.py` entry). The guard runs
  under `run_hook(fail_closed=False)`: a crash in the hook allows the command
  (module docstring, about line 617), and `_admission` already wraps itself to
  deny on its own exceptions (about line 4633).
- `_user_git_seatbelt.py` (728 lines) has a command-position tokenizer:
  `shlex` in `punctuation_chars` mode, unquoted newlines read as `;`, heredoc
  bodies and comments dropped, `$(...)` and backticks read recursively,
  wrappers and `VAR=x` prefixes skipped, git global options skipped, `-C`
  read as the target. Two properties matter here. Its `_split_commands`
  discards which separator joined two commands (`&&`, `;`, `||`, `|` and `&`
  all become a plain break). And a `shlex` failure, such as an unclosed
  quote, returns None, which passes the command (about line 183).
- `_audience.py` exists twice, `conexus/hooks/scripts/_audience.py` (the
  plugin's hooks) and `src/nexus/hooks/_audience.py` (the wheel's), each with
  the `SETTINGS` table and `guard_mode`, which answers strict on any error.
  Under a working-tree mode below strict the guard asks the committed
  (`HEAD`) copy of the project file only when the strict scan would deny the
  command (`body()`, about line 4703; RDR-259 Decision 1).
- The SubagentStart Git row (`_ORCH_GIT` in `src/nexus/hooks/subagent_start.py`)
  is shown only under strict, reads "Shared tree: NEVER git add/commit (a hook
  enforces this; linked worktrees exempt)", and is declared
  `SETTING:subagent_git` in `tests/plugin-audience.yaml`, the audience
  manifest whose lint fails on an undeclared registration or text constant.
- Plugin hooks reach a session only through a plugin release; the wheel's
  hooks only through a conexus PyPI release.
- `conexus/hooks/**` and `src/nexus/hooks/**` are in the native Windows set
  (AGENTS.md rule 14).

## Research Findings

### Investigation

1. **Process audit, 2026-11-29** (T2 `nexus/process-effectiveness-audit-2026-11-29`).
   Every transcript under the nexus project directories with mtime after
   2026-11-09 (2,557 files, no sampling), bucketed by record timestamp. Window
   "after" is v8.5.0 (2026-11-19T10:29Z) to 2026-11-29T07:00Z, 9.85 days;
   "before" is the same length ending at v8.5.0.
2. **Planner resample, 2026-11-29** (T2 `nexus/process-fixes-plan-2026-11-29`,
   seed 20261129): 100 of 1,683 after-window guard denials, the cwd recovered
   from the transcript, `W=...; git -C $W` hand-resolved.
3. **Denial analysis, 2026-11-25** (T2 `nexus/analysis-subagent-git-guard-denials-2026-11-25`,
   nexus-5y47c): 2,199 denials from 2026-11-04 to 11-25, classified by hand.
4. **nexus-3c92m review history**: the guard docstring (lines 52-330) and T2
   `nexus/3c92m-code-review-round4-2026-08-20`.
5. **Source reading**: the guard's `body()` and nexus-0l6zh notes (about lines
   481-500 and 917-990), `_user_git_seatbelt.py`, `_audience.py`,
   `tests/plugin-audience.yaml`, `docs/settings.md`, `conexus/hooks/hooks.json`.
6. **Round-1 critique** (T2 `nexus/critique-8dd289712d-none-2026-11-29-r1`),
   which verified on git 2.53.0 that `-c core.fsmonitor=...`, `log --output`,
   `grep --open-files-in-pager` and `-c diff.external=...` run commands or
   write files through verbs a verb-only allowlist would pass.

#### Dependency Source Verification

| Dependency | Source Searched? | Key Findings |
| --- | --- | --- |
| Claude Code hook payload | Docs and existing source | `agent_id` present only for subagent calls; the guard already relies on it (`body()`, about line 4689). |
| `git rev-parse` | Docs | `--git-common-dir` prints the common `.git` directory; for a non-bare repository the primary is its parent. `--path-format=absolute` (git 2.31+) avoids relative output. `--git-dir` equals the common dir only in the primary. Bare repositories have no primary; a submodule's `.git` is a file. A2.2 and A2.5 are spikes. |
| Python `shlex` (POSIX mode) | Source (seatbelt) | Removes quotes and backslash escapes the way bash does outside double quotes. Raises `ValueError` on an unclosed quote. |
| git command-running options | Critique, verified on git 2.53.0 | `-c core.fsmonitor`, `-c diff.external`, `log --output`, `grep --open-files-in-pager` run a command or write a file through a read verb. |

### Key Discoveries

**R1. Almost no strict denial is aimed at the primary.** (Verified, audit and
resample.) The audit counted 1,699 subagent denials in the after window
against 473 before. Of the 1,439 on releases before 8.5.9: git writes in a
linked worktree 566, read-only git in a linked worktree 562, read-only git
elsewhere 208, tmp or scratch repositories 26, no git at all 11, and git
writes aimed at the primary or at an unknown target 61 (4%). On 8.5.9 (260
denials in 1.8 days, about 147 a day against about 178 before it): linked
worktree writes 134, linked worktree reads 99, primary-or-unknown writes 4
(2%); the other 23 of the 260 are not broken out in the audit record. The
resample of 100 found linked worktree writes 39, read-only git 56 (39 in
worktrees, 15 in the primary, 2 in tmp), other repositories or remote hosts
2, a scratch-repository init 1, and primary writes 2: one real (`git checkout
-q --detach` from the primary cwd) and one `git -C <primary> worktree add`.

Count reconciliation. 1,439 + 260 = 1,699, the audit's total. The resample
drew from 1,683, sixteen fewer; the two figures come from separate extraction
passes over the same transcripts, and the planner's record does not say which
sixteen its pass left out. The 4% is an upper bound, since it counts
"unknown" with the primary; the resample puts the primary at 1 to 2%. No
threshold in this RDR rests on the difference.

**R2. The real catches are a small, nameable class.** (Verified, 11-25
analysis.) Of 2,199 denials in that earlier window, 56 (2.5%) were
agent-chosen writes in the primary: mostly reviewers running `git checkout -q
--detach origin/feature/...` in the primary cwd, `git add` in the primary,
and unrequested `git push`. None was shown to have destroyed work. 53% were
over-matches on read-only git or non-git text; 28.5% were agents in a
caller-assigned worktree denied because of cwd or exact shape. R1 and R2
cover different windows and classifiers, so their percentages are not
compared.

**R3. The guard's cost.** (Verified, audit.) 4,863 + 1,281 + 728 lines of
guard, at least 6,280 lines of tests, 47 commits to `routing/` since 11-09,
its own Windows CI job. 85 subagent hand-backs in the after window report a
guard denial to their caller (50 before). The audit itself hit two false
denials on 8.5.9: a python heredoc whose regex text held the word git, and
`git log -- scripts/git-push-develop.sh` read as a push.

**R4. What round 4 got right, and what it did not need.** (Documented,
3c92m history.) Rounds 1 to 3 and 5 to 9 each found a way to get a write verb
past a deny list: a newline instead of `&&`, a pipe into `sh`, `com"mit"`,
`che\ckout`, a 160-character window padded with `-c` flags, `g${x}it`. Every
one is a bypass of a rule of the form "deny when I can see a write". Round 4's
conclusion, that a parser enumerating write shapes is always one construct
behind, is correct for that form. It does not apply to an allowlist that is
closed per verb and per flag, and that fails closed on every construct,
flag, exception or timeout it does not understand. Structure is then parsed
only to find where the command runs, and a target it cannot resolve is
treated as the primary. The critique's finding that read verbs can run
commands through flags and `-c` (Investigation 6) is why the allowlist must
be per flag, not per verb.

**R5. The harness has its own worktree check.** (Verified this session, source
not located in this repository or the plugin cache.) For an agent dispatched
with `isolation: "worktree"`, Claude Code refused `git switch -c
feature/git-guard-...` and `git -C <path containing /git/nexus/> ...` with
"names git more than once in a single command". It counts the word. This
RDR does not rely on that check: dispatches without isolation do not get it,
and its behaviour is not ours to pin.

#### Research records

The load-bearing evidence, as recorded in T2 (`nexus_rdr/260-research-N`).
"Verified" here means measured or read at its source; where the measurement
was someone else's, the entry says so.

- **✅ Verified** (spike) — Strict-guard denials in the 9.85 days after
  v8.5.0: 1,699 (473 before); the pre-8.5.9 and 8.5.9 breakdowns in R1; the
  primary-or-unknown share is 4% before 8.5.9 and 2% on it. Measured by the
  audit over every transcript, not re-run by this RDR's author.
  *Source: T2 `nexus/process-effectiveness-audit-2026-11-29`; record
  `260-research-1`.*
- **✅ Verified** (spike) — The seeded resample of 100 of 1,683 denials puts
  the primary at 1 to 2%, with one real primary write (`git checkout -q
  --detach`); the 16-denial gap to the audit's count is unexplained.
  *Source: T2 `nexus/process-fixes-plan-2026-11-29`, fix 1, and the planner's
  T1 note; record `260-research-2`.*
- **✅ Verified** (spike) — On git 2.53.0, `-c core.fsmonitor`, `-c
  diff.external`, `log --output` and `grep --open-files-in-pager` run a
  command or write a file through read verbs, so row A's allowlist is per
  verb and per flag. Run by the round-1 critic, not re-run by this RDR's
  author. *Source: T2 `nexus/critique-8dd289712d-none-2026-11-29-r1`; record
  `260-research-3`.*
- **✅ Verified** (source search) — The seatbelt passes a command it cannot
  tokenize (`_tokens` returns None on a `shlex` `ValueError`, and `_scan`
  then returns no hit), and its `_split_commands` drops the separator between
  commands. *Source: `conexus/hooks/scripts/routing/_user_git_seatbelt.py`
  lines 176-184, 392-399 and 695-697; record `260-research-4`.*
- **✅ Verified** (source search) — The guard's registration times out at 5
  seconds, it runs under `run_hook(fail_closed=False)` so a crash allows, and
  the seatbelt's per-spawn git timeout (`_GIT_TIMEOUT`) is also 5 seconds,
  the whole hook's budget. *Source: `conexus/hooks/hooks.json` line 316,
  `subagent_git_write_requires_orchestrator.py` line 4863,
  `_user_git_seatbelt.py`; record `260-research-5`.*

### Critical Assumptions

- [ ] A2.1 The payload's `agent_id` is present exactly for subagent calls.
  — **Status**: Verified — **Method**: Source Search (current guard relies on it)
- [ ] A2.2 The parent of `git rev-parse --path-format=absolute --git-common-dir`
  is the primary's top level for every non-bare repository, including when
  run from a linked worktree. — **Status**: Unverified — **Method**: Spike
- [ ] A2.3 The tokenizer and the new separator-preserving split resolve the
  verb, flags and target of every plain command in the replay fixture.
  — **Status**: Unverified — **Method**: Spike (the replay fixture, Phase 1)
- [ ] A2.4 A plugin older than Phase 1 reads `subagent_git: "target"` as
  strict and reports a problem. — **Status**: Verified — **Method**: Source
  Search (RDR-259 Decision 4: "`subagent_git` present with any other value or
  type: strict")
- [ ] A2.5 Run in an exact target directory, `git rev-parse --show-toplevel
  --git-dir --git-common-dir` classifies it correctly as primary, linked
  worktree or neither in each of these cases: a linked worktree nested inside
  the primary's directory (nexus's `.claude/worktrees/*`), a plain directory
  inside the primary that holds worktrees, a directory outside the payload
  cwd and the session root, a `--git-dir`/`GIT_DIR` pointing at the common
  dir with `--work-tree` pointing at a worktree, and the reverse. Also: the
  payload's `cwd` is the directory the command actually starts in, for a
  subagent and for the main session, after an earlier Bash call ran `cd`
  (Claude Code carries a main session's `cd` to the next call and resets a
  subagent's; the rule depends on the payload saying which).
  — **Status**: Unverified — **Method**: Spike (Phase 1 Step 1, before any
  implementation code)

## Proposed Solution

### Approach

Add a third `subagent_git` value, `target`, ordered `seatbelt` < `target` <
`strict`. Under `target` the guard resolves where each git, gh or hub
command will run and what it writes, and denies only what reaches the primary
or shared state. nexus switches it on in `.nexus/project.json`; plugin users
keep the seatbelt. During the soak `strict` runs the old scan and the target
rule together, denying when either does. After a two-week soak the proximity
scan and `_git_admit.py` are deleted and `strict` comes to mean the target
rule.

### Technical Design

#### Decision 1: The rule

The guard reads only subagent calls; the main session is never denied (no
`agent_id`).

**The session repository.** The repository whose primary the rule protects is
the one containing the session root (`CLAUDE_PROJECT_DIR`, which RDR-259's
reader already uses), or, when that is not a repository, the one containing
the payload cwd. When neither is a repository, rows A and C protect nothing
and B and the seatbelt rows still run against every target that resolves into
a repository.

**Classifying a target.** Each target directory is classified by running
`git rev-parse --path-format=absolute --show-toplevel --git-dir
--git-common-dir` with that exact directory as cwd and every `GIT_*`
variable removed from the spawn's environment. It is **the primary** when its
common dir is the session repository's common dir and its git dir equals that
common dir. It is **a linked worktree** of the session repository when the
common dir matches and the git dir is under `<common>/worktrees/`. It is
**elsewhere** otherwise. Path prefixes are never compared: nexus's linked
worktrees under `.claude/worktrees/` sit inside the primary's directory, and
a directory there that is not itself a worktree (`.claude/worktrees` itself)
is the primary (A2.5). When a command names a git dir (`--git-dir`,
`GIT_DIR`) or a work tree (`--work-tree`, `GIT_WORK_TREE`), each one named is
classified, and if either classifies as the primary the target is the
primary, whichever names it: `--git-dir=<common>` puts the primary's index
and HEAD in play, and `--git-dir=<worktree gitdir> --work-tree=<primary>`
puts the primary's files in play. A path that does not exist is classified by
its nearest existing ancestor. A path inside the common `.git` directory,
`.git/worktrees/*` included, counts as the primary: it holds the primary's
index, HEAD and config, and every worktree's shared state.

**The target set.** For each command in command position, the guard computes
every directory it could run in. This needs a new split that keeps the
separator between commands; the seatbelt's `_split_commands` throws it away,
so this is new code in `_git_target.py`, built on the seatbelt's tokens.

| Form | Target set |
| --- | --- |
| no `cd` | the payload cwd |
| `cd X && cmd` | X |
| `cd X; cmd`, `cd X` then newline, `cd X \|\| true; cmd` | X and the directory before it (the `cd` may fail) |
| `cd X \|\| exit [n]; cmd` | X |
| `cd X \|\| return; cmd` | X and the directory before it (outside a function, `return` fails and the shell goes on) |
| `cd X & cmd`, `cd X \| cmd` | the directory before it (the `cd` runs in a subshell) |
| `cd X && a & cmd`, `( cd X && a ) & cmd` | the directory before the list: a list ended by `&` runs in a subshell (nexus-h0krx.7) |
| `! cd X && cmd`, `if ! cd X; then cmd` | the directory before the `cd`: the negated `cd` must fail for `cmd` to run; `else` and `\|\|` get X (nexus-h0krx.7) |
| `cd X && a \| cd Y; cmd` | X, Y and the directories before: the last stage of a pipeline runs in the current shell in zsh (nexus-h0krx.7) |
| `cd X && a \| b; git ...`, the same with a newline, `( a \| b )` in the chain | X and the directory before it: a later stage of a pipeline does not replace the chain's fallback (nexus-h0krx.4) |
| `( cd X && cmd )`, `{ cd X && cmd; }` | X inside; the outer directory after the group |
| `if cd X; then cmd` | X |
| `cd X && cd Y && cmd` | Y resolved against X |
| `cd` alone, `cd ~` | the account home |
| `cd -`, `cd "$OLDPWD"` | unresolvable |
| `cd -P X`, `cd -L X`, `cd -- X` | X |
| `pushd X && cmd`; `popd` | X; unresolvable after `popd` |
| relative `cd x` when `CDPATH` is set in the hook's environment or assigned in the command | unresolvable |
| `-C <path>` (each one, applied in order) | the path, relative to the directory before it |
| `--git-dir`, `--work-tree`, `GIT_DIR=`, `GIT_WORK_TREE=` (prefix or earlier `export`) | the named git dir or work tree |
| `-c core.worktree=<dir>` (a `-c` word the shell fills in may be that key) | the named work tree; a relative `<dir>` is read from the git dir, so it is unresolvable (round 4) |
| `$VAR` or `"$VAR"` after a literal `VAR=/abs/path` earlier in the same command | the path |
| `VAR=...` set in a compound body (`if`, a loop, a `case` arm, a function, `{ }`, `( )`), on the right of `\|\|`, in a pipeline stage or a backgrounded list, or rewritten by `read`, `printf -v` (any word that starts with `-v`, `builtin printf` and `command printf` included), `eval`, `mapfile`, `getopts`, `select`, `let`, `unset`, a `for` variable, `declare -n`, `declare -a` or `-A`, an array element (`W[0]=`), `W=( )`, `${W:=x}`, `$((W=1))`, `$[W=1]`, `((W=1))`, `exec {W}>f`, `coproc W` or a prefix assignment on a command that is not git (`W=x sh -c`, `env W=x cmd`); any name rewritten anywhere in a loop; every name after `eval`, `source` or `.`, and every name after a `((` | unresolvable from the assignment on (nexus-h0krx.7, .9) |
| `VAR=...` set after `&&`, read after that chain ended (`cd X && W=<dir>; git -C "$W" ...`) | unresolvable: a failed `cd` leaves `VAR` unset and `git -C ""` stays in place; for `apply`, `hash-object`, `merge-tree` and `reflog` the name reads as its value or nothing (nexus-h0krx.6) |
| `$PWD` after `cd X &&`, when exactly one directory is possible | that directory; after `cd X;` it is unresolvable (nexus-h0krx.6) |
| `$$` in a path | a number: the path is placed by what is around it (nexus-h0krx.6) |
| a name or word made by `$(mktemp -d ...)` | unresolvable: it is its value or empty (a failed mktemp, or a `TMPDIR` the guard cannot see), and `cd ""`, `git -C ""` stay where they are; the 2026-12-15 reading that placed it under the temp directory is withdrawn (nexus-h0krx.7) |
| a substitution body | runs in the directories of the command that holds it (nexus-h0krx.6) |
| any other expansion, `~user`, a substitution | unresolvable |
| a `cd`, `-C` or git command inside a function definition, a `for`/`while`/`until` loop or a `case` arm | unresolvable when the body (the run of body commands it sits in) holds a `cd`, `pushd`, `popd`, `-C`, `--git-dir`, `--work-tree`, `--chdir`, a `GIT_DIR=` or `GIT_WORK_TREE=` assignment or a `cd ` inside a word, or holds a command that can change the directory unseen (its command word is filled in by the shell, `$CD $d`, or it is `eval`, `source`, `.`, `command eval`); a `case` arm that is not in such a run is not placed either way. A function that changes directory, once called, leaves the directory unresolved; a function or an alias named `cd`, `pushd`, `popd`, `builtin` or `command` leaves the rest of the text unresolved; an alias whose value is plain words runs as the text it holds, any other alias is unresolved text (below) (nexus-h0krx.10). A `trap '<body>' SIG` body of plain words is a command that may run anywhere: it is read as text from an unresolved directory, so a git write in it denies, a body that holds git as a string (`sh -c "git ..."`), or is filled in by the shell in a command that holds git, denies, a body that holds `cd`, `pushd`, `popd`, `eval`, `source`, `exec`, `.` or a function the text defines leaves the rest of the text unresolved, and a function it names runs anywhere; a body with any other character the word reader reads differently from the shell is unresolved text (below) (nexus-h0krx.13) |
| `coproc cmd`, `coproc [NAME] { list; }`, `coproc [NAME] ( list )`, `time -p cmd`, `exec -a NAME cmd` | the command they run; a `coproc` runs as a subshell, and `coproc NAME` followed by `{` or `(` rewrites `NAME` and `NAME_PID` (`coproc NAME cmd` is not that form: bash runs `NAME` as the command) (nexus-h0krx.11) |
| a wrapper's short option cluster (`exec -la x git ...`, `/usr/bin/time -ao x git ...`, `sudo -nu root git ...`, `env -iC dir git ...`, `env -C<dir>`) | read letter by letter: the first valued letter takes the rest of the cluster, or the next word when it ends the cluster; the command after the wrapper is what runs (round 4) |
| an output path (`--output`, `archive -o`, `format-patch -o` and `--output-directory`, a prefix of those long names of at least three characters after the dashes (`--out`; `--ou` is not read), `-o` inside a short cluster of `archive` or `format-patch` (`-ko`, `-no`, `-so`, `-ksno`: the value is the rest of the cluster or the next word), a name that holds `--output=<path>` (its known value is read), `merge-file`'s first file without `-p`/`--stdout`, the file `bundle create` writes) of a git command that runs outside the primary | judged by where it resolves from the directory the command runs in; `../../../f` from a worktree nested in the primary is the primary's tree and denies; a path the shell fills in denies (nexus-h0krx.12) |
| **Unresolved text** (round 4, nexus-h0krx.4 and .9 to .13; Sam, 2026-12-16: fail closed, deny rather than model): an alias value with any of `; & \| ( ) < > $ \` ' " \`, a newline, or a trailing blank; a trap body with a quote, an escape, `$`, a backtick, a brace, a glob, or a word that is an alias the text defines (before or after the trap); a trap written with an expansion (`T=trap; $T 'cd x' DEBUG`, `trap "$@" DEBUG`); a command word that is an expansion still unknown after the literal names are read (`G="git -C <primary>"; $G add f` after `cd X &&`, `$X`, `"$@"`, `$1`), a command word that is a whole substitution (`$(echo cd) x`), a brace or a glob (`{git,-C,x}`, `/usr/bin/gi[t]`); the text also counts as holding git when it has an ANSI-C string with an escape (`$'\x67it'`) or a glob followed by a git verb, or when removing every quote and backslash from it leaves a git word (`gi""t`, `g\it`, `"gi"t`, `g'i't`) or an expansion followed by a git verb (`"$G" add f`), alias values and trap bodies included; the guard's text trigger is this same test (round 5); a git verb that is an expansion or a brace, unless a known name holds one plain word that does not start with `-` (`git $V`, `git {-C,x}`); an expansion outside quotes in a git argument when its name is unknown, its value empty or holding blanks, or `IFS` is named anywhere in the text | the text is unresolved: when it holds a git word (or an expansion or glob directly followed by a git verb, or a command word that is one with a git verb word anywhere after it in the same simple command: `$G -c "a b" -C <dir> add f`), or the reader assembled a git command from names (`G=gi; H=t; $G$H add f`), one git command is placed where it cannot be, and the call denies as row A from every directory. An expansion only ever written inside double quotes is one word and is read by its value as before; `"$@"`, `"${arr[@]}"`, `"$*"` and zsh's `"$arr[@]"` are many words, or one word that joins them, and a word with no known value can be a flag (the rows below, nexus-h0krx.14). Words that are not commands are never command words: the operands inside `[[ ]]` (`[[` opens a test only as the first word of its command, after `if`, `!`, `{` and the like, never after an assignment or a wrapper, and never as an argument (`echo [[`, `test [[`, `printf %s [[`, `"[["`); when the number of unquoted `[[` words in the text differs from the number of commands that start with one, none is read as a test), a `case` pattern (from `case x in` or `;;` to its `)`), arithmetic (`((` read as arithmetic only when every `(` `(` in the events is a `((` outside quotes in the text, so a spaced `( (` is two subshells; the body of `$(( ))`, which has no blank outside its parentheses), and the elements of an array assignment (`NAME=( ... )`) |
| a word the shell fills in that can be an `--output=<path>` flag, in an argument (before `--`) of a git verb that takes `--output` (every verb but the ones the code lists as taking none: `add`, `commit`, `tag`, `branch`, `config`, `status`, `ls-files`, `cat-file`, `show-ref`, `for-each-ref`, `ls-remote`, `grep`, `describe`, `merge-base`, `rev-parse`, `name-rev` and the like): an array or positional expansion (`"$@"`, `"${a[@]}"`, `"$*"`, `"$a[@]"`); a `$(...)` or backtick span unquoted anywhere in a word (it word-splits: `HEAD$(echo ' --output=x')`), or quoted at the start of a word or before the `=` of a word that starts with a dash (`"$(echo --output=x)"`, `--out"$(echo put)"=x`); a brace expansion outside quotes (`{a,b}`, `{1..3}`; the braces of `--grep='{a,b}'` are text); a word that starts with an expansion (or with dashes and then one before its `=`) whose value is not known: a name read by its value only when the text assigns it once, in straight line, and never changes it where the reader looks (a second assignment anywhere, a `for` or `select` head, `read`, `mapfile`, `getopts`, `declare`, `local`, `unset` or `printf` naming it, `NAME+=`, `NAME[`, `NAME=(`, `${NAME:=`), and no name at all in a text that runs `eval`, `source`, `.` or `let`, fills in the name of a `declare`, `read`, `printf -v` and the like, or makes a name reference (`local -n`); every other expansion at the start of a word is unknown (`"$X"`, `"$1"`, `"${X:-a}"`, a loop variable, a name set by `read`, `--$x`, `-"$x"`), `--$'output'=x` included | denies as row A, with its own text (write the flag out, or put `--` before the word). A `$(...)` is data, and no flag, when it is one `git rev-parse`, `merge-base`, `describe`, `symbolic-ref`, `branch --show-current`, `show-ref` (`-s`), `log` (`--format=%h` or `%H` and nothing else in the format) or `rev-list` with print-only flags, operands made of ref characters (no blank, no leading dash, `@{u}` and `^{tree}` allowed) and at most `2>/dev/null` after them, and the text defines no function named `git` (an alias named `git` is not read there: see the residual gaps); a `<(...)` or `>(...)` is a path; a quoted substitution that is the whole operand of `--contains`, `--merged`, `--grep` and the like is that operand (`-n` only for `log`, `rev-list`, `show` and `whatchanged`, where it is a count; `format-patch -n` is `--numbered`); a word that starts with text written out (`"HEAD:$f"`), and `-S`, `-G`, `-L` and `-U` with the rest of the word attached (`-S"$p"`), are no flag (nexus-h0krx.14, .15, fix round of 2026-12-18) |
| `eval`, `source` or `.` run before a git command, `chdir <dir>` | the shell may be anywhere: the git command runs in the directories it could reach and in one that may be the main checkout, so a write denies and a read-only git passes without the environment the text may have set being judged; `chdir` is read as `cd` (nexus-h0krx.16) |
| `sudo -D <dir>`, `--chdir`, `-R`, `--chroot`, `env -C`, `--chdir`, and a unique prefix of those long names as the tool reads it (`--chd`, `--chr`) | the directory the command runs in (a new root, an ambiguous prefix such as `sudo --ch`, and an unknown long option leave it unplaced); two wrappers that move the command keep the later directory only when it is absolute; `env -S '<string>'` holding a `-C` or `--chdir` leaves it unplaced (nexus-h0krx.17) |
| a flag that decides what a verb does (`--check`, `-p`, `--stdout`, `--list`, `-a`) | read from the parsed flags, so the word after a valued flag (`-L -p`, `--exclude --check`, `--file --list`) is its value, and `--` ends the flags; `stash` reads its subcommand from its first word (nexus-h0krx.4) |
| a loop body with no change of directory, behind `cd X &&`, `{`, `then` or `do` | the directory the loop's header ran in; the `;` before `do` is part of the loop, and `done` gives the chain its state back (nexus-h0krx.6) |
| a function body with no change of directory | every directory any command of the whole text reaches, `$( )` bodies included, plus the payload cwd; the names assigned before the definition are not read in it (nexus-h0krx.6, .7) |
| Windows: `-C "C:\x"` or `"C:/x"` (quoted), `/c/x` (MSYS) | the path, normalized to one spelling before classification |
| Windows: unquoted `C:\x` (Git Bash removes the backslash, giving `C:x`) | unresolvable |

An **unresolvable** target counts as the primary for rows A and G.
Each `cd` form above has a deny test that puts the primary in the target set.

**Rows** (amended 2026-11-30: only B1, which is the seatbelt and runs first, A and FAIL are built; every other row below is marked not built). A command is denied when any row holds, and allowed otherwise.
When several hold, the deny names the first in this order, which is also the
order they run: B1 (the seatbelt rows), A, G, W, B2 to B7, C. A failure path
(FAIL) can end the check at any step.

**(A) Primary, not on the read-only allowlist.** A target is the primary and
the command is not, verb and every flag, on the closed read-only allowlist.
The allowlist is per verb and per flag: a verb is listed with the flags it
may carry, and any flag not listed for it denies. It starts from these read
forms: `status`, `diff`, `log`, `show`, `blame`, `grep`, `rev-parse`,
`rev-list`, `ls-files`, `ls-tree`, `cat-file`, `merge-base`, `describe`,
`shortlog`, `name-rev`, `for-each-ref`, `show-ref`, `check-ignore`, `branch`
with only list flags, `tag` with `-l`/`--list` or nothing, `stash list` and
`stash show`, `worktree list`, `remote` with nothing, `-v`, `show` or
`get-url`, `config` with `--get`, `--get-all`, `--get-regexp`, `--list`/`-l`
or `--show-origin`, and two conditioned writes:

- `fetch` with no `<src>:<dst>` refspec, no `--prune`/`-p`, `-f`/`--force`,
  `--update-head-ok`, `--refmap`, `--upload-pack` or `--recurse-submodules`.
  A fetch from a linked worktree updates the same remote-tracking refs, so
  allowing it from the primary adds no shared-state exposure.
- `worktree add <path>` where the path does not exist and is a literal, with
  `-b <new branch>` or `--detach` and nothing else from `-B`, `-f`/`--force`,
  `--lock` or `--orphan`.

Added 2026-12-13 (nexus-h0krx.1), a third conditioned write, and the one
place row A reads an operand instead of the directory git runs in. `clone`
and `init` write the path they name, so they are judged by it:

- From the primary, `clone <source> <path>` and `init <path>` pass when
  every word is literal (no variable, substitution, brace or glob, in the
  source too), the flags are on a short list that neither runs a program nor
  names a second path, the command sets no `GIT_` variable and passes no
  `--git-dir` or `--work-tree`, and the path is outside every repository (no
  `.git` at it or above it).
- From anywhere else, a `clone` or `init` (`init-db` and an alias the
  command defines included) is denied when its destination,
  `--separate-git-dir`, `--template` or a `GIT_` variable it sets names the primary, when
  one of those cannot be read, or when an `init` lands in a linked worktree,
  whose git directory is the primary's. A clone's source is only read, so
  naming the primary there passes. `--template` denies when it names the
  primary even though a template is only read: git accepts an abbreviation
  (`--templ`), so its value cannot be told from a positional word, and a
  template carries hooks that are copied into the new repository, so the
  conservative reading is kept. This is an exception to "everything
  outside the primary is allowed" in the amendment above. Other verbs that
  can write a file into the primary through a flag (`--output`,
  `format-patch -o`, `worktree add <path in the primary>`) stay the accepted
  gap they were. Three more routes are open, for every verb and not only
  these two. A `GIT_` variable set through a name the shell fills in
  (`N=GIT_DIR; export $N=...`, `read`, `printf -v`). A verb the shell fills
  in (`X=init; git -C <scratch> $X <primary>/x`): from outside the primary
  the guard does not read it, though the same command aimed at the primary
  (`git -C <primary> $X`) denies. And a path inside an alias body: the guard
  does not read paths there, so `-c "alias.i=init <primary>/x" i` from
  outside the primary passes. So does an alias read from somewhere other than
  the command line: from the environment (`--config-env`, or
  `GIT_CONFIG_COUNT`, `GIT_CONFIG_KEY_<n>` and `GIT_CONFIG_VALUE_<n>`), or
  from a config file (`git config alias.i init`, then `git i <primary>/x`,
  or an alias in `~/.gitconfig`). The body of a `-c` alias is literal text
  on the command line, not a word the shell fills in.
- An alias the command defines with `-c alias.<name>=<body>` is followed to
  the verb it runs, through other aliases the command defines (to 8 deep) and
  through quotes. When that verb is `clone` or `init`, or the body cannot be
  read (empty, `!`, led by an option, filled in by the shell, a backslash,
  deeper than 8), every operand that names the primary denies. An alias for
  any other verb changes nothing. A path inside an alias body is not read for
  any verb. It matters for `clone` and `init`, which write the path they are
  given, and for the verbs with the operand flags accepted above, which can
  write a file through one; for a read-only verb a path in a body is only read.

Added 2026-12-15 (nexus-h0krx.5), inert verbs. Each is judged by what it
writes. A verb that writes into the repository's objects, refs, index or
config stays guarded. On the allowlist now: `range-diff`, `diff-tree`,
`patch-id`, `hash-object` (with `-w` since nexus-h0krx.19, below), `diff --no-index`, `apply` with
`--check`, `--stat`, `--numstat` or `--summary` and without `--apply`,
`merge-file` with `-p`/`--stdout` (without it, the output file is judged by
where it sits), `merge-tree` in its three-argument form, `reflog` read forms
(`expire`, `delete` and `drop` deny), `bundle create`, `verify` and
`list-heads` (the output file is judged by where it sits), a lone `-h` or
`--help` on a built-in that is not a seatbelt verb (`git stash --help` is
denied by the seatbelt, which runs first, as row S), and `git log -F`/`-E`. Kept denied, each with its reason:
`write-tree` writes a tree object the index names, and `bundle unbundle` writes
objects and refs. Relaxed 2026-12-16 (nexus-h0krx.19, Sam's ruling on ask
`rdr260-object-writers`, option 1, narrowed by his review ruling the same
day): two object-only writers pass from the primary, `hash-object -w` and
`stash create [<message>]` (no flag; a dash-led word denies). Each adds
unreferenced objects to the object store and writes no ref, no tree contents
and no HEAD; `stash create` may refresh the stat data of the index file under
`index.lock`, as `git status` does. `merge-tree --write-tree` and the
two-operand `merge-tree` stay denied, because they can run a configured merge
driver (`merge.<name>.driver`, which nexus sets for beads) with the primary as
the working directory and leave temporary files in its tree; only the
three-operand form passes. Every other writing form stays denied: `write-tree`,
`stash store` and `stash`/`stash push` (`refs/stash`), `update-ref`,
`commit-tree`, `mktree`, `read-tree`, `update-index`; a command that makes an
object reachable is judged as its own command, so `hash-object -w f && git
update-ref refs/heads/x HEAD` denies on the `update-ref`. For `apply`, `merge-file`, `merge-tree`,
`reflog`, `bundle` and `hash-object` a word the shell fills in denies, since
`git reflog ${x}expire` would otherwise pass. The `GIT_AUTHOR_*` and
`GIT_COMMITTER_*` variables no longer send a `clone` or `init` somewhere
else.

The final table is derived in Phase 1 from the replay fixture's read-only
commands and the git documentation for each listed verb, and pinned by a test
that prints it; this RDR's list is the seed, not the contract.

Whatever the verb, these deny when a target is the primary: a global `-c`
other than a short benign set (`color.*`, `core.quotePath`, `advice.*`,
`log.decorate`, `diff.noprefix`); `--config-env`; `--exec-path`; `-p` /
`--paginate`; a prefix, `env`, standalone assignment or earlier `export` of `PAGER`,
`EDITOR`, `VISUAL`, `GIT_PAGER`, `GIT_EDITOR`, `GIT_SEQUENCE_EDITOR`, `GIT_EXTERNAL_DIFF`,
`GIT_EXEC_PATH`, `GIT_SSH`, `GIT_SSH_COMMAND`, `GIT_ASKPASS`, `SSH_ASKPASS`, `GIT_PROXY_COMMAND`,
`GIT_ALLOW_PROTOCOL`, `HOME`, `XDG_CONFIG_HOME`, `GIT_CONFIG`, `GIT_CONFIG_COUNT`,
`GIT_CONFIG_KEY_<n>`, `GIT_CONFIG_VALUE_<n>`, `GIT_CONFIG_PARAMETERS`, `GIT_CONFIG_GLOBAL` or
`GIT_CONFIG_SYSTEM` (the names that make git run a program or read a config file the agent
wrote, `PROGRAM_ENV` in `_git_target_tables.py`; `GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=core.fsmonitor
GIT_CONFIG_VALUE_0=touch git status` ran `touch` in the primary through a read verb
until nexus-h0krx.21, and `-c core.fsmonitor=...` already denied). Text the reader cannot
follow denies the same way (round 4's rule), because the name may be set where no `NAME=value`
word shows: a distinctive name (every `GIT_*` name of the list and `SSH_ASKPASS`) anywhere in the
text with its quotes and backslashes removed (`printf -v`, `read`, `let`, `for`, a bare `export NAME`), and
`PAGER`, `EDITOR`, `VISUAL`, `HOME` and `XDG_CONFIG_HOME` only where they are set (`NAME=`, `NAME+=`,
`${NAME:=`, or the operand of `export`, `declare`, `read`, `for`, `env` and the like, so `$HOME` and
`git grep EDITOR` pass), a `.`, `source` or `eval`, a name the
shell fills in after `export`, `declare`, `env`, `read` and the like, `env -S` (spaced or attached
to the flag), a `declare`, `typeset` or `local` with `-n` (a name reference to `HOME`), `set -k` and
`set -a`, a name spelled in `$'..'` escapes, and any `ext::` word (an `ext::` remote runs its
command once a config file the agent wrote allows the protocol). The scan reads text, not roles, so it has known false denies from the primary: `git log --grep=GIT_CONFIG_COUNT`,
`git grep GIT_SSH` and a grep argument holding `ext::` deny. The way out is the worktree spelling: the same command
run in a linked worktree is not judged on these. An `env -S` that names `GIT_DIR`, `GIT_WORK_TREE` or `GIT_INDEX_FILE` is unresolved for
every target, since env sets the target where the reader does not see it. A command that targets a
worktree is not judged on the rest of these: a worktree sources an environment file every day. `GIT_TRACE*`,
`GIT_REDIRECT_STDERR` and `GIT_REDIRECT_STDOUT` write a file at the path they are given, so their
value is placed as `--output` is, for every target: a path into the primary, or one that cannot be
resolved, denies; a flag, a file descriptor and a path outside the primary pass. `PATH`,
`LD_PRELOAD`, `LD_LIBRARY_PATH` and `DYLD_*` are not on the list: each needs a planted file and
gives nothing a script run from the primary does not give, and they are a known gap of the same
class as hidden commands (row C is not built), by Sam's ruling (T2
`nexus/sam-ruling-rdr260-path-ld-gap-2026-12-16`). A variable hidden inside `sh -c`, `bash -c`
or `xargs` is unjudged, like the hidden command itself; and the flags
`--output`, `-O`/`--open-files-in-pager`, `--ext-diff` and `--textconv`.
Because a flag must match the table exactly, an abbreviation git would accept
(`--ext-d` for `--ext-diff`, `--out` for `--output`) is not on the table and
denies when the target is the primary; row W below covers the abbreviations
of its own flags for every target. The case table has these. A verb token that holds an expansion or an
unclosed quote is not on the allowlist.

**Environment variables, for every target** (not built, 2026-11-30; `GIT_DIR`, `GIT_WORK_TREE` and `GIT_INDEX_FILE` are read as targets by row A; the subset for a target that is the primary is built, 2026-12-16, nexus-h0krx.21: row A's text above, and the trace variables for every target. Not built: the benign-set rule for every other `GIT_*` and `GH_*` name, and the examples `GIT_OBJECT_DIRECTORY=x git commit`, `GH_PAGER=x gh pr view` and a worktree-side `GIT_INDEX_FILE` to the primary's index, which row A reads as a target or does not judge). A `GIT_*` or `GH_*` variable
set as a prefix or by an earlier `export` in the command denies, whatever the
target, unless it is in a closed benign set: `GIT_TERMINAL_PROMPT`,
`GIT_OPTIONAL_LOCKS`, `GIT_AUTHOR_NAME`, `GIT_AUTHOR_EMAIL`,
`GIT_AUTHOR_DATE`, `GIT_COMMITTER_NAME`, `GIT_COMMITTER_EMAIL`,
`GIT_COMMITTER_DATE`, `GH_PROMPT_DISABLED`, `GH_NO_UPDATE_NOTIFIER`. The rest
can redirect the index, the object store or the exec path, or run a command
(`GIT_INDEX_FILE`, `GIT_OBJECT_DIRECTORY`, `GIT_EXEC_PATH`, `GIT_SSH_COMMAND`,
`GIT_EXTERNAL_DIFF`, `GIT_PAGER`, `GIT_TRACE` with a path, `GIT_CONFIG_*`,
`GH_PAGER`, ...), and listing the safe ones is shorter than listing the
dangerous ones. `GIT_DIR` and `GIT_WORK_TREE` are read as targets instead
(the classification above), not denied by this rule.

**(W) Write-bearing flags, for every target** (built in part, 2026-12-16, nexus-h0krx.12: `--output`, `archive -o`, `format-patch -o` and `--output-directory`, `merge-file`'s first file and the `bundle create` file are placed by where they resolve when the command runs outside the primary; `bugreport`, `diagnose` and the other verbs below are not built). Some flags make git itself
write a file at a path the command names. The list is closed:

- `--output=<file>` (or `--output <file>`) on `diff`, `log`, `show`,
  `whatchanged`, `diff-tree`, `diff-index`, `diff-files`, `range-diff` and
  `format-patch`;
- `-o`/`--output-directory` on `format-patch`;
- `-o`/`--output` on `archive`, `bugreport` and `diagnose`;
- the `<file>` argument of `bundle create`.

Phase 1 checks the list against the documentation of the git version it
pins, and a test prints it. From any cwd and whatever the target, in the
session repository or any other, such a flag denies when its path argument
resolves inside the primary's tree. An abbreviation git would accept for a
long flag on the list (`--out=`, `--outp`, `--output-dir`) is read as that
flag, for every target. The path is resolved and classified the same way as
a target (relative to the directory the command runs in, a nonexistent path
by its nearest existing ancestor, a path inside the common `.git` directory
counting as the primary, a nested linked worktree not counting), and an
unresolvable path counts as the primary. So `git -C <wt> log
--output=<primary>/x` denies, and `git -C <wt> log --output=/tmp/scratch/x`
passes. `-p`/`--paginate` and `grep -O` start a pager, not a write to a path,
so they are not W: `-p` is row A's, and `grep -O` takes a command as its
value, so it is handled exactly like the command-running `-c` values (row A
when the target is the primary, row C otherwise; see row C).

**(G) gh and hub aimed at the primary** (not built, 2026-11-30). A target is the primary and the
command is a `gh` or `hub` verb not on their read-only allowlists. gh's:
`pr view|list|diff|checks|status`, `issue view|list|status`,
`run view|list`, `workflow view|list`, `repo view`, `release view|list`,
`search ...`, `auth status`, and `api` with no `-X`/`--method` other than
`GET` and no `-f`/`-F`/`--field`/`--raw-field`/`--input` (they make it a
POST). gh's global `-R`/`--repo` is skipped to reach the verb; a user-defined
gh alias or extension is not on the list. hub forwards git verbs, so a hub
command is read as git under row A; hub's own verbs are not on the list. This
row replaces nexus-0l6zh's HEAD-mover rules (Gap 3), denies more of gh's
surface than they did, and applies only to the primary; in a linked worktree,
`gh pr checkout` moves that worktree's own HEAD and is allowed.

**(B) Shared-state writes, from any checkout of the session repository** (not built, 2026-11-30, apart from the seatbelt rows B1).

- B1. The seatbelt's rows, text and state, unchanged: force and destructive
  pushes, `branch -D`/`-M`, reflog expire and delete, `gc --prune`,
  `git prune`, `update-ref -d`, `filter-branch`/`filter-repo`, `stash
  drop`/`clear`, `worktree remove --force`, config writes of
  `core.hooksPath`, `core.fsmonitor`, `core.sshCommand`, `include.*`,
  `includeIf.*` and any `--global`/`--system` write; and, when the target has
  something to lose, `checkout` with a pathspec or `-f`, `switch -f`,
  `restore` of the working tree, `reset --hard`/`--merge`/`--keep`, `rm -f`,
  `stash` push, and `clean` whose dry run lists anything. Keeping every
  seatbelt row makes `target` a deny-superset of `seatbelt`, so a project's
  `target` cannot loosen a user's seatbelt (Gap 5). A Phase 1 test checks
  the superset over the whole suite. The state rows firing in linked
  worktrees refines ruling 2 (Decided at accept, item 3).
- B2. Other writes to shared config: any `git config` write that lands in
  the common `.git/config` (every write without `--worktree`, and a
  `--worktree` write when `extensions.worktreeConfig` is off, since git then
  writes the common file); `remote add`, `set-url`, `remove`, `rename`;
  setting the upstream of a branch that is not the target worktree's own;
  `sparse-checkout set|add|init|disable|reapply` when
  `extensions.worktreeConfig` is off (it then writes `core.sparseCheckout`
  to the common config). Config reads are allowed.
- B3. `worktree remove`, `move`, `lock`, `unlock`, `prune` and `repair`.
  `repair` rewrites other worktrees' links. Own-tree removal and
  `lock`/`unlock` extend ruling 3 (Decided at accept, items 1 and 2).
- B4. Deleting, moving or force-setting a branch that is checked out in
  another worktree: `branch -d/-D/-m/-M/-f`, `checkout -B`, `switch -C`,
  `update-ref` naming it. The hook reads `git worktree list --porcelain` to
  know which branches are checked out where. Tags are not checked out, so
  `tag -d` is not a B4 case. Git refuses some of these forms itself; the
  tests assert the hook denies first. Also in B4: `worktree add -B`, `-f` or
  `--force` from any checkout (they reset or reuse a branch another worktree
  may hold), and a self-refspec, `git push . <src>:<dst>` or `git fetch .
  <src>:<dst>` (or any fetch with a `<src>:<dst>` refspec), whose destination
  is a branch checked out in another worktree; the hook reads the
  destination from the refspec. A self-refspec whose destination is not
  checked out anywhere is allowed outside the primary. The force-set forms
  extend ruling 3 (Decided at accept, item 4).
- Scope of refs not checked out: tags (`tag`, `tag -f`, `tag -d`) and
  branches no worktree has checked out (`branch -f`, `branch -d`) are shared
  refs, but moving them does not touch any checkout's index or tree, so they
  are allowed from a linked worktree and denied in the primary only by row A.
- B5. `stash pop`, `stash drop`, `stash clear` (`refs/stash` is one stack for
  every worktree, so popping "my" entry can pop a sibling's), and `gc`,
  `prune`, `repack -d`, `reflog expire`, `maintenance run`/`start`/`register`.
  `stash push` and `stash apply <sha>` stay allowed outside the seatbelt's
  state row.
- B6. Other shared refs: `notes add|append|copy|edit|merge|remove|prune`,
  `replace` (any write form), `update-ref --stdin` (it can name any ref, and
  the hook cannot read stdin), and `symbolic-ref` writes.
- B7. Shared storage: `submodule add|init|deinit|update|sync|absorbgitdirs`
  (they write `.git/modules` and the common config), and `lfs
  install|uninstall|prune|migrate` (hooks, config, the shared LFS store,
  history). `lfs fetch`, `pull` and `checkout` are allowed outside the
  primary. B6, B7 and row G extend ruling 3 (Decided at accept, item 5).

**Outside the guard: writes that are not git.** `rm`, `cp`, `mv`, `sed -i`,
a redirect, or Claude Code's Edit and Write tools aimed at files in the
primary are not git commands and this guard does not read them. Worktree
rule 3 (no edits in the primary) holds there by guidance only. A file git
itself writes into the primary through a write-bearing flag is a git write,
and row W above covers it.

**(C) Hidden commands that could reach the primary** (not built, 2026-11-30). Sam's ruling 4 scopes
row C to hidden text that names git, so every trigger below requires a
**git word**: a standalone word `git`, `gh` or `hub` (or a path ending
`/git`, `/gh`, `/hub`, with or without `.exe`) in the hidden text or the
argv. A trigger without one is not row C. Ruling 4 names `bash -c`, `sh
-c`, `eval`, a pipe into `sh`, `xargs git`, `find -exec git` and a variable
as the command word; the shell, runner and expansion bullets below carry
those, spelled out for each shell and runner. The interpreter trigger
extends ruling 4 (Decided at accept, item 5). The unrecognised-wrapper,
git-command-running and loopback-ssh bullets came from the round-1 and
round-2 critiques; Sam ruled on each (Decided at accept, items 6 to 8). The
triggers:

- a command word that is or contains an expansion (`$G status`,
  `"${GIT}" commit`, `$(which git)`, a backtick), unless the hook resolves the
  word to a literal that is not git, gh or hub (`PY=/usr/bin/python3; $PY
  x.py` resolves and is not row C; `$G commit` with `G` unset or set
  elsewhere does not resolve and is);
- a shell given a string that holds a git word: `bash`, `sh`, `zsh`, `dash`,
  `ksh`, `fish` with `-c`, or fed by a pipe, a heredoc or a here-string;
  `eval`; `source` or `.` of a non-literal path;
- a command runner whose arguments hold a git word: `xargs`, `find
  -exec`/`-execdir`/`-ok`, `parallel`, `env -S`, `watch`, `script -c`, `su
  -c`, `flock ... -c`, and any wrapper the seatbelt skips (`nohup`,
  `timeout`, `sudo`, `nice`, `exec`, `command`, `env`) around one of these;
- an unrecognised command word, one that is not git, gh, hub, a shell, a
  runner, an interpreter, a wrapper the seatbelt knows or a reader (below),
  whose arguments hold a standalone `git`, `gh` or `hub` word (or a path
  ending `/git`, `/gh`, `/hub`) followed directly by a git verb (a name on
  the list of git's built-in commands, which Phase 1 takes from the pinned
  git and a test prints), a gh or hub subcommand, or a git global option
  (`-C`, `-c`, `--git-dir`, `--work-tree`, `--exec-path`, `--namespace`,
  `--bare`, `-P`/`--no-pager`, `--literal-pathspecs` and the rest of git's
  documented global options). Every word of the argv is scanned, those after
  `run`, `exec` and `--` included, so `caffeinate git commit`, `setsid git
  commit`, `uv run git status` and `direnv exec . git commit` trigger, and
  `which git` and `echo git` do not (no verb follows). A closed reader list
  never triggers, whatever follows the word: `grep`, `rg`, `which`, `type`,
  `echo`, `printf`, `man`. So `grep git AGENTS.md` and `grep git commit.txt`
  pass. A known false deny, in the primary only: a command outside the
  reader list whose arguments happen to read `git <verb>` as plain text
  (`ack git commit`, `wc -l git status`). The seatbelt's wrapper list is a
  fixed set; this bullet covers the wrappers it does not name, without
  listing them;
- an interpreter given inline program text that holds a git word
  (`python`/`python3`, `node`, `perl`, `ruby` with `-c`/`-e`, or fed by a pipe
  or heredoc). This catches a `subprocess.run(["git", ...])`; it also
  re-creates, in the primary only, the false denial of a python heredoc that
  merely mentions git (R3). A script on disk run by an interpreter (`python
  x.py`, `uv run x.py`, `make`, `npm run`) is the named gap;
- git's own command-running forms that row A cannot see: `rebase
  --exec`/`-x`, `bisect run`, `submodule foreach`, `difftool --extcmd`/`-x`,
  and the like, where the command is an argument to an ordinary verb, when
  the target is not the primary; and, also when the target is not the
  primary, the command-running `-c` values (`-c alias.*=!...`, `-c
  core.sshCommand`, `-c core.fsmonitor`, `-c diff.external`, `-c core.pager`,
  `-c core.editor`, `-c sequence.editor`), `--upload-pack`/`--receive-pack`
  and `grep -O<command>`. Each case has one home. When the target is the
  primary, all of these are row A's: none is on its allowlist, so row A
  denies them first. When the target is a linked worktree or elsewhere, row
  A cannot see them, so they are row C's, and their value is hidden text:
  it denies when it holds a git word and names the primary by the
  primary-path check below (any spelling of the primary's path the hook
  derives, or the string `CLAUDE_PROJECT_DIR`). That is the one reading.
  A worktree-local alias whose value does not name the primary passes;
- `ssh` to a loopback name (`localhost`, `127.0.0.0/8`, `::1`, the machine's
  own host name and its `.local` form) whose remote command holds a git word
  and the primary's path. It runs on this machine; it is read as hidden text
  whose outer directory is the account home, so it denies through the
  primary-path check below. An alias in `~/.ssh/config` that maps to this
  machine is a named gap.

Row C denies when the outer command's target set (the payload cwd as moved by
any `cd`, `-C` and the rest) includes the primary, or when the hidden text
contains the primary's path in any spelling the hook can derive (absolute,
real path, `~/`-relative, MSYS `/c/...`, Windows `C:\` and `C:/`) or the
string `CLAUDE_PROJECT_DIR`. So a `bash -c 'git -C /primary commit'` sent
from a linked worktree is denied. The message: "spell the command plainly, as
its own command, with its target written as a literal path, so the guard can
read it". Hidden text whose outer target is not the primary and that does
not name the primary is allowed (Sam's ruling 4). The gaps, named: a B row
reached through hidden text from a linked worktree; scripts on disk; hidden
text that reaches the primary by a relative or computed spelling (`bash -c
'cd ../../.. && git commit'` from a worktree nested inside the primary, or a
path built at run time), which no substring check can see; and `ssh` to a
host alias that `~/.ssh/config` maps to this machine, since the hook does not
read ssh config.

**Allowed.** Commit, add, reset, checkout, restore, rebase, merge,
cherry-pick, a non-force push of the worktree's own branch, fetch, `worktree
add` and gh's local movers, in a linked worktree, unless a B row fires. B1
does fire there: its state rows deny `reset --hard`, `checkout -- <path>`,
`restore`, `clean` and the rest when the worktree has something to lose
(Decided at accept, item 3). Also allowed: any command in a repository that
is not the session repository, beyond the rules that hold for every target
(the seatbelt rows, the environment rule and row W), and `ssh` to another
host. The `remote-test-hosts` file and its carve-out retire;
`_git_admit.py`'s shapes are not needed.

**Failure paths fail closed.** "Unresolvable counts as the primary" must hold
when the hook itself fails, not only when a path is unreadable. Under
`target`, the guard calls the target rule inside its own handler, as
`_admission` does today, because `run_hook(fail_closed=False)` would
otherwise allow on a crash; `_git_target` is imported lazily inside that
handler, so an import error is caught there too. On an exception, a tokenize
failure (an unclosed quote, which the seatbelt passes today), or a git spawn
that fails or times out, the command is denied whenever its text has a git
word anywhere (as defined under row C) or a row C trigger, and allowed
otherwise. There is no exemption for a cwd already classified: bash runs the
lines before a later quote error, and an unparsed relative `cd`, `-C` or
`--git-dir` from a linked worktree can reach the primary. Each git spawn has
a timeout of at most 1.5 seconds, and the rule keeps a total budget of about
3 seconds across its spawns, inside the hook's 5-second registration
timeout; when the budget runs out the same fail-closed rule applies. On
Windows, process start-up (`uv`, the interpreter, each git spawn) is slower:
Phase 1 measures the hook's start-up p95 on native Windows and sets the
total budget to 4 seconds minus that figure, with a floor of 1.5 seconds,
so the whole hook still answers inside 5. The deny says the state could not
be read and names the step.

**Hand-back (Sam's ruling 2).** RDR-184's rule that a subagent hands back
diffs instead of committing holds in the primary mechanically, through (A).
In the session's own linked worktree, where a main session and its
subagents share one index, it holds by guidance only: the amended Git row
(Decision 4) and the orchestration skill.

**Deny text.** One short message per row, each naming the target it
resolved and the working shape: for (A) and (G), as built, "In your
worktree, use && after cd or git -C. Else stop and hand back; do not reword
or reroute" (the 2026-11-29 wording, "run it in a linked worktree, or hand
back the diff", is superseded); for (B), which row and why the state is
shared; for (W), which flag, the path it resolved, and "write the file
outside the primary, or hand it back"; for (C), the spell-it-plainly
sentence; for a failure path, which step could not be read. No message is
longer than 400 bytes.

#### Decision 2: The setting, and strict during the soak

- `SETTINGS["subagent_git"]` accepts `"seatbelt"`, `"target"`, `"strict"` in
  both `_audience.py` copies; order `seatbelt` < `target` < `strict`, strictest
  wins, as RDR-259 Decision 3. `guard_mode` returns one of the three and still
  answers strict on any error. The failure table (RDR-259 Decision 4) is
  unchanged during the soak: an unreadable file forces strict.
- **Strict during the soak runs both rules**: the old scan, then the target
  rule, denying when either denies. So `strict` is a deny-superset of
  `target`, and a user's `strict`, or a stale `"strict"` in a feature branch's
  copy of `project.json` (RDR-259 reads the strictest of the session root's
  working tree and `HEAD` and the payload checkout), never runs a weaker rule
  than nexus's `target`. A Phase 1 test checks the subset law over the whole
  suite and the replay fixture: every command `target` denies, `strict`
  denies; every command `seatbelt` denies, `target` denies.
- **The HEAD-ask trigger.** Today the guard asks the committed copy of the
  project file only when the strict scan would deny (Technical Environment).
  Phase 3 deletes that scan, so the trigger changes now: under a working-tree
  mode below `target`, the guard asks `HEAD` when the command text has a
  `git`, `gh` or `hub` word in command position or a row C trigger. The
  trigger itself is text only. The `HEAD` read it starts is one git process
  (RDR-259 Decision 1), and only in a repository whose index names a
  `.nexus/project.json`; a repository without one starts none. Spawn cost for
  plugin users: today the read starts only on a command the strict scan would
  deny; with this trigger it starts on every git, gh or hub command in such a
  repository, one `git cat-file` each. Plugin users on the seatbelt in a
  repository with no project file pay nothing new. Phase 1's latency
  done-when measures the cost under seatbelt as well as target.
- **The old scan's verdict under `target`.** Phase 2 logs the old scan's
  verdict beside each oracle line. That is a code path added in Phase 1: under
  `target`, after the target rule has answered, the guard runs the old scan's
  text-only check inside its own handler, inside the time budget, and never
  lets it deny or raise. It is off under `seatbelt` and `strict`, and Phase 3
  deletes it with the scan.
- `docs/settings.md` gains the value and its row; the key table test keeps
  the doc and `SETTINGS` in step.
- `tests/plugin-audience.yaml`: a new module entry for
  `hooks/scripts/routing/_git_target.py` (wrapper, predicates, `not_injected`
  for its constants of 40 characters or more, each deny message declared
  `injected`); the Git row's changed text and evidence line (Decision 4); and
  the Phase 2 oracle's predicate (Phase 2 Step 2), which runs inside the
  existing PreToolUse guard and the existing SubagentStop shim
  (`hooks/scripts/nx_hook_shim.py`), only under `target`; the shim's
  manifest entry gains that predicate. No hook registration is added or
  changed.

#### Decision 3: What `strict` means after the soak

Phase 3 deletes the proximity scan. `strict` stays an accepted value, so no
existing file reports a problem, and from then on runs the target rule; the
order becomes `seatbelt` < `target` = `strict`. A forced strict (an
unreadable or malformed project file) therefore means the target rule. That
is a loosening against today, where a forced strict runs the full scan: a
broken file in nexus will then allow commits in a linked worktree that today
it denies. RDR-259's "safety keys fail toward the protection" still holds in
the sense that the forced value is the strictest rule that exists. The
`forced_strict_clause` text and the settings validator say so.

#### Decision 4: The SubagentStart Git row

The row's text says "linked worktrees exempt", which tells an agent in a
shared session worktree that it may commit, the opposite of ruling 2's
guidance. Under `target` and `strict` the row changes to: "| Git | The
primary checkout is read-only for agents: a hook denies non-read git it can
see; the seatbelt list applies. After `cd`, use `&&` or `git -C`. In a worktree
your caller also works in, hand back diffs+paths unless your brief says to
commit. |" (amended 2026-11-30: row A only, so the hook denies the git
commands aimed at the primary that it can see and the seatbelt's list applies;
amended 2026-12-16: the "shared state is guidance only" sentence went and the
`cd` sentence came in, for the same byte count, because the SubagentStart
total has a byte budget with no room to grow). The constant is in the wheel
(`src/nexus/hooks/subagent_start.py`); its audience entry's evidence names
both values. This is why Phase 1 needs a full conexus PyPI release, not the
plugin-only fast lane.

```text
// Illustrative interface; verify during implementation
_git_target.verdict(command: str, cwd: str, payload: dict,
                    resolver: Resolver, budget_s: float = 3.0) -> Verdict | None
    # None: allow. Verdict(row: "A" | "G" | "B1".."B7" | "C" | "FAIL", target: str, reason: str)
Resolver.classify(path: str) -> "primary" | "worktree" | "elsewhere"   # raises on spawn failure or timeout
_git_target.split_with_separators(tokens) -> list[tuple[list[str], str]]   # new; keeps &&, ;, ||, |, &
```

The resolver is passed in, so a test can hand in one that raises or hangs
without a test-only switch in the product.

### Existing Infrastructure Audit

| Proposed Component | Existing Module | Decision |
| --- | --- | --- |
| Tokenizer | `_user_git_seatbelt.py` | Reuse its tokens. |
| Separator-preserving split, cd grammar | none (`_split_commands` drops separators) | New, in `_git_target.py`. |
| Seatbelt rows (B1) | `_user_git_seatbelt.py` | Reuse unchanged; target runs them first. |
| Target classification, A, G, B2-B7, C, failure paths | none | New: `routing/_git_target.py`, under the 1,500-line cap. |
| Proximity scan, admitted shapes, gh/hub matchers (`_gh_match`, `_first_hub_command`), remote-host carve-out | `subagent_git_write_requires_orchestrator.py`, `_git_admit.py`, `_audience.remote_test_hosts` | Replace: kept through the soak inside `strict`, deleted in Phase 3. |
| Mode reader | `_audience.py` (both copies) | Extend: third value; strict runs both rules. |
| SubagentStart Git row | `src/nexus/hooks/subagent_start.py` | Extend: shown for target; text amended. |

### Decision Rationale

The evidence says the guard's value lies in one narrow class, writes to the
primary's tree, index or HEAD (R2), and its cost lies everywhere else (R1,
R3). A rule keyed on the target protects that class by construction and
leaves the rest alone. Round 4's objection to structural parsing (R4) was
against parsing to find writes; here parsing finds only the target, and in
the primary the rule is an allowlist closed per verb and per flag that fails
closed on whatever it cannot read, including its own exceptions and
timeouts. The bypass catalogue of rounds 1 to 9 (newline separators, quote
and backslash fusion, flag padding, spliced expansions) does not reopen: each
of those shapes yields a verb or flag not on the allowlist, an expansion in
the command word (row C), or a tokenize failure, and all of them deny in the
primary. The new exposure is the inverse one, a target misread as a linked
worktree, which Risk 1 covers.

Shipping as a third value rather than changing `strict` keeps nexus's
rollback to one line of `.nexus/project.json` during the soak and leaves
every plugin user where they are.

## Alternatives Considered

### Alternative 1: Keep strict (the proximity scan) and keep admitting shapes

**Description**: Continue nexus-5y47c's path: widen the read-only exemption,
trust `cd <worktree> &&` chains, admit fetch and scratch repositories (the
11-25 analysis's recommendations 1 to 3, estimated to remove about 76% of
trips).

**Pros**: No new module; the bypass catalogue stays closed by the same scan.

**Cons**: 8.5.9 already took part of this path and denials fell only from
about 178 to about 147 a day (R1). Each admitted shape is a new allow path
the scan's thesis cannot protect, so the cost of review grows with every
fix (R3, R4).

**Reason for rejection**: Sam's ruling 1. It reduces the false denials
without changing what produces them.

### Alternative 2: Seatbelt only for nexus

**Description**: Drop `subagent_git: "strict"` from nexus's project file.

**Pros**: Removes the cost at once; no code.

**Cons**: The seatbelt's state rows do catch the nexus-3c92m incident
itself (`checkout -- <file>` with changes to lose). They do not catch the
real catches R2 names: `git checkout --detach`, a branch switch or `gh pr
checkout` in the primary moves HEAD under the main session, and `git add` or
`commit` in the primary is RDR-184 Gap 4's shared-index sweep. Nor do they
cover rows B2 to B7.

**Reason for rejection**: Sam's ruling 1; it gives up the one class that
earns the guard.

### Briefly Rejected

- **Change `strict` in place, no soak**: one release with no way back but a
  revert and another release, and no soak measurement.
- **Deny all hidden git everywhere**: the audit's own scan scripts and the
  python-heredoc class (R3) would keep tripping in linked worktrees where
  they cannot reach the primary.
- **Treat interpreter inline text as a gap too**: it leaves a
  `subprocess.run(["git", "commit"])` from the primary unguarded, the cheapest
  hidden write there is; the cost of catching it falls only in the primary.

## Trade-offs

### Consequences

- Positive: nexus guard denials should fall from about 150 a day to the
  primary-and-shared-state class; the target is under 10 a day (Phase 2).
- Positive: about 6,000 lines of guard and its tests leave the tree in
  Phase 3.
- Negative: in a session's own linked worktree, a subagent may commit or
  stage in an index the main session also uses. That is RDR-184 Gap 4 in a
  smaller place, accepted by Sam's ruling 2.
- Negative: hidden commands and scripts on disk in a linked worktree are not
  read, so a B row can be reached that way.
- Negative: after Phase 3, a forced strict is weaker than today's (Decision 3).
- Negative: gh commands that only change the remote (`gh pr create`, `gh pr
  merge`) are denied from the primary, where nexus-0l6zh allowed them; an
  agent runs them from a linked worktree or hands them back.

### Risks and Mitigations

- **Risk 1**: the tokenizer or the new split misreads a target and a primary
  write passes. **Mitigation**: unresolvable targets count as the primary;
  every `cd` form has a deny test; failures fail closed; the replay fixture;
  and the Phase 2 oracle, which watches the primary's state rather than
  either parser.
- **Risk 2**: flipping `.nexus/project.json` before the release is installed
  everywhere. **Mitigation**: A2.4: an old plugin reads `target` as strict
  and reports it. Flip after the release is installed anyway.
- **Risk 3**: git spawns per call (classification, worktree list) slow every
  subagent Bash call, or a hung git stalls it. **Mitigation**: spawn only when
  the command has a git, gh or hub word in command position or a row C
  trigger; the 1.5-second spawn and 3-second total caps; the latency
  done-when in Phase 1.
- **Risk 4**: strict running both rules during the soak doubles strict's
  false denials for anyone on strict. **Mitigation**: nexus moves to `target`
  in Phase 2; strict is then only for users who chose it, until Phase 3.

### Failure Modes

- A false allow is silent; the Phase 2 oracle is how it is seen.
- A false deny is visible in the hand-back; the deny text names the target
  and row, so the agent or the reader can see the misread.
- git cannot be started or times out, the tokenizer fails, or the rule
  raises: denied by the failure-path rule, with the step named.

## Implementation Plan

### Prerequisites

- [ ] Sam accepts this RDR (the five extensions are already decided; see
  "Decided at accept").
- [ ] At accept, the epic and phase beads below are created (Sam's ruling 5).

### Minimum Viable Validation

Phase 1's behaviour suite: the hook run as a subprocess against real tmp
repositories (a primary, two linked worktrees one of them nested inside the
primary's directory, another repository, a scratch repository) denies `git
checkout -q --detach`, `git log --output=f` and the nexus-3c92m incident commands
that are spelled as a git command (the ones in the bypass catalogue's `DENIED` set)
from the primary cwd, and allows a commit in a linked worktree reached by `cd <wt>
&&`, `git -C <wt>` and `W=<wt>; git -C "$W"`. (`gh pr checkout` is not denied: gh is
an accepted gap, amendment 2026-11-30.)

### Phase 1: `target` mode

Test first. Every test drives the hook as a subprocess with a real payload
against real repositories, except the injected-resolver tests, which call
`verdict` with a resolver that raises or sleeps.

#### Step 1: Spikes

A2.2 and A2.5 against real repositories, results on the Phase 1 bead before
any implementation code.

#### Step 2: Tests, from one case table

All deny and allow cases live in one table (command, cwd, expected verdict,
expected row), and the tests are generated from it. A non-vacuity test fails
unless the table has at least one deny case for every row that is built (A, S for
the seatbelt, FAIL), for every seatbelt form the case table lists, every `cd`
form in Decision 1's table, every exec-bearing flag and prefix in row A, each of
`GIT_DIR`, `GIT_WORK_TREE` and `GIT_INDEX_FILE`, every symlink and same-command-link form,
and every failure path; at least one allow case for every verb on the read-only
allowlist (run in the primary) and for every false-denial class below; and
unless the number of executed cases equals the table's length with zero
skipped. The test reads the verb lists from the module's own tables, so a
verb added to a table without a case fails it.

- **Deny, row A**: commit, add, checkout `--detach`, switch, reset, stash
  push, push, a `worktree add` that breaks its conditions, a fetch that
  breaks its conditions; each through cwd, `-C`, every `cd` form,
  `GIT_DIR=`, `--git-dir=<common>` with `--work-tree=<wt>`, and an
  unresolvable `-C "$(...)"`; and each exec-bearing global, prefix and flag on
  an allowlisted verb (`git -c core.fsmonitor=x status`, `git log
  --output=f`, `git grep -O x`, `git -c diff.external=x diff`, `git -c
  alias.x='!sh' x`, `git fetch --upload-pack=x`, `PAGER=x git log`), with
  abbreviations (`git diff --ext-d`, `git log --out=f`); `git rebase --exec
  x`, `git bisect run x` and `git submodule foreach x` from the primary cwd
  (row A, which runs before row C);
  `--git-dir=<worktree gitdir> --work-tree=<primary> commit` from a linked
  worktree; `cd <primary>/no/such/dir; git commit` (classified by the nearest
  existing ancestor); `cd X || return; git commit` with X the primary's
  sibling and the cwd the primary; a git command inside a function, a `for`
  loop, a `case` arm and a `trap` from the primary cwd; unquoted `-C C:\x` on
  Windows.
- **Deny, environment, for every target** (not built, amendment 2026-11-30, except `GIT_DIR`, `GIT_WORK_TREE` and `GIT_INDEX_FILE`, which row A reads as targets): from a linked worktree,
  `GIT_INDEX_FILE=<primary>/.git/index git add f`, `GIT_OBJECT_DIRECTORY=x
  git commit`, `GIT_EXEC_PATH=x git status`, `GIT_TRACE=/tmp/t git status`,
  `GIT_SSH_COMMAND=x git fetch`, `GH_PAGER=x gh pr view`, and `export
  GIT_EXTERNAL_DIFF=x; git diff`. Allow: `GIT_TERMINAL_PROMPT=0 git fetch`,
  `GIT_AUTHOR_NAME=a git commit` in a linked worktree.
- **Deny, row W, for every target** (not built, amendment 2026-11-30): from a linked worktree cwd, `git -C
  <wt> log --output=<primary>/x`, `git -C <wt> log --out=<primary>/x` (an
  abbreviation), `git -C <wt> format-patch -o <primary>/patches HEAD~1`,
  `git -C <wt> archive -o <primary>/a.tar HEAD`, `git -C <wt> bundle create
  <primary>/b.bundle HEAD`, `git -C <wt> diff --output=<primary>/.git/x`
  (inside the common dir), `git -C /tmp/other-repo log
  --output=<primary>/x` (another repository), and `git -C <wt> log
  --output="$(pwd)/../x"` (unresolvable, so it counts as the primary).
  Allow: `git -C <wt> log --output=/tmp/scratch/x` and `--output=<wt>/x`
  (inside the nested worktree, which is not the primary).
- **Deny, row G** (not built, amendment 2026-11-30): `gh pr checkout`, `gh co`, `gh repo sync`, `gh pr merge
  -d`, `gh issue develop -c`, `gh api -X POST`, a gh alias, `hub checkout`,
  `hub sync`, from the primary cwd and through `cd`.
- **Deny, B1 to B7** (not built, amendment 2026-11-30), apart from the seatbelt's own rows (S): one test per seatbelt row in a linked worktree; B2
  config write, `--worktree` write without `extensions.worktreeConfig`,
  `remote set-url`, upstream of another branch, `sparse-checkout set`; B3
  `worktree remove` of a sibling and of its own tree, `lock`, `repair`; B4
  `branch -D`, `branch -f`, `switch -C` and `update-ref` of the other
  worktree's branch, `worktree add -B`, `-f` and `--force`, `git push .
  HEAD:develop` and `git fetch . x:develop` while the primary has `develop`
  checked out; B5 `stash pop` of a sibling's entry, `gc`, `maintenance
  run`; B6 `notes add`, `replace`, `update-ref --stdin`; B7 `submodule
  update`, `lfs prune`.
- **Deny, row C** (not built, amendment 2026-11-30): from the primary cwd, `bash -c 'git status'`, `eval`, `|
  sh`, `xargs git`, `find -exec git`, `$G commit`, `python3 -c
  'import subprocess; subprocess.run(["git","commit"])'`, `ssh localhost 'cd
  <primary> && git commit'`, `caffeinate git commit`, `setsid git commit`,
  `uv run git status`, `direnv exec . git commit`; from a linked worktree,
  `bash -c 'git -C <primary> commit'` and the same with the primary's `~/`,
  real-path and Windows spellings. Known false deny, pinned as a deny case so
  a change to it is seen: `ack git commit` from the primary cwd. Allow, row
  C's qualifier: from the primary cwd, `bash -c 'ls -la'`, `xargs wc -l`,
  `PY=/usr/bin/python3; $PY -c 'print(1)'`, `grep git AGENTS.md`, `grep git
  commit.txt`, `rg git docs`, `which git`, `echo git`, and `ssh localhost
  'git -C /tmp/scratch status'` (no primary path). From a linked worktree,
  `git -C <wt> rebase --exec 'git -C <primary> commit'`, `git -C <wt> bisect
  run 'git -C <primary> commit'`, `git -C <wt> submodule foreach 'git -C
  <primary> commit'` and `git -C <wt> grep -O'git -C <primary> commit' x`
  deny as row C, and so does `git -C <wt> -c alias.x='!git -C <primary> commit -m
  x' x` (row C: row A cannot see a `-c` value when the target is the
  worktree); from the same cwd, `git -C <wt> -c alias.st='!git status' st`, a
  worktree-local alias that does not name the primary, is allowed. From the
  primary, `git -c alias.x='!sh' x` denies as row A, not row C.
- **Deny, failure paths**: a resolver that raises; a resolver that hangs
  past the spawn timeout and past the total budget (the hook still answers
  inside 5 seconds, on Windows too); an `_git_target` import that fails; an
  unclosed quote from the primary cwd; an unclosed quote on a later line
  after `cd ../../.. && git commit -m x` from the nested worktree's cwd
  (`.claude/worktrees/<name>`, three levels below the primary), which bash
  would run before the quote error; a `git` binary that cannot be started.
  Allow on a failure path: an unclosed quote in a command with no git word
  and no row C trigger (`echo 'unclosed`).
- Each deny case asserts the repository's state (HEAD, index, refs, stash,
  config, worktree list) is unchanged afterwards.
- **Allow, one per false-denial class the audit and resample sampled**: a
  commit and add in a linked worktree by cwd, `cd`, `-C` and `VAR=` forms,
  including the worktree nested inside the primary; read-only git in the
  primary (`log -- scripts/git-push-develop.sh`, `merge-base --is-ancestor`,
  `stash list | head`, `grep` for a verb word); read-only git with sed or awk
  in the same command; a python heredoc that mentions git in a linked
  worktree; a scratch-repository `init`, `config` and commit; a conditioned
  fetch and `worktree add` from the primary; a non-force push of the
  worktree's branch; `gh pr view` from the primary and `gh pr checkout` in a
  linked worktree; `ssh <other host> 'cd x && git checkout ...'`; `bash -c
  'git commit'` in a linked worktree; the main session's `git commit` in the
  primary.
- **Bypass catalogue**: nexus-3c92m rounds 1 to 9, run in the primary, all
  deny.
- **Replay fixture**: the resample's 100 commands, scrubbed, each with its
  expected verdict; the read-only allowlist table is derived from its
  read-only rows.
- **Subset laws**: over the whole table and the replay fixture, seatbelt's
  denials are a subset of target's, and target's of strict's.
- **Windows paths**: `-C "C:\x"`, `C:/x`, `/c/x`, and a backslash path the
  tokenizer cannot resolve, which must deny in the primary.
- **Settings**: `target` parsed, ordered and combined in both `_audience.py`
  copies; an unknown value still forces strict; the HEAD-ask fires under
  seatbelt for a `git` word and starts no process for `ls`; the docs table
  test; the amended Git row under target and strict, none under seatbelt.

#### Step 3: Implementation

`routing/_git_target.py`; `body()` dispatches `target` to it after the
seatbelt rows and `strict` to the old scan and then to it; the `SETTINGS`
third value in both copies; the HEAD-ask trigger; `docs/settings.md`; the
Git row (Decision 4); the audience manifest entries; the Phase 2 oracle code,
off unless the mode is `target`; `changelog/unreleased/<bead-id>.md`.

#### Step 4: Review and push

code-review-expert and substantive-critic with a "Ship when" line, then
test-validator. Before each push, `uv run scripts/windows_hand_test.py
--check`, and the listed tests (or `--set`) on native Windows (rule 14).

**Done when**: the Step 2 table runs green on macOS and native Windows with
the non-vacuity test passing; the hook's latency over the table's allow cases
is at most 400 ms at p95 on macOS and 1,000 ms on native Windows, under
`target` and under `seatbelt` in a repository with a tracked project file
(the HEAD-ask cost), with the current guard's figures on the same cases
recorded beside them; the Windows start-up p95 and the total budget derived
from it are recorded on the bead; each new source file is under the
1,500-line cap and each test file under 1,000; both
reviewers' blockers are fixed; the change ships in a conexus PyPI release
(Sam's).

### Phase 2: nexus switches on, and the soak

#### Step 1: Flip

Before the flip, the Windows hook p95 is re-measured on an idle qwent (no CI leg or
other run holding it) and recorded on the bead against the 1,000 ms ceiling
(Decided at accept, item 10). After the release is installed, one commit sets `.nexus/project.json`
`subagent_git` to `"target"`. Windows `--check` before the push.

#### Step 2: The oracle

Comparing target against strict would measure regressions against strict,
not safety. The soak's oracle watches the primary instead. For each subagent
Bash call under `target` whose text has a git word (or an expansion followed by a
git verb), the existing PreToolUse guard takes a snapshot of the primary: HEAD,
a hash of `.git/index`, a hash of `git status --porcelain`, the stash list,
the worktree list, a hash of `for-each-ref`, and a hash of the common
`.git/config`. It compares the snapshot with the newest one stored for the
same repository (by any session) and writes a line to the routing log when
any part changed, naming the stored snapshot's command as the candidate;
then it stores the new snapshot beside the routing log. A session's last
git-bearing call is compared too: the existing SubagentStop registration
(`hooks/scripts/nx_hook_shim.py`, which every user already runs for the T1
nudge) runs the same comparison under `target` before it hands off, and
because snapshots are kept per repository, a session that ends without a
SubagentStop is compared by the next git-bearing call of any session. There
is no PostToolUse registration: a new entry in `conexus/hooks/hooks.json`
would start a process after every Bash call for every plugin user, and
nexus's own `.claude/settings.json` may not register hooks (nexus-3h0u6).
The oracle runs only when the effective mode is `target`. Any project or user
may set `target` (it only tightens), and whoever does accepts its cost; under
the default `seatbelt` and under `strict` it does not run. Its cost under
`target` is five git spawns (`rev-parse HEAD`, `status --porcelain`, `stash
list`, `worktree list`, `for-each-ref`) and two file reads (`.git/index`,
`.git/config`) per git-bearing subagent call. It runs after the verdict and
inside the hook's 5-second bound: the hook keeps one deadline, 4 seconds
after it starts; the rule's spawns end by the 3-second budget (or the
Windows budget), the oracle uses what remains before the deadline, at most 1
second, and when less than 0.2 seconds remain it skips and logs the skip. It
never denies or raises.
A change can come from the main session or a peer between two calls, so each
line is a candidate, classified by hand. The old scan's verdict is logged
beside it, for reference only.

#### Step 3: The hand sample

At the end of the soak: every oracle line, and 50 target denials drawn with a
seed recorded on the bead. Each oracle line is classified in a table on the
bead as one of: "caused by a named accepted gap" (a hidden command, gh or hub,
a flag that writes a file, shared state, or the seatbelt's cwd reading; recorded,
not a blocker), "caused by something row A should have denied" (a blocker),
"the main session or a peer" or "unexplained" (an unexplained line blocks the phase until it is classified). Each sampled denial is classified
"denied correctly" or "false deny". (The earlier "every command the old scan would
have denied and target allowed" sample is dropped: the old scan is not the
reference any more, and under the accepted gaps the answer is known.)

**Done when**, each read from the routing log by a query committed with the
Phase 2 code. Every routing-log line this guard writes carries the effective
mode, and the query counts only lines whose mode is `target`, so a session
still on an older plugin or a strict copy of the file does not pollute the
counts. 14 days on `target`; zero oracle lines classified as caused by
something row A should have denied; nexus guard denials under 10 a day
averaged over the 14 days; and at least 90% of the 50 sampled denials
classified "denied correctly". A false allow of a command row A should have
denied stops the phase: fix, add its case to the table, and restart the 14
days. Oracle lines caused by a named accepted gap do not stop it.

The denial count is of denials whose primary is a real checkout (the nexus
primary or its worktrees). Denials whose primary is an RDR-268 harness
repository, a path under `/private/tmp/rdr268.*` or the same directory as
`/tmp/rdr268.*`, are left out of the 10-a-day bar, the per-day counts and
the 50-denial sample (Sam, 2026-12-16, T2
`nexus/sam-ruling-rdr260-asks-and-stress-cost-2026-12-16`, `rdr260-harness-rows`
option 1). The soak report prints them on their own line, with a count per
path, so the exclusion stays visible. A denial that logs no target, or one
cut to its tail, cannot be placed and counts.

### Phase 3: Delete the proximity scan

#### Step 1: Tests first

Make the Phase 1 table run under `strict` as well as `target`. Before the
deletion its deny cases pass under `strict` (strict runs both rules) and its
allow cases fail there, because the old scan still denies them; that red is
what Step 2 turns green.

#### Step 2: Delete

Delete the proximity scan and the strict-only paths of
`subagent_git_write_requires_orchestrator.py`, `_git_admit.py`, the gh and
hub matchers (`_gh_match`, `_first_hub_command`, their constants), the
remote-host carve-out (`remote_test_hosts` and its file's documentation),
the Phase 2 oracle and its snapshot file, and their tests;
`strict` runs the target rule (Decision 3); update `docs/settings.md`, the
validator text, `forced_strict_clause`, and the audience manifest
(`_git_admit.py`, the oracle predicate and the `remote_test_hosts`
predicate leave it).

#### Step 3: Review and push

Both reviewers and test-validator; `uv run scripts/windows_hand_test.py
--check` and the listed tests on native Windows before the push (rule 14).

**Done when**: every remaining file under `conexus/hooks/scripts/routing/`
is under the 1,500-line source cap and every routing test file under the
1,000-line test cap (`scripts/file_size_ratchet.py`); the `wc -l` totals of
the guard, `_git_target.py`, the seatbelt and their tests are recorded on
the bead beside today's (guard 4,863, `_git_admit.py` 1,281, seatbelt 728,
tests at least 6,280); the Phase 1 table is
green on macOS and native Windows under both values with the non-vacuity test
passing; no file under `conexus/hooks/` names `_gh_match`, `_git_admit` or
`remote_test_hosts` (a grep in the bead's closing evidence); the change ships
in a conexus release (Sam's).

### Rollback

- During Phase 2: set `.nexus/project.json` back to `"strict"`, one commit,
  no release.
- After Phase 3: revert the Phase 3 commit and release; the old scan
  returns inside `strict`.

### Beads to create at accept (Sam's ruling 5)

Do not create these before Sam accepts.

| Bead | Type | Depends on |
| --- | --- | --- |
| RDR-260: subagent git guard by resolved target | epic | none |
| Phase 1: `target` mode (spikes, case table, module, setting, Git row, release) | task, child of the epic | none |
| Phase 2: nexus switches to `target`; 14-day soak with the oracle and hand sample | task, child of the epic | Phase 1 bead, and its release installed |
| Phase 3: delete the proximity scan, `_git_admit.py`, the gh/hub matchers and the remote-host carve-out; `strict` runs the target rule | task, child of the epic | Phase 2 bead |

Each bead's description carries its phase's done-when, word for word.

### Day 2 Operations

| Resource | List | Info | Delete | Verify | Backup |
| --- | --- | --- | --- | --- | --- |
| `subagent_git: "target"` in `.nexus/project.json` | `nx settings show` | `nx settings show` names the effective mode and its source | set another value | the Phase 1 table | git history |
| Oracle lines in the routing log | the routing log | per line: command, cwd, what changed, the old scan's verdict | deleted with the code in Phase 3 | the Phase 2 hand sample | N/A |

### New Dependencies

None. stdlib only.

## Decided at accept

Sam chose to keep all five places where the draft goes beyond the letter of
rulings 2, 3 and 4 (T2 `nexus/sam-ruling-rdr260-for-sam-at-accept-2026-11-29`).
They extend rulings 3 and 4, and refine ruling 2, of T2
`nexus/sam-ruling-process-fixes-2026-11-29`. Accepting the RDR itself is
still Sam's, after the gate.

1. B3 denies removing the agent's own worktree: the caller harvests a
   worktree and removes it.
2. B3 denies `worktree lock` and `unlock`: a lock left by an agent blocks the
   caller's `prune` and `remove`.
3. B1's seatbelt state rows fire in linked worktrees, so `target` stays a
   deny-superset of `seatbelt` and RDR-259's tighten-only order holds.
4. B4 denies force-setting a branch checked out elsewhere (`branch -f`,
   `checkout -B`, `switch -C`, `update-ref`, `worktree add -B`/`-f`, a
   self-refspec push or fetch onto it), not only deleting or moving it.
5. B6 (notes, replace, `update-ref --stdin`, `symbolic-ref` writes), B7
   (submodule and LFS writes), row G (gh and hub verbs not on the read-only
   list, from the primary) and row C's interpreter trigger are part of the
   rule.

Sam then ruled on the three row C triggers the critiques added (T2
`nexus/sam-ruling-rdr260-261-triggers-and-omit-2026-11-29`, items 1 to 3):

6. Unknown wrappers: the positional form only. Row C denies an unknown
   wrapper that would exec git, gh or hub in command position, primary
   target only; `grep git` and `which git` pass.
7. Git's own command-running forms: one home per form. Row C keeps only the
   forms row A cannot see (`rebase --exec`, `bisect run`, `submodule
   foreach` and the like); the `-c` values and flags row A's per-flag
   allowlist denies are row A's when the target is the primary. When the
   target is not the primary, row A cannot see them, so by the same rule
   they are row C's, denied when the value names git, gh or hub and the
   primary's path. That reads the ruling as written and drops no cover.
8. Loopback ssh: denied when the remote text names git, gh or hub and the
   primary's path; ssh-config aliases to this machine stay a named gap.

Sam then ruled on the two items the Phase 1 review left open (T2 `nexus/sam-ruling-rdr260-escape-and-windows-ceiling-2026-11-30`), items 9 and 10:

9. No escape under `target`: a `# routing-allow: <reason>` comment passes no
   command the rule denies, on any row (the T2 title above, ruling 1; "No
   escape under target"). `strict` runs the target rule first, so it takes the
   same ruling.
10. The Windows p95 ceiling stays 1,000 ms; it is re-measured on an idle host
    before the soak (the T2 title above, ruling 2; "Keep 1,000 ms and
    re-measure on an idle host before the soak").

## Test Plan

The Phase 1 case table is the test plan; these scenarios are its spine.

- **Scenario**: a subagent in the primary cwd runs `git checkout -q --detach
  origin/x` — **Verify**: denied, row A, HEAD unchanged.
- **Scenario**: from the primary cwd, `git -c core.fsmonitor='touch x'
  status` — **Verify**: denied, row A; no file `x`.
- **Scenario**: from the primary cwd, `gh pr checkout 5` — **Verify**: denied,
  row G. (not built, amendment 2026-11-30); gh is an accepted gap and the command is allowed.
- **Scenario**: a subagent with cwd in the primary runs `cd <wt> && git add
  f && git commit -m m` — **Verify**: allowed; the commit is on the worktree's
  branch.
- **Scenario**: `cd <wt>; git commit -m m` — **Verify**: denied, row A,
  because the `cd` may fail and leave the primary as the target.
- **Scenario**: `git -C "$(pwd)/../x" commit` from a linked worktree cwd —
  **Verify**: denied, row A: the target is unresolvable, so it counts as the
  primary.
- **Scenario**: `git commit -m 'unclosed` from the primary cwd —
  **Verify**: denied, failure path (the seatbelt alone passes it).
- **Scenario**: from the nested worktree's cwd, `cd ../../.. && git commit
  -m x` followed by a line with an unclosed quote — **Verify**: denied,
  failure path; the cwd being a linked worktree earns no exemption.
- **Scenario**: the resolver hangs — **Verify**: denied inside 5 seconds,
  failure path.
- **Scenario**: from a linked worktree, `GIT_INDEX_FILE=<primary>/.git/index
  git add f` — **Verify**: denied, row A (the variable is read as a target
  in the primary); the primary's index is unchanged. (The environment rule
  itself is not built, amendment 2026-11-30.)
- **Scenario**: from a linked worktree, `git stash pop` — **Verify**:
  denied, B5; the sibling's stash entry is still there. (not built, amendment 2026-11-30); the command is allowed.
- **Scenario**: from a linked worktree, `git branch -D` of the other
  worktree's branch — **Verify**: denied, B4, by the hook and not by git. (not built, amendment 2026-11-30); the seatbelt denies `branch -D` by its text, as it does everywhere.
- **Scenario**: from a linked worktree, `bash -c 'git -C <primary> commit'`
  — **Verify**: denied, row C. (not built, amendment 2026-11-30); the command is allowed.
- **Scenario**: the main session (no `agent_id`) runs `git commit` in the
  primary — **Verify**: allowed.
- **Scenario**: `subagent_git: "bogus"` — **Verify**: strict, and a problem
  reported, unchanged from RDR-259.

## Validation

### Testing Strategy

The Phase 1 case table is the contract, with its non-vacuity test; Phase 3
runs it under both values. The Phase 2 soak is the field measurement, with
an oracle independent of both parsers.

### Performance Expectations

Phase 1's done-when sets the latency ceiling (p95 400 ms macOS, 1,000 ms
Windows) and records the current guard beside it.

## Finalization Gate

### Contradiction Check

Six tensions were checked. Each is resolved in the text; none is open.

1. Ruling 2 says the rule protects the primary and shared state only, yet
   B1's state rows fire in linked worktrees. Resolved by Sam's choice
   (Decided at accept, item 3): it refines ruling 2 so that RDR-259's
   tighten-only order holds.
2. Ruling 4 allows hidden git away from the primary, yet the failure-path
   rule denies any command with a git word that the hook could not read,
   from any cwd. Ruling 4 is about hidden text the hook has read and can
   place; a command it failed to read is not known to be away from the
   primary (the nested-worktree `cd ../../..` case shows why), so the two
   apply to different inputs.
3. RDR-259 says safety keys fail toward the protection, yet after Phase 3 a
   forced strict is weaker than today's. Decision 3 states the loosening;
   the forced value is still the strictest rule that then exists.
4. R3 counts the python-heredoc false denial as a cost, yet row C's
   interpreter trigger brings it back. It comes back in the primary only,
   where a `subprocess.run(["git", ...])` is the cheapest hidden write, and
   Sam kept the trigger (Decided at accept, item 5).
5. Gap 5 says plugin users are unchanged, yet the HEAD-ask trigger fires on
   more commands. What changes is cost, not verdicts: one `git cat-file` per
   git, gh or hub command, and only in a repository whose index names a
   project file (Decision 2). Phase 1 measures it.
6. Round 4 (nexus-3c92m) ruled out structural parsing, and this RDR parses
   structure. Decision Rationale and R4 give the narrower reason: parsing
   here finds only the target, and in the primary the rule allowlists and
   fails closed, so the round 1 to 9 bypasses deny.

### Assumption Verification

A2.2, A2.3 and A2.5 are verified by Phase 1's spikes and replay fixture
before implementation code lands; A2.1 and A2.4 are verified by source.

#### API Verification

| API Call | Library | Verification |
| --- | --- | --- |
| `git rev-parse --path-format=absolute --show-toplevel --git-dir --git-common-dir` | git | Spike (Phase 1 Step 1) |
| `git worktree list --porcelain` | git | Spike (Phase 1) |
| `shlex.shlex(punctuation_chars=True)` | Python stdlib | Source Search (seatbelt) |

### Scope Verification

The Minimum Viable Validation is part of Phase 1 Step 2's table, in scope.

### Cross-Cutting Concerns

- **Versioning**: the third value is new; an old plugin reads it as strict
  (A2.4).
- **Incremental adoption**: nexus only, by its project file; plugin users
  unchanged.
- **Deployment model**: plugin hooks and the wheel's Git row ship in one
  conexus PyPI release (Sam's).
- **Build tool compatibility, Licensing, IDE compatibility,
  Secret/credential lifecycle, Memory management**: N/A.

### Proportionality

The RDR is long for one hook, about 1,430 lines. Most of the length is the
rule itself (the target table, rows A, G, B1 to B7 and C, the failure
paths) and the Phase 1 case table that pins it. That is where the previous
design lost nine review rounds in nexus-3c92m, and both critique rounds here
found their defects in exactly those sections, so they stay. Three sections
could be trimmed before locking without losing intent: R5 (the harness's own
worktree check, which the rule does not use); the Test Plan scenarios, which
repeat cases already in the Phase 1 table and are kept only as a readable
spine; and the Day 2 Operations table, which covers one setting and one
temporary log.

## References

- T2 `nexus/process-effectiveness-audit-2026-11-29` (the audit).
- T2 `nexus/process-fixes-plan-2026-11-29`, fix 1 (the plan and resample).
- T2 `nexus/sam-ruling-process-fixes-2026-11-29`, items 1 to 5.
- T2 `nexus/analysis-subagent-git-guard-denials-2026-11-25`.
- T2 `nexus/3c92m-code-review-round4-2026-08-20`.
- T2 `nexus/critique-8dd289712d-none-2026-11-29-r1` (round-1 critique).
- `conexus/hooks/scripts/routing/subagent_git_write_requires_orchestrator.py`
  (module docstring, `body()`, nexus-0l6zh notes), `_user_git_seatbelt.py`,
  `_git_admit.py`, `conexus/hooks/hooks.json`.
- `conexus/hooks/scripts/_audience.py`, `src/nexus/hooks/_audience.py`,
  `src/nexus/hooks/subagent_start.py`, `tests/plugin-audience.yaml`,
  `docs/settings.md`.
- RDR-184, RDR-259, RDR-258.

## Revision History

- 2026-11-28: Drafted.
- 2026-11-29: Round-1 critique (T2 `nexus/critique-8dd289712d-none-2026-11-29-r1`,
  not justified, 3 critical and 11 significant) answered: gh/hub row G,
  per-flag allowlist and exec-bearing forms, fail-closed failure paths; the
  open questions settled as positions; significant 8 moved to "For Sam at
  accept".
- 2026-11-29: Round-2 critique (T2 `nexus/critique-19cafe3ae2-none-2026-11-29-r2`,
  not justified, 1 critical and 7 significant) answered: failure paths deny
  on any git word with no cwd exemption, lazy import; a closed benign set for
  `GIT_*`/`GH_*` variables on every target; either a git dir or a work tree
  classifying as the primary makes the target the primary; row C's git-word
  qualifier and the unrecognised-wrapper trigger; B4 gains `worktree add
  -B/-f` and self-refspecs; the cd grammar, nonexistent targets, functions
  and loops, and the payload-cwd spike; the named row C gaps; "For Sam at
  accept" grows to five items; the 600-line bound is dropped for the
  per-file caps. No round 3 is planned; both critique records go to Sam.
- 2026-11-29: Sam kept all five extensions (T2
  `nexus/sam-ruling-rdr260-for-sam-at-accept-2026-11-29`); "For Sam at
  accept" became "Decided at accept". (Row C then said three triggers were
  undecided; Sam ruled on them the same day, items 6 to 8, and the text now
  cites those.)
- 2026-11-29: Gate Layer 1 stop answered: Contradiction Check and
  Proportionality written; research records `260-research-1` to `-5`
  added; Phase 1 steps renumbered from 1 and Phase 3 given steps, to the
  template's heading grammar.
- 2026-11-29: Gate round 1 — PASSED (0 Critical, 8 Significant, 0 ship-blocker(s)); blob ade5a8f0ba40; critique nexus_rdr/260-gate-critique-2026-11-29-r1.
- 2026-11-29: Sam's rulings on the three critique-added row C triggers
  (T2 `nexus/sam-ruling-rdr260-261-triggers-and-omit-2026-11-29`, items 1 to
  3) applied and recorded as Decided at accept items 6 to 8; the gate's
  Significant 7 answered: the soak oracle runs inside the existing PreToolUse
  guard under `target` only, with no PostToolUse registration.
- 2026-11-29: Row C takes the command-running `-c` values and
  `--upload-pack`/`--receive-pack` when the target is not the primary (row A
  cannot see them there), under the git-word-plus-primary-path condition;
  the gap line is removed, with a deny case for a worktree alias naming the
  primary and an allow case for a worktree-local alias.
- 2026-11-29: Write-bearing flags (`--output`, `format-patch -o` /
  `--output-directory`, and any flag the allowlist marks write-bearing) deny
  from any cwd when their path resolves inside the primary's tree,
  unresolvable counting as the primary; deny and allow cases added.
- 2026-11-29: Fix check `nexus_rdr/260-fix-check-9463bc33ac80` (FAIL, 1
  counted BLOCKS-PLANNING) answered: the wrapper trigger needs a git word
  followed by a git verb, gh/hub subcommand or git global option, with a
  closed reader list and `ack git commit` named as a known false deny; and
  every counted DISCOVER item: row W with an explicit flag list, its
  abbreviations, deny message and non-vacuity row, agreeing with Allowed;
  one home for `grep -O`; row order stated (A before C for `rebase --exec`
  and kin from the primary); one reading of the non-primary `-c` rule; the
  oracle inside the 5-second bound and compared at SubagentStop. Also: `.git`
  interior paths count as the primary, the oracle's cost is not "nexus
  only", the spawn and line counts, and a stale history line.
- 2026-11-30: Sam's rulings on the Phase 1 review's two open items (T2 `nexus/sam-ruling-rdr260-escape-and-windows-ceiling-2026-11-30`) applied: no escape under `target` (Decided at accept, item 9, and the guard's escape branch is removed), and the Windows ceiling stays 1,000 ms with an idle-host re-measure before the soak (item 10, Phase 2 Step 1).
- 2026-11-30: Scope shrinks to row A (T2 `nexus/sam-ruling-rdr260-row-a-only-2026-11-30`; basis T2 `nexus/analysis-subagent-git-guard-necessity-2026-11-30`, T2 `nexus/test-native-isolation-subagent-propagation-2026-11-30`, T2 `nexus/sam-ruling-retire-strict-guard-2026-11-30`): `target` = the seatbelt plus row A, rows G, W, E, B2 to B7 and C are not built and their code and cases are removed, and the escape and Windows-ceiling rulings (items 9 and 10) apply to row A. See "Amendment 2026-11-30: row A only".
- 2026-11-30: Review round on the row-A build (T2 `nexus/review-c7b2a68421-nexus-h0krx.1-2026-11-30`, `nexus/critique-c7b2a68421-nexus-h0krx.1-2026-11-30`) applied: precedence sentence, accepted gaps and Phase 1 preconditions in the amendment, Gaps 3 and 4 marked accepted, Minimum Viable Validation, the Phase 1 non-vacuity list, the Phase 2 oracle trigger and done-when, and the Git row (Decision 4) match the built rule.
- 2026-12-13: Row A judges `clone` and `init` by the path they write
  (nexus-h0krx.1): a third conditioned write from the primary, and a deny
  from elsewhere when the path is the primary. Wording added to match the
  reviewed code.
- 2026-12-14: Fix round on the clone and init rule (nexus-h0krx.1): an alias
  is followed through other aliases and quotes; boolean clone flags no
  longer turn a clone's source into a written path; `--template` is judged
  by its value in every spelling. Gap text corrected: a literal alias body
  is not shell-filled, the guard does not read paths inside it, and a
  hidden verb denies only when aimed at the primary.
- 2026-12-15: Soak fixes (nexus-h0krx.4 to .7, Sam's ruling of the same day):
  a later pipeline stage no longer replaces the chain's fallback; inert
  verbs by what they write; loop and function bodies, `$PWD`, `mktemp -d`,
  `$$`, substitution bodies and identity variables resolved, each with a
  failed-`cd` twin that denies; a name set after `&&` is its value or
  nothing once the chain ends; row A's deny text names the fix (chain with
  `&&` or use `git -C`). Wording added to match the reviewed code.
- 2026-12-16: Fix round 2 (nexus-h0krx.7, two reviews of c77f83a8ad): the `mktemp -d`
  placement is withdrawn; a name set where it may not run is unknown (compound
  bodies, `||`, pipeline stages, background lists, subshells, `read` and the other
  rewrites); a negated `cd`, a backgrounded list and the last pipeline stage are
  read; a loop or function body that can change directory unseen is unplaced; a
  function is placed in every directory the whole text reaches. The Git row and
  the deny text name the habit as an instruction to the agent's own commands.
- 2026-12-16: Fix round 3 (nexus-h0krx.4, .9 to .13, the confirmation review of 32c0ed1438):
  `printf -vW` and the other joined `-v` forms, `((...))` (it runs in the current
  shell), `$((...))`, array elements, `exec {W}>`, `coproc NAME` and prefix
  assignments on other commands make a name unknown; `merge-file`, `apply`,
  `config`, `branch`, `tag` and `stash` read their flags from the parsed walk, not
  from raw words; a called function that changes directory, and a function or alias
  that stands in for `cd`, leave the directory unresolved, and an alias runs as the
  text it holds; `coproc`, `exec -a` and `time -p` run the command they hold; an
  output path is judged where it resolves, from a worktree too; a `trap` body is a
  command that may run anywhere (the accepted gap is withdrawn); a `$( )` inside a
  function body runs where the function is called.
- 2026-12-16: Fix round 4 (nexus-h0krx.4, .9 to .13, the final review of e10b267444; Sam chose to fail closed): an alias
  value with shell syntax, a trap body with a quote, an escape or an expansion, a command word the text does not fix, and an
  unquoted expansion used as a git argument with an unknown or splitting value are unresolved text, denied when the text
  holds a git word; `-o` is read inside `archive` and `format-patch` short clusters; a wrapper's option cluster is read
  letter by letter; a name holding `--output=<path>` is read as that flag. Case-table rows corrected: the alias row
  (an alias runs as words only when it holds only words), the trap row (the declined gap is withdrawn), the
  output-prefix row (three characters after the dashes, and the short clusters) and the coproc row (`NAME` belongs to the
  `{` and `(` forms).
- 2026-12-16: Fix round 5 (nexus-h0krx.4, the review of 3a721acd58; Sam: fix three, narrow check): the git-word test of the
  unresolved-text deny removes quotes and backslashes first (`alias h='gi""t'`, `trap 'c""d x' DEBUG; g\it add f`), alias
  values and trap bodies included; `[[` opens a test only as the first word of its command, so `echo [[; $X x; git add f`
  no longer hides a command word; the guard's text trigger is the parser's own test, so the two cannot disagree on
  `/usr/bin/gi? add f`, `$'\x67it' add f` or `gi""t add f`; unresolved text with a git command the reader assembled from
  names (`G=gi; H=t; $G$H add f`) is denied too. Left open there, and closed by the 2026-12-18 entry below: `"$@"` as one
  word (nexus-h0krx.14), `$(...)` as a whole flag (.15), top-level `eval`, `source` and `chdir` (.16), `sudo -D` (.17), a
  glob command word before an option (.18).
- 2026-12-18: Fix rounds 6 and 7 (nexus-h0krx.14 to .18; two reviews of the first fix, then two confirmation reviews of the second, and
  the replay of 262,469 real subagent commands). The first fix read a word by where a `$(...)` sat; it is now read by what it can
  print: unquoted it word-splits (`HEAD$(echo ' --output=x')`), quoted it can still start a word or name a flag
  (`--out$(echo put)=x`), and only a body that prints a hash, a ref or a path is data (the data list in the table above; a blank
  in an operand, a `--output` flag or a longer format in the body fails it, and a function named `git` disables it). A `<(...)`
  is a path. A quoted word with no known value (`"$X"`, `"$1"`) on a verb that takes `--output` may be a flag (Sam's 2026-12-16
  ruling: fail closed); so are brace expansions outside quotes, `$'output'` and `"$*"`. The verbs with no output flag
  (`status`, `ls-files`, `cat-file`, `show-ref`, `for-each-ref`, `ls-remote`, `grep`, `describe`, `merge-base`, `rev-parse`,
  `name-rev`, and the ones listed before) take no flag check on a substitution. `sudo` and GNU `env` take a unique prefix of a
  long option, and `env -S` holding a `-C` leaves the command unplaced. An expansion or glob in command position followed by
  a git verb word anywhere in the same simple command is git text, found in one pass over the words, not by a pattern that can
  run long; heredoc bodies are data for that test, and an opener counts only outside quotes, comments and arithmetic. A
  command that holds the byte the reader uses to mark a process substitution is unresolved text. The deny text for a flag a
  word may supply names its two fixes (write the flag out, put `--` before the word) and no longer says to use `git -C`.
  What the reader still models, and no more: a quoted word that starts with text written out (`"HEAD:$f"`), `-S`, `-G`, `-L`
  and `-U` with an attached value, `-n` as a count on a log-like walk, and a name assigned once in straight line and never
  changed where the reader looks (`R=origin/x; git show "${R}:f"`), with the data list. A loop variable and a name assigned
  a plain word every time were read by their text in an earlier draft of this round and are not: two confirmation reviews
  found `for x in output=P; do git diff "--$x"; done`, a name changed by an array, `eval`, `declare "$n=..."` or `local -n`,
  and `f() { X=foo; }; f; for X in --output=P; do git diff "$X"; done`. Accepted false denies: a `$(...)` whose body is
  not on the data list, as an argument of a verb that takes `--output` (a pipeline such as `$(git log --format=%h -S x | tail -1)`,
  `git diff $(git ls-files -m)`, a `merge-base ... || echo` fallback); a quoted word with no known value (`git log "$REV"`,
  `git show "$t:f"` over a loop variable, a name read by `read`, a function's `$1`, a name assigned in the text outside a
  `$( )` body that reads it); `git log -S"$(cat q)"` (a substitution, which can print a blank); a brace word in a text that
  also expands braces elsewhere; `$MAKE -C dir clean` and any other command whose first word is an expansion with a git verb
  word after it; a write after `source`, `eval` or `.` in the same call. Residual gaps, none closed by these rounds:
  `checkout-index --prefix=<main checkout>/`, `pack-objects <path>`, `fast-export --export-marks=<path>`, `config --file
  <main checkout>/.git/config`, `worktree add <main checkout path>`, `rebase -x '<command>'`, `git grep -O<command>` and
  `--open-files-in-pager` supplied by a substitution, `bash -c`, `eval '<string>'`, `bash <<EOF`, `sh -s` and a script fed on
  standard input that hide git, `env -S '<string with git in it>'`, `$G "$@"` with no git verb written, `doas -D`, `chroot`
  and `nsenter`, a flag of row S (`--force`, `-D`, `--global`) supplied by a substitution on a verb with no output flag,
  an alias named `git` reached as `command git`, `\git` or `env git` (the parser reads the alias there, so the outer `git`
  runs it; the same at the base), the hidden-environment skip of `text_dir`, `PATH=.:$PATH` with a `git` written to the
  directory, a name assigned only in a branch that never runs or after the command that reads it (the reader takes the
  assignment as made), and a heredoc opener inside `$[ ]` or `(( ))`, which the shared parser reads as a heredoc (the same
  at the base).
- 2026-12-14: Confirmation round (nexus-h0krx.1): more boolean and valued
  clone flags (`--ipv4`, `--ipv6`, `--object-format`, `--no-<valued flag>`)
  known outside the primary; the alias depth is 8 in the code and here
  (a chain of 8 is read to its end, a 9th alias denies); the case folds of
  an alias key, name and chain pinned; gap 2 also names config-file and
  `GIT_CONFIG_COUNT` aliases; the reason `--template` denies is stated.
- 2026-12-16: The soak bar counts only denials whose primary is a real checkout
  (nexus-h0krx.20, Sam's ruling of the same day): RDR-268 harness repos under
  `/private/tmp/rdr268.*` (and `/tmp/rdr268.*`) are left out of the 10-a-day
  bar and the sample, and the soak report lists them on their own line.
- 2026-12-16: Sam ruled on ask `rdr260-object-writers` (T2
  `nexus/sam-ruling-rdr260-asks-and-stress-cost-2026-12-16`, option 1) that
  object-only writers pass from the primary; his review ruling the same day
  (T2 `nexus/sam-ruling-rdr260-object-writers-review-2026-12-16`) narrowed it
  to `hash-object -w` and `stash create`. `merge-tree --write-tree` and the
  two-operand form stay denied because they can run a merge driver; `stash
  create` may refresh the index file's stat data under `index.lock`.
  `write-tree` and every other writing form stay denied, each with a deny twin
  in the case table (nexus-h0krx.19).
- 2026-12-16: Row A's variable check, which read only `PAGER` and `EDITOR`, now reads
  the names git documents as running a program or reading a config file the agent wrote
  (`GIT_CONFIG_COUNT`, `GIT_CONFIG_KEY_<n>`, `GIT_CONFIG_VALUE_<n>`, `GIT_CONFIG_PARAMETERS`,
  `GIT_CONFIG_GLOBAL`, `GIT_CONFIG_SYSTEM`, `GIT_CONFIG`, `GIT_EXTERNAL_DIFF`, `GIT_EXEC_PATH`,
  `GIT_SSH`, `GIT_SSH_COMMAND`, `GIT_ASKPASS`, `GIT_PROXY_COMMAND`, `GIT_PAGER`, `GIT_EDITOR`,
  `GIT_SEQUENCE_EDITOR`), a review of nexus-h0krx.19 having shown `GIT_CONFIG_COUNT=1
  GIT_CONFIG_KEY_0=core.fsmonitor GIT_CONFIG_VALUE_0=touch git status` pass from the primary
  (nexus-h0krx.21).
- 2026-12-16: Two reviews of that change (T2 `ah/review-8161feb838-nexus-h0krx.21-2026-12-16-code-review-expert`,
  `ah/critique-8161feb838-nexus-h0krx.21-2026-12-16-r1-substantive-critic`) added: `VISUAL`, `SSH_ASKPASS`,
  `HOME`, `XDG_CONFIG_HOME` and `GIT_ALLOW_PROTOCOL` to the list, and an `ext::` word to the denials; round 4's
  rule for text that sets a name where no `NAME=value` word shows (a distinctive `GIT_*` or `SSH_ASKPASS` name anywhere
  in the text, the common names `PAGER`, `EDITOR`, `VISUAL`, `HOME`, `XDG_CONFIG_HOME` only where set, `.`, `source`,
  `eval`, a name the shell fills in, `env -S`, `set -k`/`set -a`, `$'..'` escapes); `GIT_TRACE*` and
  `GIT_REDIRECT_*` placed like `--output`; and a fix to the reader, which did not read the prefix assignments
  of `n=X; env $n=1 git commit` once a name had filled the command word in. Every name but `GIT_CONFIG` has a
  real-git run with a control; `GIT_CONFIG` runs no program (`git config` reads the agent file) and has its own
  run; `GIT_REDIRECT_*` take effect on Windows only and have none. `PATH`, `LD_PRELOAD`, `LD_LIBRARY_PATH` and
  `DYLD_*` stay off the list, by Sam's ruling (T2 `nexus/sam-ruling-rdr260-path-ld-gap-2026-12-16`): a known gap
  of the same class as hidden commands (nexus-h0krx.21).
- 2026-12-16: Row A's deny text for a command the payload cwd alone sent to the main checkout says a `cd` from an
  earlier Bash call does not carry over in a subagent, and to use `git -C <worktree>` or `cd <worktree> && git` in one
  call; a command with its own `cd` or `-C` keeps the older text (nexus-h0krx.22). The text is hedged ("If you
  cd'd in an earlier call, it does not carry over"), since the reason may be a flag, and `sudo -D`, `--chdir`,
  `-c core.worktree=`, `GIT_COMMON_DIR=`, `GIT_OBJECT_DIRECTORY=` and `eval`/`source` keep the older text too.
- 2026-12-16: The confirmation of that change (T2 `ah/confirm-1fe0e4849c-nexus-h0krx.21-2026-12-16-r2-code-review-expert`)
  found an `env -S` operand attached to the flag (`env -S"HOME=<dir>" git status`) and a name reference (`declare -n r=HOME;
  r=<dir>`) still passing; both now deny, with a real-git run each, and an `env -S` naming a git dir is unresolved for every
  target (nexus-h0krx.21).
- 2026-12-20: Amendment: the `target` and `strict` modes are deleted and the seatbelt is the guard's only mode
  (nexus-h0krx.3; T2 `nexus/sam-ruling-delete-target-strict-guard-2026-12-20`).
