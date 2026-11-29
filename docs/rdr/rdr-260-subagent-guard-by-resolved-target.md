---
title: "The subagent git guard decides by resolved target: protect the primary checkout and shared state, allow the rest"
id: RDR-260
type: Architecture
status: draft
priority: high
author: Hal Hildebrand
reviewed-by: self
created: 2026-11-28
accepted_date:
related_issues: [nexus-3c92m, nexus-5y47c, nexus-s88vq, nexus-sby49]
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
list, and the object store's reachability. The guard's three modes come from
the `subagent_git` setting (RDR-259): **seatbelt**, the default, denies a short
list of unrecoverable forms; **strict** runs the full rule; this RDR adds
**target**.

## Problem Statement

The strict guard denies about 170 subagent git commands a day in nexus, and
almost none of them were aimed at the primary checkout or at shared state.
It costs more than it catches (Research 1, Research 2). The cause is its
design: since nexus-3c92m round 4 (2026-08-20) it does not read command
structure at all. It denies whenever the text `git` appears and a write-verb
word appears anywhere after it, and then admits a fixed set of shapes. The
question it answers is "does this text look like a git write", when the
question that matters is "will this command change the primary's tree,
index or HEAD, or state every checkout shares".

### Enumerated gaps to close

#### Gap 1: The guard denies by text, not by what the command touches

A commit in a linked worktree, `git log -- scripts/git-push-develop.sh`, a
python heredoc whose regex mentions `git`, and `git -C "$W" add f` after
`W=<worktree>` are all denied. In the 9.85 days after v8.5.0, 96% of strict
denials were not aimed at the primary (Research 1). Each denial is one wasted
round trip plus about 2.7 KB of deny text, and agents loop: 115 agents hit the
guard 4 or more times in the 11-04 to 11-25 window, and at least 20 final
reports stopped uncommitted or blocked (Research 2).

#### Gap 2: The strict rule's growth is unbounded

The guard is 4,863 lines plus `_git_admit.py` at 1,281, with at least 6,280
lines of tests, 47 commits to `routing/` since 11-09 and its own Windows CI
job (Research 1). Each false-denial fix adds an admitted shape to
`_git_admit.py`; each admitted shape is a new place a bypass can hide, which
is what drove nine review rounds in nexus-3c92m (Research 3). Neither
direction converges.

#### Gap 3: Shared-state writes are protected only by accident

The proximity scan denies `stash pop` and `worktree remove` because their
words are on its verb list, not because it knows they reach other
checkouts. It admits a literal `git -C <linked worktree> ...` without asking
whether the command deletes a branch another worktree has checked out, or
writes the common config. A rule keyed on the target has to name the
shared-state writes explicitly, or a worktree becomes a way around it.

#### Gap 4: Hidden git cannot be read and must still not reach the primary

`bash -c '...'`, `eval`, a pipe into `sh`, `xargs git` and a variable as the
command word carry git text the hook cannot resolve. The strict scan denies
these by accident of text; a target rule must deny them deliberately when
they could reach the primary, and say how to spell the command so it can be
read.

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
| RDR-184 (closed 2026-07-22) | Origin | Gap 4 there: "the git index is a shared mutable singleton"; one agent's staged files were swept into the orchestrator's whole-index commit. Its Decision 4 says agents in a shared tree never `git add`/`git commit` and hand back diffs. That rationale still holds for the primary, which every session shares. It does not hold for a linked worktree, which has its own index. This RDR keeps the rule mechanical in the primary and leaves it to guidance in a session's own worktree (Sam's ruling 2). |
| nexus-3c92m round 4 (2026-08-20, Hal/coordinator ruling recorded in the guard docstring) | Reversed | Ruling: "three rounds of add-a-case is the signal to change the design"; the guard stopped parsing structure and scans raw text, accepting false positives as cheap. This RDR reverses it, with evidence and a narrower reason below (Decision Rationale). |
| RDR-259 (closed 2026-11-27) | Precedent, amended | Created the `subagent_git` key with `seatbelt` < `strict`, strictest wins, and the failure table (Decision 4) that reads any unknown value as strict. This RDR adds `target` between them and, after the soak, changes what `strict` means. RDR-259 Decision 2's `remote-test-hosts` file retires. |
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
(nexus-yc7fs), and 8.5.9's removal of the "linked worktree from the primary
cwd" message (nexus-5y47c).

RDR-259 made the full rule opt-in: only `.nexus/project.json`'s
`subagent_git: "strict"` turns it on, so the cost now falls on nexus alone.
On 2026-11-29 an audit (Research 1) measured that cost, a planner sampled it
again (Research 1), and Sam ruled on five questions (T2
`nexus/sam-ruling-process-fixes-2026-11-29`, items 1 to 5).

### Technical Environment

- Command hooks are stdlib-only Python 3.12 scripts run by `uv run`; they
  must work without nx installed (RDR-259 Terms).
- `_user_git_seatbelt.py` (728 lines) already has a command-position
  tokenizer: `shlex` in `punctuation_chars` mode, unquoted newlines read as
  `;`, heredoc bodies and comments dropped, `$(...)` and backticks read
  recursively, wrappers (`env`, `command`, `exec`, `nohup`, `sudo`, `nice`,
  `timeout`) and `VAR=x` prefixes skipped, git global options skipped, and
  `-C` read as the target.
- `_audience.py` exists twice, `conexus/hooks/scripts/_audience.py` (the
  plugin's hooks) and `src/nexus/hooks/_audience.py` (the wheel's), each with
  the `SETTINGS` table and `guard_mode`, which answers strict on any error.
- The SubagentStart Git row (`_ORCH_GIT` in `src/nexus/hooks/subagent_start.py`)
  is shown only under strict and is declared `SETTING:subagent_git` in
  `tests/plugin-audience.yaml`, the audience manifest whose lint fails on an
  undeclared registration or text constant.
- Plugin hooks reach a session only through a plugin release; sessions load
  `~/.claude/plugins/cache/.../conexus/<version>`.
- `conexus/hooks/**` is in the native Windows set (AGENTS.md rule 14).

## Research Findings

### Investigation

1. **Process audit, 2026-11-29** (T2 `nexus/process-effectiveness-audit-2026-11-29`).
   Every transcript under the nexus project directories with mtime after
   2026-11-09 (2,557 files, no sampling), bucketed by record timestamp. Window
   "after" is v8.5.0 (2026-11-19T10:29Z) to 2026-11-29T07:00Z, 9.85 days;
   "before" is the same length ending at v8.5.0.
2. **Planner resample, 2026-11-29** (T2 `nexus/process-fixes-plan-2026-11-29`,
   seed 20261129): 100 of the 1,683 after-window guard denials, the cwd
   recovered from the transcript, `W=...; git -C $W` hand-resolved.
3. **Denial analysis, 2026-11-25** (T2 `nexus/analysis-subagent-git-guard-denials-2026-11-25`,
   nexus-5y47c): 2,199 denials from 2026-11-04 to 11-25, classified by hand.
4. **nexus-3c92m review history**: the guard docstring (lines 52-330) and T2
   `nexus/3c92m-code-review-round4-2026-08-20`.
5. **Source reading**: `subagent_git_write_requires_orchestrator.py` `body()`
   (mode dispatch at about line 4700), `_user_git_seatbelt.py` module
   docstring, `_audience.py` `guard_mode` and `forced_strict_clause`,
   `tests/plugin-audience.yaml`, `docs/settings.md`, `.nexus/project.json`.

#### Dependency Source Verification

| Dependency | Source Searched? | Key Findings |
| --- | --- | --- |
| Claude Code hook payload | Docs and existing source | `agent_id` present only for subagent calls; the guard already relies on it (`body()`, about line 4689). |
| `git rev-parse --git-common-dir` | Docs | Prints the common `.git` directory; for a non-bare repository the primary is its parent. `--path-format=absolute` (git 2.31+) avoids relative output. Bare repositories have no primary; a submodule's `.git` is a file. Phase 1 pins both cases with tests. |
| Python `shlex` (POSIX mode) | Source (seatbelt's own tests) | Removes quotes and backslash escapes the way bash does outside double quotes, so `git com"mit"` and `git che\ckout` tokenize to `commit` and `checkout`. In double quotes it escapes only `"` and `\`, a smaller set than bash; the Windows path cases are tested, not assumed. |

### Key Discoveries

**R1. Almost no strict denial is aimed at the primary.** (Verified, audit and
resample.) The audit counted 1,699 subagent denials in the after window
against 473 before. Of the 1,439 on releases before 8.5.9: git writes in a
linked worktree 566, read-only git in a linked worktree 562, read-only git
elsewhere 208, tmp or scratch repositories 26, no git at all 11, and git
writes aimed at the primary or at an unknown target 61 (4%). On 8.5.9 (260
denials in 1.8 days, about 147 a day against about 178 before it): linked
worktree writes 134, linked worktree reads 99, primary-or-unknown writes 4
(2%). The resample of 100 found linked worktree writes 39, read-only git 56
(39 in worktrees, 15 in the primary, 2 in tmp), other repositories or remote
hosts 2, a scratch-repository init 1, and primary writes 2: one real
(`git checkout -q --detach` from the primary cwd) and one
`git -C <primary> worktree add`. The audit's 4% is an upper bound, since it
counted "unknown" with the primary; the resample puts it at 1 to 2%.

**R2. The real catches are a small, nameable class.** (Verified, 11-25
analysis.) Of 2,199 denials, 56 (2.5%) were agent-chosen writes in the
primary: mostly reviewers running `git checkout -q --detach origin/feature/...`
in the primary cwd, `git add` in the primary, and unrequested `git push`.
None was shown to have destroyed work. 53% were over-matches on read-only git
or non-git text; 28.5% were agents in a caller-assigned worktree denied
because of cwd or exact shape.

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
behind, is correct for that form. It does not apply to an allowlist: a rule
that denies everything in the primary except commands it can read and prove
read-only fails closed on every construct it does not understand. Structure
is then parsed only to find where the command runs, and a target it cannot
resolve is treated as the primary.

**R5. The harness has its own worktree check.** (Verified this session, source
not located in this repository or the plugin cache.) For an agent dispatched
with `isolation: "worktree"`, Claude Code refused `git switch -c
feature/git-guard-...` and `git -C <path containing /git/nexus/> ...` with
"names git more than once in a single command". It counts the word, so a
branch name or path containing `git` trips it. This RDR does not rely on that
check: dispatches without isolation do not get it, and its behaviour is not
ours to pin.

### Critical Assumptions

- [ ] A2.1 The payload's `agent_id` is present exactly for subagent calls.
  — **Status**: Verified — **Method**: Source Search (current guard relies on it)
- [ ] A2.2 The parent of `git rev-parse --path-format=absolute --git-common-dir`
  is the primary's top level for every non-bare repository, including when
  run from a linked worktree. — **Status**: Unverified — **Method**: Spike
  (Phase 1 tests run it against a real primary, two linked worktrees, a bare
  repository and a submodule)
- [ ] A2.3 The seatbelt tokenizer resolves the verb and the `-C`, `cd`,
  `VAR=`, `--git-dir`/`--work-tree` and `GIT_DIR`/`GIT_WORK_TREE` targets of
  every plain command in the resample's replay set. — **Status**: Unverified
  — **Method**: Spike (the replay fixture in Phase 1)
- [ ] A2.4 A plugin older than Phase 1 reads `subagent_git: "target"` as
  strict and reports a problem, so a project file that names `target` is
  safe under an old plugin. — **Status**: Verified — **Method**: Source
  Search (RDR-259 Decision 4: "`subagent_git` present with any other value or
  type: strict")

## Proposed Solution

### Approach

Add a third `subagent_git` value, `target`, ordered `seatbelt` < `target` <
`strict`. Under `target` the guard resolves where each git command will run
and what it writes, and denies only what reaches the primary or shared
state. nexus switches it on in `.nexus/project.json`; plugin users keep the
seatbelt. After a two-week soak in nexus the proximity scan and
`_git_admit.py` are deleted and `strict` comes to mean the target rule.

### Technical Design

#### Decision 1: The rule

The guard reads only subagent calls; the main session is never denied (no
`agent_id`). For each git command in command position, it computes the
**target set**: every directory the command could run git in. Sources, in
order: the payload cwd; a `cd X` or `pushd X` before it joined by `&&` (the
target is X); a `cd X` joined by `;`, `||` or a newline (both X and the
previous directory, since the `cd` may fail); `-C <path>` (relative to the
directory before it); `--git-dir`, `--work-tree`; `GIT_DIR=` and
`GIT_WORK_TREE=` prefixes or `export`s earlier in the same command; and a
literal `VAR=/abs/path` assignment earlier in the same command when the path
is written as `$VAR` or `"$VAR"`. A path the hook cannot resolve to a literal
(a substitution, `~user`, a variable set in an earlier tool call) is treated
as the primary. The **session repository** is the repository of the payload
cwd; its primary is the parent of its common directory (A2.2).

A command is denied when any of these holds, and allowed otherwise.

**(A) Primary, not read-only.** A target is the session repository's primary
and the git verb is not on the closed read-only allowlist. The allowlist
names verbs and, where a verb has write forms, the read forms only: `status`,
`diff`, `log`, `show`, `blame`, `grep`, `rev-parse`, `rev-list`, `ls-files`,
`ls-tree`, `cat-file`, `merge-base`, `describe`, `shortlog`, `name-rev`,
`for-each-ref`, `show-ref`, `check-ignore`, `branch` with no argument or only
list flags (`--list`, `-a`, `-r`, `-v`, `-vv`, `--contains`, `--merged`,
`--no-merged`, `--show-current`), `tag` with `-l`/`--list` or no argument,
`stash list` and `stash show`, `worktree list`, `remote` with no argument,
`-v`, `show` or `get-url`, and `config` with `--get`, `--get-all`,
`--get-regexp`, `--list`/`-l` or `--show-origin`. The table lives in one
module constant and is pinned by a test that lists it. A verb token that
holds an expansion, a quote the tokenizer could not close, or anything not
on the table is not read-only.

**(B) Shared-state writes, from any checkout of the session repository.**

- B1. The seatbelt's rows, text and state, unchanged: force and destructive
  pushes, `branch -D`/`-M`, reflog expire and delete, `gc --prune`,
  `git prune`, `update-ref -d`, `filter-branch`/`filter-repo`, `stash
  drop`/`clear`, `worktree remove --force`, config writes of
  `core.hooksPath`, `core.fsmonitor`, `core.sshCommand`, `include.*`,
  `includeIf.*` and any `--global`/`--system` write; and, when the target has
  something to lose, `checkout` with a pathspec or `-f`, `switch -f`,
  `restore` of the working tree, `reset --hard`/`--merge`/`--keep`, `rm -f`,
  `stash` push, and `clean` whose dry run lists anything. Keeping every
  seatbelt row makes `target` a superset of `seatbelt`, so a project's
  `target` cannot loosen a user's seatbelt (Gap 5).
- B2. Other writes to shared config: any `git config` write that lands in
  the common `.git/config` (every write without `--worktree`, and a
  `--worktree` write when `extensions.worktreeConfig` is off, since git then
  writes the common file); `remote add`, `set-url`, `remove`, `rename`; and
  setting the upstream of a branch that is not the target worktree's own
  (`branch -u`/`--set-upstream-to` naming another branch). Config reads are
  allowed.
- B3. `worktree remove`, `move`, `lock`, `unlock` and `prune`, whichever
  worktree they name, the caller's own included: the caller harvests a
  worktree and removes it.
- B4. Deleting, moving or force-setting a branch that is checked out in
  another worktree: `branch -d/-D/-m/-M/-f`, `checkout -B`, `switch -C`,
  `update-ref` naming it. The hook reads `git worktree list --porcelain` to
  know which branches are checked out where. Tags are not checked out, so
  `tag -d` is not a B4 case. Git refuses some of these forms itself; the
  tests assert the hook denies first.
- B5. `stash pop`, `stash drop`, `stash clear` (`refs/stash` is one stack for
  every worktree, so popping "my" entry can pop a sibling's), and `gc`,
  `prune`, `repack -d`, `reflog expire`, `maintenance run`/`start`/`register`.
  `stash push` and `stash apply <sha>` stay allowed outside the seatbelt's
  state row.

**(C) Hidden git aimed at the primary.** The command holds git text the
tokenizer cannot resolve to a plain command: `bash -c`, `sh -c`, `zsh -c`,
`eval`, a pipe or heredoc into a shell, `xargs git`, `find -exec`/`-execdir
git`, `env -S`, or a variable as the command word (`$G status`,
`"${GIT}" commit`). It is denied when the payload cwd or any resolved target
is the primary, with this message: "spell the git command plainly, as its own
command, with its target written as a literal path, so the guard can read
it". Elsewhere it is allowed. Scripts on disk remain a gap (Sam's ruling 4),
and so do B rows hidden this way in a linked worktree.

**Allowed, by construction**: commit, add, reset, checkout, restore, rebase,
merge, cherry-pick, a non-force push of the worktree's own branch, fetch, and
`worktree add`, in a linked worktree, unless a B row fires; any git in a
repository that is not the session repository, beyond the seatbelt rows;
git over `ssh` to another host. The `remote-test-hosts` file and its
carve-out retire; `_git_admit.py`'s shapes are not needed.

**Hand-back (Sam's ruling 2).** RDR-184's rule that a subagent hands back
diffs instead of committing holds in the primary mechanically, through (A).
In the session's own linked worktree, where a main session and its
subagents share one index, it holds by guidance only: the SubagentStart Git
row and the orchestration skill.

**Deny text.** One short message per class, each naming the target it
resolved and the working shape: for (A), "run it in a linked worktree, or
hand back the diff"; for (B), which row and why the state is shared; for (C),
the spell-it-plainly sentence. No message is longer than 400 bytes.

#### Decision 2: The setting

- `SETTINGS["subagent_git"]` accepts `"seatbelt"`, `"target"`, `"strict"` in
  both `_audience.py` copies; order `seatbelt` < `target` < `strict`, strictest
  wins, as RDR-259 Decision 3. `guard_mode` returns one of the three and still
  answers strict on any error. The failure table (RDR-259 Decision 4) is
  unchanged during the soak: an unreadable file forces strict.
- `docs/settings.md` gains the value and its row; the key table test keeps
  the doc and `SETTINGS` in step.
- The SubagentStart Git row is shown for `target` as well as `strict`. Its
  text is unchanged; it already describes the target rule ("linked worktrees
  exempt"). The predicate change is in `src/nexus/hooks/subagent_start.py`,
  the wheel, so Phase 1 ships in a full conexus release, not the plugin-only
  fast lane.
- `tests/plugin-audience.yaml`: a new module `hooks/scripts/routing/_git_target.py`
  entry (wrapper and predicates, `not_injected` for its constants of 40
  characters or more, each deny message declared `injected`), and the
  `_ORCH_GIT` row's evidence line updated to "strict or target". No new hook
  registration: the existing PreToolUse Bash registration dispatches on the
  mode.

#### Decision 3: What `strict` means after the soak

Phase 3 deletes the proximity scan. `strict` stays an accepted value, so no
existing file reports a problem, and from then on runs the target rule; the
order collapses to `seatbelt` < `target` = `strict`. A forced strict (an
unreadable or malformed project file) therefore means the target rule. The
`forced_strict_clause` text and the settings validator say so.

```text
// Illustrative interface; verify during implementation
_git_target.verdict(command: str, cwd: str, payload: dict) -> Verdict | None
    # None: allow. Verdict(row: "A" | "B1".."B5" | "C", target: str, reason: str)
_git_target.targets(tokens, cwd) -> set[str]   # unresolvable -> {PRIMARY}
_git_target.primary_of(path: str) -> str | None   # None: bare repo or not a repo
```

### Existing Infrastructure Audit

| Proposed Component | Existing Module | Decision |
| --- | --- | --- |
| Command-position tokenizer | `_user_git_seatbelt.py` | Reuse: the target module imports its tokenizer; no second parser. |
| Seatbelt rows (B1) | `_user_git_seatbelt.py` | Reuse unchanged; target runs them first. |
| Target resolution, A, B2-B5, C | none | New: `routing/_git_target.py`. Under the 1,500-line cap. |
| Proximity scan, admitted shapes, remote-host carve-out | `subagent_git_write_requires_orchestrator.py`, `_git_admit.py`, `_audience.remote_test_hosts` | Replace: kept through the soak as the `strict` path and the shadow verdict, deleted in Phase 3. |
| Mode reader | `_audience.py` (both copies) | Extend: third value. |
| SubagentStart Git row | `src/nexus/hooks/subagent_start.py` | Extend: shown for target too. |

### Decision Rationale

The evidence says the guard's value lies in one narrow class, writes to the
primary's tree, index or HEAD (R2), and its cost lies everywhere else (R1,
R3). A rule keyed on the target protects that class by construction and
leaves the rest alone. Round 4's objection to structural parsing (R4) was
against parsing to find writes; here parsing finds only the target, and in
the primary the rule is an allowlist that fails closed on whatever it cannot
read, so the bypass catalogue of rounds 1 to 9 (newline separators, quote
and backslash fusion, flag padding, spliced expansions) does not reopen: each
of those shapes yields either a verb not on the allowlist or an unresolvable
command, and both deny in the primary. The new exposure is the inverse one,
a target misread as a linked worktree, which Risk 1 covers.

Shipping as a third value rather than changing `strict` keeps nexus's
rollback to one line of `.nexus/project.json` during the soak and leaves
every plugin user exactly where they are.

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
real catches R2 names: `git checkout --detach` or a branch switch in the
primary moves HEAD under the main session, and `git add` or `commit` in the
primary is RDR-184 Gap 4's shared-index sweep. Nor do they protect against
the shared-state rows B2 to B5.

**Reason for rejection**: Sam's ruling 1; it gives up the one class that
earns the guard.

### Briefly Rejected

- **Change `strict` in place, no soak**: one release with no way back but a
  revert and another release; the shadow comparison (Phase 2) would not exist.
- **Deny all hidden git everywhere**: the audit's own scan scripts and the
  python-heredoc class (R3) would keep tripping in linked worktrees where
  they cannot reach the primary.

## Trade-offs

### Consequences

- Positive: nexus guard denials should fall from about 150 a day to the
  primary-and-shared-state class; the target is under 10 a day (Phase 3).
- Positive: about 6,000 lines of guard and its tests leave the tree in
  Phase 3.
- Negative: in a session's own linked worktree, a subagent may commit or
  stage in an index the main session also uses. That is RDR-184 Gap 4 in a
  smaller place, accepted by Sam's ruling 2.
- Negative: hidden git and scripts on disk in a linked worktree are not
  read, so a B row can be reached that way.

### Risks and Mitigations

- **Risk 1**: the tokenizer misreads a target and a primary write passes.
  **Mitigation**: unresolvable targets count as the primary; a `;`-joined
  `cd` contributes both directories; the replay fixture of real denied
  commands; and the Phase 2 shadow verdict, which logs every command strict
  denies and target allows, each one classified by hand before Phase 3.
- **Risk 2**: a user's `strict` over a project's `target` runs the old
  scan during the soak, which exempts linked worktrees wholesale and so
  allows some B1 rows target denies. **Mitigation**: none needed beyond
  the soak's end; Phase 3 makes `strict` the target rule.
- **Risk 3**: flipping `.nexus/project.json` before the release is installed
  everywhere. **Mitigation**: A2.4: an old plugin reads `target` as strict
  and reports it, so the failure is the current behaviour plus a notice.
  Flip after the release is installed anyway.
- **Risk 4**: git spawns per call (common dir, worktree list) slow every
  subagent Bash call. **Mitigation**: spawn only when the command has a git
  word in command position; measure p50 and p95 against the current guard in
  Phase 1 and record both.

### Failure Modes

- A false allow is silent; the shadow log (Phase 2) is how it is seen.
- A false deny is visible in the hand-back; the deny text names the target
  it resolved, so the agent or the reader can see the misread.
- git cannot be started or times out while resolving the primary: every
  target is treated as the primary, and the message says the state could not
  be read.

## Implementation Plan

### Prerequisites

- [ ] Sam accepts this RDR.
- [ ] At accept, the epic and phase beads below are created (Sam's ruling 5).

### Minimum Viable Validation

Phase 1's behaviour suite: the hook run as a subprocess against real tmp
repositories (a primary, two linked worktrees, another repository, a scratch
repository) denies a `git checkout -q --detach` and the nexus-3c92m incident
commands from the primary cwd, and allows a commit in a linked worktree
reached by `cd <wt> &&`, `git -C <wt>` and `W=<wt>; git -C "$W"`.

### Phase 1: `target` mode in the plugin

Test first. Every test drives the hook as a subprocess with a real payload
against real repositories; no mocked git.

#### Step 1: Tests

- One deny test per row: (A) each non-read-only verb class in the primary
  (commit, add, checkout `--detach`, switch, reset, stash push, worktree add,
  push), and each target form reaching the primary (cwd, `-C`, `cd X &&`,
  `cd X;`, `GIT_DIR=`, `--work-tree`, an unresolvable `-C "$(...)"`); B1 one
  test per seatbelt row in a linked worktree; B2 config write, `--worktree`
  write without `extensions.worktreeConfig`, `remote set-url`, upstream of
  another branch; B3 `worktree remove` of a sibling and of its own tree; B4
  `branch -D`, `branch -f` and `update-ref` of a branch checked out in the
  other worktree; B5 `stash pop` of a sibling's entry, `gc`, `maintenance
  run`; (C) `bash -c 'git commit ...'`, `eval`, `| sh`, `xargs git`, `find
  -exec git`, `$G commit` from the primary cwd. Each asserts the hook denies
  before git runs (the repository's state is unchanged after).
- One allow test per false-denial class the audit and resample sampled: a
  commit and add in a linked worktree by cwd, `cd`, `-C` and `VAR=` forms;
  read-only git in the primary (`log -- scripts/git-push-develop.sh`,
  `merge-base --is-ancestor`, `stash list | head`, `grep` for a verb word);
  read-only git with python, sed or awk in the same command; a python heredoc
  whose text says `git commit`; a scratch-repository `init`, `config` and
  commit; a fetch of a feature branch; a non-force push of the worktree's
  branch; `ssh <host> 'cd x && git checkout ...'`; `bash -c 'git commit'` in
  a linked worktree. The fetch, push and scratch cases run from a linked
  worktree cwd.
- The bypass catalogue of nexus-3c92m rounds 1 to 9, run in the primary,
  all deny.
- A replay fixture of the resample's 100 commands, scrubbed, each with its
  expected verdict.
- Windows path forms: `-C C:\x` quoted, `C:/x`, `/c/x`, and a backslash path
  the tokenizer cannot resolve (which must deny in the primary).
- Settings: `target` parsed, ordered and combined in both `_audience.py`
  copies; an unknown value still forces strict; the docs table test.

#### Step 2: Implementation

`routing/_git_target.py`; `body()` dispatches `target` to it after the
seatbelt rows; the `SETTINGS` third value in both copies; `docs/settings.md`;
the SubagentStart predicate; the audience manifest entries (Decision 2);
`changelog/unreleased/<bead-id>.md`.

#### Step 3: Review and push

code-review-expert and substantive-critic with a "Ship when" line, then
test-validator. Before each push, `uv run scripts/windows_hand_test.py
--check`, and the listed tests (or `--set`) on native Windows (rule 14).

**Done when**: the Step 1 suite is green on macOS and native Windows; p50
and p95 hook latency against the current guard are recorded on the bead;
both reviewers' blockers are fixed; the change ships in a conexus release
(Sam's).

### Phase 2: nexus switches on, and the soak

#### Step 1: Flip

After the release is installed, one commit sets `.nexus/project.json`
`subagent_git` to `"target"`. Windows `--check` before the push.

#### Step 2: Shadow verdict

For the soak, the guard also computes the strict verdict for every subagent
git command under `target` and writes both verdicts to the existing routing
log when they differ. Nothing denies on the shadow. This code ships with
Phase 1, off unless the mode is `target`, and is deleted in Phase 3.

**Done when**: 14 days on `target`; every command strict denied and target
allowed is classified by hand, with zero landing on the primary's tree,
index or HEAD or on shared state; nexus guard denials are under 10 a day;
and at least 90% of a hand sample of target denials are on the primary or
shared state. A false allow found here stops the phase: fix, add its test,
and restart the 14 days.

### Phase 3: Delete the proximity scan

Delete the proximity scan and the strict-only paths of
`subagent_git_write_requires_orchestrator.py`, `_git_admit.py`, the
remote-host carve-out (`remote_test_hosts` and its file's documentation), the
shadow verdict, and their tests; `strict` runs the target rule (Decision 3);
update `docs/settings.md`, the validator text, `forced_strict_clause`, and the
audience manifest (`_git_admit.py` and the `remote_test_hosts` predicate
leave it). Test first: the Phase 1 suite runs under `strict` as well as
`target` and passes unchanged. Both reviewers and test-validator; Windows
run before the push (rule 14).

**Done when**: the guard and `_git_target.py` together are under about 600
lines and the routing tests under about 1,500 lines; the Phase 1 suite is
green on macOS and native Windows under both values; the change ships in a
conexus release (Sam's).

### Rollback

- During Phase 2: set `.nexus/project.json` back to `"strict"`, one commit,
  no release.
- After Phase 3: revert the Phase 3 commit and release; the old scan
  returns as `strict`.

### Beads to create at accept (Sam's ruling 5)

Do not create these before Sam accepts.

| Bead | Type | Depends on |
| --- | --- | --- |
| RDR-260: subagent git guard by resolved target | epic | none |
| Phase 1: `target` mode in the plugin (tests, module, setting, row, release) | task, child of the epic | none |
| Phase 2: nexus switches to `target`; 14-day soak with the shadow verdict | task, child of the epic | Phase 1 bead, and its release installed |
| Phase 3: delete the proximity scan, `_git_admit.py` and the remote-host carve-out; `strict` runs the target rule | task, child of the epic | Phase 2 bead |

Each bead's description carries its phase's done-when, word for word.

### Day 2 Operations

| Resource | List | Info | Delete | Verify | Backup |
| --- | --- | --- | --- | --- | --- |
| `subagent_git: "target"` in `.nexus/project.json` | `nx settings show` | `nx settings show` names the effective mode and its source | set another value | the Phase 1 suite | git history |
| Shadow verdict lines in the routing log | the routing log | per line: command, cwd, both verdicts | deleted with the code in Phase 3 | the Phase 2 hand classification | N/A |

### New Dependencies

None. stdlib only.

## Test Plan

- **Scenario**: a subagent in the primary cwd runs `git checkout -q --detach
  origin/x` — **Verify**: denied, row A, HEAD unchanged.
- **Scenario**: a subagent with cwd in the primary runs `cd <wt> && git add
  f && git commit -m m` — **Verify**: allowed; the commit is on the worktree's
  branch.
- **Scenario**: `cd <wt>; git commit -m m` — **Verify**: denied, row A,
  because the `cd` may fail and leave the primary as the target.
- **Scenario**: `git -C "$(pwd)/../x" commit` from a linked worktree cwd —
  **Verify**: denied, row A: the target is unresolvable, so it counts as the
  primary.
- **Scenario**: from a linked worktree, `git stash pop` — **Verify**:
  denied, B5; the sibling's stash entry is still there.
- **Scenario**: from a linked worktree, `git branch -D` of the other
  worktree's branch — **Verify**: denied, B4, by the hook and not by git.
- **Scenario**: from the primary cwd, `bash -c 'git status'` — **Verify**:
  denied, row C, with the spell-it-plainly message.
- **Scenario**: the main session (no `agent_id`) runs `git commit` in the
  primary — **Verify**: allowed.
- **Scenario**: `subagent_git: "bogus"` — **Verify**: strict, and a problem
  reported, unchanged from RDR-259.

## Validation

### Testing Strategy

The Phase 1 suite is the contract; Phase 3 runs it under both values. The
Phase 2 soak is the field measurement, with its numbers in the done-when.

### Performance Expectations

Not estimated. Phase 1 records the hook's p50 and p95 against the current
guard on the same commands.

## Finalization Gate

### Contradiction Check

To be completed at gate.

### Assumption Verification

A2.2 and A2.3 are verified by Phase 1's tests before implementation code
lands; A2.1 and A2.4 are verified by source.

#### API Verification

| API Call | Library | Verification |
| --- | --- | --- |
| `git rev-parse --path-format=absolute --git-common-dir` | git | Spike (Phase 1) |
| `git worktree list --porcelain` | git | Spike (Phase 1) |
| `shlex.shlex(punctuation_chars=True)` | Python stdlib | Source Search (seatbelt) |

### Scope Verification

The Minimum Viable Validation is Phase 1 Step 1's suite, in scope.

### Cross-Cutting Concerns

- **Versioning**: the third value is new; an old plugin reads it as strict
  (A2.4).
- **Incremental adoption**: nexus only, by its project file; plugin users
  unchanged.
- **Deployment model**: plugin hooks and the wheel's SubagentStart row ship
  in one conexus release (Sam's).
- **Build tool compatibility, Licensing, IDE compatibility,
  Secret/credential lifecycle, Memory management**: N/A.

### Proportionality

To be completed at gate.

## References

- T2 `nexus/process-effectiveness-audit-2026-11-29` (the audit).
- T2 `nexus/process-fixes-plan-2026-11-29`, fix 1 (the plan and resample).
- T2 `nexus/sam-ruling-process-fixes-2026-11-29`, items 1 to 5.
- T2 `nexus/analysis-subagent-git-guard-denials-2026-11-25`.
- T2 `nexus/3c92m-code-review-round4-2026-08-20`.
- `conexus/hooks/scripts/routing/subagent_git_write_requires_orchestrator.py`
  (module docstring), `_user_git_seatbelt.py`, `_git_admit.py`.
- `conexus/hooks/scripts/_audience.py`, `src/nexus/hooks/_audience.py`,
  `src/nexus/hooks/subagent_start.py`, `tests/plugin-audience.yaml`,
  `docs/settings.md`.
- RDR-184, RDR-259, RDR-258.

## Revision History

- 2026-11-28: Drafted.
