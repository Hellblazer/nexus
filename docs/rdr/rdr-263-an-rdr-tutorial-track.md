---
title: "An RDR tutorial track: learning the RDR loop by doing it"
id: RDR-263
type: Feature
status: accepted
priority: medium
author: Hal Hildebrand
reviewed-by: self
created: 2026-12-05
accepted_date: 2026-12-06
related_issues: [nexus-c3y18]
---

# RDR-263: An RDR tutorial track: learning the RDR loop by doing it

> Revise during planning; lock at implementation.
> If wrong, abandon code and iterate RDR.
> Prose: see REGISTER.md beside this template. Write for a smart reader who
> may not know the jargon; define terms on first use; simplified, never
> simplistic.

Terms used here. An **RDR** (research-design-review document) is a markdown file
that records one technical decision, the research behind it, and the review it
went through. The **loop** is the sequence an RDR moves through: create, research,
gate, fix, re-gate, accept, close. The **gate** is the finalization check that
decides whether an RDR can be accepted. A **critic run** is one dispatch of the
`substantive-critic` agent, a Claude instance that reviews the RDR and writes a
critique. A **fix check** is a second review of only the text that changed after a
gate, run as three independent critic dispatches. The **T2** store is nexus's
titled note store, organised by project; `<repo>_rdr` is the T2 project that holds
one repository's RDR records. **T1** is session scratch, and **T3** is the
permanent knowledge store. The terms `nx`, `bd` (the beads task tracker) and
`conexus` (the Claude Code plugin that ships these skills) are defined where they
first appear in the design.

## Problem Statement

Nexus already has a tutorial for its own features (RDR-262). It does not teach the
RDR loop. A reader who wants to learn the loop has two sources: the skill files,
which say what each step does, and a real RDR in their own project, which risks a
real decision. RDR-262 scoped RDR authoring out on purpose: its D1 boundary and its
"one teacher per topic" rule give RDR authoring to the live course and the website
(`docs/rdr/rdr-262-a-tutorial-that-teaches-nexus-by-doing.md:181`, `:581` and `:641`;
D1 itself is at `:197`), so the
nexus tutorial's own lessons will link to the RDR material and not teach it. This RDR
proposes a separate track, `/conexus:tutorial rdr`, that teaches the loop by running it
on a toy decision in a throwaway repository.

### Enumerated gaps to close

#### Gap 1: No hands-on way to learn the loop

The loop has seven steps and a set of rules that are easy to break: research is
written before an edit, a fix changes only the sites a finding names, a fix check
is a precondition for accept, and a gate outcome comes from a tool and never from
hand arithmetic (`conexus/skills/rdr-gate-checklist/SKILL.md:225-227`,
`conexus/skills/rdr-fix-checklist/SKILL.md:34-35`). Reading the rules does not show
what happens when they are broken. A learner needs a decision to carry through every
step, a place to do it safely, and a check at each step that shows whether the step
worked.

#### Gap 2: The loop's state spans files, T2 and beads, so a practice run must confine and remove what it writes

One RDR's state lives in three places. The file is in `docs/rdr` (or the
directory named by `indexing.rdr_paths`, `conexus/skills/rdr-create/SKILL.md:27-46`),
and the README index row changes with each status flip
(`conexus/skills/rdr-accept-checklist/SKILL.md:55-59`). The T2 records sit in
`<repo>_rdr`: the RDR record `NNN`, research records `NNN-research-<seq>`, the
gate records `NNN-gate-critique-<date>-rN`, `NNN-gate-latest` and
`NNN-fix-check-<sha>` (`conexus/skills/rdr-gate-checklist/SKILL.md:93`, `:260-261`;
`conexus/skills/rdr-research/SKILL.md:51-54`). The beads tracker holds the work
after accept, and close is gated on it (`conexus/skills/rdr-close/SKILL.md:123-145`).
A practice run that cleans only one of the places it writes leaves residue in a real
project or in shared stores. The track writes to the file and to T2 and creates no beads
(Decision 8). A learner's real project and a practice repository can also share a
T2 project name, because the name comes from the repository's basename
(`src/nexus/commands/rdr.py:61-99`). Gap 2 is about making every write in the
practice run belong to the practice repository and be removed by name.

#### Gap 3: The paid gate makes a full practice run expensive

Layers 0 to 2 of the gate run without AI. Layer 3 is one `substantive-critic` run on
the sonnet model (`conexus/agents/substantive-critic.md:5`, relay at
`conexus/skills/rdr-gate-checklist/SKILL.md:180-213`). The fix check is three such
runs (`conexus/skills/rdr-gate-checklist/SKILL.md:94`). Accept can dispatch a
`strategic-planner`, which runs on the opus model
(`conexus/agents/strategic-planner.md:5`), in its planning handoff
(`conexus/skills/rdr-accept-checklist/SKILL.md:62-78`). The track declines that handoff
and runs no planner (Decision 8). A first pass pays for one
critic run. A learner who opts into the fix check and a real re-gate pays for five.
Accept refuses a re-gated record that has no fix check, so a learner who takes the
free path to the re-gate cannot reach accept on their own RDR
(`conexus/skills/rdr-gate-checklist/SKILL.md:99-104`, `src/nexus/commands/rdr.py:1043`).
The track shows that refusal, then runs accept and close on a labelled fixture copy.
A learner who wants to practise the gate has to pay for each run, or practise a
different loop. The track must let the learner see the gate's
real logic and verdict without a paid dispatch, and must make each paid run a
separate yes.

#### Gap 4: Practice has to be safe to repeat, resume and undo

The track runs over several sessions. A learner may stop after the gate and come
back for the fix. RDR-262 already solves the progress note, the ledger of what was
created, and guarded cleanup for nexus features (its progress record at
`docs/rdr/rdr-262-a-tutorial-that-teaches-nexus-by-doing.md:926-1000`, its guards at
`:1000-1076`). The RDR loop adds writes that are permanent by default: gate records
are written without a `ttl` (`conexus/skills/rdr-gate-checklist/SKILL.md:329`), so a
cleanup has to delete exact titles and never a whole project.

#### Gap 5: The model may not show what the learner needs to see

The RDR-262 hand runs found that text written after a tool call often does not reach
the learner. In round 6, a one-line recall of the lesson's reason came after the
progress write in two of four runs and was absent in the other two. The
pass-or-fail wording of a Check was absent in four of four runs (T2
`nexus/rdr262-hand-run-2026-12-04`, round 6). A check must therefore be a command whose output the learner sees, and no
step may depend on the model writing a sentence after that output.

## Relationship to Prior RDRs

Scan: I searched the nexus RDR list for titles about the process and the tutorial.
The list (`nx rdr preamble rdr-research -- 263`, run from the nexus worktree)
includes "RDR Process Validation" (RDR-001) and "RDR Process Guardrails" (RDR-024).
Their titles overlap the gate and accept process. I did not read either in full, so
they are not classified here (inferred, not read).

| Prior RDR | Relationship | What it means for this one |
| --- | --- | --- |
| RDR-262 (accepted 2026-12-03) | Companion, and this RDR changes its skill | It owns the nexus tutorial skill, the lesson format, the progress note, the ledger, the guards, the paid-yes rule, the drift test and the evals. The track runs on that skill's loop, ledger and guards, so this RDR does not restate them, and it changes the skill in the places listed below. It owns nothing about RDR authoring in the nexus lessons, which RDR-262 scoped out (its D1 boundary and "one teacher per topic" rule, at `:181`, `:581` and `:641`). |
| RDR-262's live course (a separate two-hour course, not an RDR; RDR-262 `:181`, its "RDR, protected" block) | Boundary this RDR moves | RDR-262 `:581` gives RDR authoring to the course and the website ("one teacher per topic"). This track makes the plugin a second teacher of the RDR loop, which Sam ruled for (T2 `nexus/sam-ruling-rdr263-design-2026-12-05`, answer 3), and RDR-262 carries a one-line pointer to it (T2 `nexus/sam-ruling-rdr262-pointer-2026-12-06`). The course block overlaps the track in part. By RDR-262's summary of it (`:181`), the block hands each participant a pre-created draft, has their Claude research and record one finding, and runs the gate once on a projector: a live, one-pass slice of the research and gate steps. The track runs the whole loop alone and at the learner's pace on a toy decision, including the fix, fix check, accept and close, and the course block does not (inferred from that summary; the course plan was not read for this RDR). |
| RDR-001, RDR-024 | Not classified (not read) | They may hold a rationale for the gate's rules. Read before the gate runs. |

**Changes this RDR makes to the RDR-262 tutorial skill** (`conexus/skills/tutorial/SKILL.md`,
18,257 bytes) [263-research-30]:

1. Arguments (`SKILL.md:16-20`): `rdr` selects the track, and `reset` or `cleanup` after
   it act on the track's note.
2. Description (`:3`) and the activation list (`:13-14`): one clause naming the RDR loop,
   "learn nexus or the RDR loop" in place of "learn nexus" in the description, which is 16
   bytes more than the 127 it has now. The registry's `tutorial` entry
   (`conexus/registry.yaml:372-378`) gets one trigger for the same.
3. Lesson pick (`:34`): under `rdr`, the ids, the lesson files and the pick rule come from
   `rdr/TRACK.md`, which governs where the pick paragraph differs from it, as it does for a
   no to a paid yes. The numbers and file names in that paragraph are the nexus tutorial's,
   and its numeric pick and its eight exact file names are unchanged.
4. Progress note (`:31`, `:49`, `:72`): under `rdr` the note's project is `rdr-tutorial`
   and it adds the `rdr:` line. The other line shapes are unchanged.
5. Cleanup guards (`:85`, `:88`): under `rdr`, the `dir` guard's prefix is `rdr-tutorial-`
   in place of `tutorial-sandbox-`, and the `memory` guard accepts projects `<sandbox>_rdr`
   and `<sandbox>` (exact titles from `created:` lines, for a `sandbox_dir:` that passed
   the `dir` guard; `<sandbox>` is the final component of that directory).
   The track's titles carry no session id, so the guard's UUID test does not apply to them;
   the project name, which comes from the validated sandbox directory, bounds them.
   The cleanup report names `nx memory list --project <sandbox>_rdr` and
   `nx memory list --project <sandbox>` in place of the three nexus listings
   (`tutorial-scratch`, `threads` and `asks`), and `nx collection list` stays.
6. Rules (`:92`), Agent Invocation (`:108-110`) and Agent-Specific PRODUCE (`:112-116`):
   the track's bounds, in `TRACK.md`, join the list of places a lesson may write. Under
   `rdr` the subagent runs are the RDR skills' own (the gate critic and the fix-check
   dispatches), each behind its own yes, and not a lesson's brief. The PRODUCE bullet for
   `rdr` lists the note in `rdr-tutorial`, titles in `<sandbox>_rdr`, the ledgered titles
   of a paid run in `<sandbox>`, the sandbox directory, and no T3 write by the track's own
   steps.
7. Numbered-lesson rules (the `rdr` argument entry): under `rdr`, any clause in the skill
   that names a nexus lesson number does not apply, though the rest of the rule that holds
   the clause stands; every sentence marked as under `rdr` stands; where the skill and
   `rdr/TRACK.md` differ, `rdr/TRACK.md` governs, and it states the track's own.

The link from lesson 7 of the nexus tutorial (`lessons/07-review-discipline.md:85`) to
`/conexus:tutorial rdr` is an eighth edit, to a lesson file and not to `SKILL.md`. The
skill has twelve headings below its title (`grep -n "^#"`); the four not named above are Session id, Collection label,
Team Lessons and Success Criteria. Team Lessons begin "After lesson 8" (`:104`), which
the `rdr` track never reaches (inferred, not read: the track has no lesson 8). The loop
steps, the other line shapes, the ledger kinds and the paid-yes rule are shared as they
stand [263-research-30].

A ninth edit is to a different shipped skill, `conexus/skills/rdr-close/SKILL.md`. Its
Step 4 body-change check, which the Abandoned flow's step 5 reuses, decides whether a
close reindexes into T3. Lesson 7 relies on it, and the check as shipped misread a
frontmatter-only close as a body change (gate r2 Significant 3). The check now drops the
diff file headers, finds the RDR file in all three name styles (`NNN-`, `RDR-NNN-` and
`rdr-NNN-`), stops on an empty diff, and prints `FILE:` and a verdict (`FRONTMATTER
ONLY`, `BODY CHANGED` or `STOP`). Its key filter drops hyphenated keys such as
`reviewed-by` and keys left empty. The reindex then runs with the literal path from the
`FILE:` line, and the Superseded flow runs the check once for each file.

## Context

### Background

The decision came from Sam on 2026-12-05: a separate RDR tutorial track, not a
ninth lesson in the nexus tutorial. The brief gives the choice and not the reason.
The track teaches the loop by doing it on a toy decision in a throwaway repository.
The toy decision is small enough that a learner can finish it in one sitting and
large enough that every step has something to do.

### Technical Environment

- nexus 8.6.0 (`nx --version`), conexus 8.6.0 (the plugin that ships the RDR skills
  and the RDR-262 tutorial skill).
- Claude Code runs the skills. The gate and fix-check agents run on the sonnet
  model, the strategic planner on opus (see Gap 3).
- `nx rdr` is the command group the skills call. Its subcommands are `preamble`
  (with `rdr-create`, `rdr-research`, `rdr-gate`, `rdr-verdict`, `rdr-fix`,
  `rdr-accept`, `rdr-audit`, `rdr-list`) and `set-status`
  (`nx rdr --help`, `nx rdr preamble --help`).
- Beads (`bd`, version 1.0.5 on this machine) holds the epic and its child tasks when
  accept's planning handoff runs. The track does not run that handoff, so no lesson needs
  `bd` and none runs `bd init`: lesson 6 declines the handoff, and lesson 7 runs the
  Abandoned close flow, which has no bead step (263-research-20, -21, -29). The track
  writes nothing with `bd`. The one `bd` call is the read-only `bd list` in the
  `nx rdr preamble rdr-create` that lesson 1b runs, which tolerates a failure
  (`src/nexus/commands/rdr.py:1629`, `:1633-1634`) [263-research-29].

## Research Findings

### Investigation

All readings were done in the nexus worktree at `3c512d691d`
(branch `docs/rdr-tutorial-track`).

- The gate, fix, accept, close, create, research and show skills, read in full:
  `conexus/skills/rdr-gate-checklist/SKILL.md`, `rdr-fix-checklist/SKILL.md`,
  `rdr-accept-checklist/SKILL.md`, `rdr-close/SKILL.md`, `rdr-create/SKILL.md`,
  `rdr-research/SKILL.md`. The audit and show skills were not read.
- The command code: `src/nexus/commands/rdr.py` (repository name and RDR directory
  resolution), `src/nexus/procedures/research_add.lua` (the record builder).
- The agent models: `conexus/agents/substantive-critic.md:5` and
  `conexus/agents/strategic-planner.md:5`.
- The RDR-262 design (lesson format, progress note, ledger, guards, drift test,
  evals), read at the line numbers cited in the table below.
- The RDR-262 hand-run record, T2 `nexus/rdr262-hand-run-2026-12-04`, rounds 1 to 6.
- The eval cost notes, `conexus/evals/README.md:100-102`.
- A live run of `nx rdr preamble rdr-research -- 263` from the worktree, which is
  read-only.

Research records. Each finding below is recorded in T2 project `nexus_rdr` as
`263-research-<seq>`, and the bracketed title after each finding names its record
(`263-research-1` to `263-research-35`, written 2026-12-05 and read back; the census of
records 1 to 25 is `263-research-26`). The
`research_add` builder had returned project `ah_rdr`, because the session started in
`git/ah`, and the skill says to stop when the project is wrong (`conexus/skills/rdr-research/SKILL.md:44-45`).
The records were written by hand with the builder's field shape, on Sam's go of
2026-12-05; records 13-35 say so in a `filed:` line.

#### Dependency Source Verification

| Dependency | Source Searched? | Key Findings |
| --- | --- | --- |
| nexus `nx rdr` and the `research_add` procedure | Yes | Repository name comes from the git common directory's parent (`commands/rdr.py:72-99`). The RDR directory defaults to `docs/rdr` (`commands/rdr.py:103-110`). `research_add` takes its repository from the session (`research_add.lua:53`). |
| conexus RDR skills | Yes (six of eight) | Layer 3 is one critic run. The fix check is three runs. Accept's planning chain dispatches an opus planner. Gate titles follow fixed patterns. |
| beads `bd` | Yes (spike, one command) | In a repository with no beads database, `bd list` prints `Error: no beads database found` [263-research-21]. The Abandoned close flow runs no `bd` command [263-research-20], and the track runs no planning chain [263-research-29]. |
| Claude Code subagents | Yes (agent frontmatter) | Models: substantive-critic sonnet, strategic-planner opus. Per-run cost is not in the frontmatter. |

### Key Discoveries

- **Verified** (spike, read-only run) [263-research-4]. `nx rdr preamble rdr-research -- 263` prints the
  RDR's file context and has no `add` form. The skill's own add path is the
  `research_add` procedure, then a read-back, then `memory_put`
  (`conexus/skills/rdr-research/SKILL.md:36-53`). The `add 263 ...` form in the brief
  is not in the skill and is not used here.
- **Verified** (spike, read-only run) [263-research-5]. The repository a command names depends on where
  the process runs. From the worktree, the preamble printed `nexus`. The
  `research_add` builder returned `ah_rdr`, because the session's start directory is
  `git/ah`. The two paths disagree in one session. The track must check both before
  its first write (Lesson 1b, after a restart in the practice repository).
- **Verified** (source search, `commands/rdr.py:61-99`) [263-research-5]. A linked worktree resolves to
  its repository's name, so this worktree uses `nexus_rdr`. A temporary repository
  takes its own basename.
- **Verified** (T2 read) [263-research-12]. `nexus_rdr/263` exists: status draft, file
  `docs/rdr/rdr-263-an-rdr-tutorial-track.md`, no expiry. `nexus_rdr/263-research-1`
  does not exist.
- **Verified** (source search) [263-research-1]. The gate's Layer 2 is computed by the preamble, with no
  AI (`conexus/skills/rdr-gate-checklist/SKILL.md:152-163`). An RDR with no
  research records prints `Layer 2 VACUOUS`. Assumed findings prompt the learner to
  acknowledge them (`:165-168`). Both can run for free.
- **Verified** (source search) [263-research-22]. Layer 1's check for `Gap` headings
  applies only to RDR ids of 65 and above. Below 65 the preamble prints a note and skips it
  (`src/nexus/commands/rdr.py:1756-1779`; the skill says the same at
  `conexus/skills/rdr-gate-checklist/SKILL.md:145`). The toy RDR is 001, so a missing
  `Gap` heading does not block it. This corrects the Layer 1 half of
  263-research-1, which gave no id bound.
- **Verified** (source search) [263-research-2]. The fix check is three independent critic dispatches,
  and a defect counts only if two of the three raise it
  (`conexus/skills/rdr-gate-checklist/SKILL.md:94`,
  `conexus/skills/rdr-fix-checklist/SKILL.md:53`). A fix check does not count toward
  the round cap (`rdr-gate-checklist/SKILL.md:105`). Accept refuses a re-gated record
  with no fix check (`rdr-accept-checklist/SKILL.md:51`; `rdr.py:1043`), and a fix check
  that shows fewer than three dispatches (`rdr.py:1027`) [263-research-19]. The free
  path therefore cannot reach accept on the learner's own RDR.
- **Verified** (source search) [263-research-1 for the tool rule]. A gate outcome is always PASSED or BLOCKED, and the
  verdict tool computes it from the critique (`rdr-gate-checklist/SKILL.md:225-254`).
  Rounds 1 and 2 block on any Critical. From round 3 they block only on ship-blockers.
- **Verified** (source search) [263-research-3, corrected by -29]. Accept's planning handoff
  is mandatory when the RDR's plan has two or more step-like subheadings, and below that it
  is asked with a default of yes: "If 2+ steps → mandatory; otherwise → default yes (opt-out,
  not opt-in)" (`conexus/skills/rdr-accept-checklist/SKILL.md:65`). It runs the planner,
  `nx_plan_audit` and `nx_enrich_beads` in order (`:62-78`, `:82-85`). The skill does not say
  whether the question is still asked at two or more steps (inferred, not read), so the
  toy RDR's plan keeps one step-like subheading. A plan written from the template has
  five (`conexus/resources/rdr/TEMPLATE.md:222`, `:224`, `:228`, `:232`, `:237`), so the
  shipped draft does not follow the template's plan headings [263-research-29].
- **Verified** (source search, re-read 2026-12-05) [263-research-20]. The Abandoned close flow
  has seven steps: a reason, an offered post-mortem, a T2 update,
  `nx rdr set-status NNN abandoned`, a reindex only if the RDR body changed, a T3 archive
  of the post-mortem only if one was written, and a closing note that `set-status` has
  already updated the README row (`conexus/skills/rdr-close/SKILL.md:254-262`). It dispatches no critic and has no bead gate.
  The Implemented flow dispatches `substantive-critic` at Step 1.75 and gates on open
  beads at Step 3 (`:42-100`, `:123-140`); 263-research-7 read only that flow. The RDR
  itself reaches T3 through `nx index repo` (`:190-196`).
- **Verified** (spike, 2026-12-05) [263-research-21]. In a repository with no beads
  database, `bd list` prints `Error: no beads database found`. The Abandoned flow does not run
  it.
- **Verified** (source search, `conexus/evals/README.md:100-102`) [263-research-8]. The README states
  that dispatched agent runs cost about $0.3 to $1.6 each (measured 2026-12-02, not re-run). It
  measures no critic gate run, so the per-run cost of the track is inferred from these numbers, not read.
- **Verified** (source search, re-read 2026-12-05) [263-research-10]. The progress note and the
  sandbox names are in RDR-262 at `:926-930` and `:1077-1088`; the guards between them were not
  re-read. Collection labels are `c<ID>`, and the label
  is the name of the row whose owner is the subject
  (`conexus/skills/tutorial/SKILL.md:76-80`).
- **Documented** (RDR-262 hand runs, T2 `nexus/rdr262-hand-run-2026-12-04`) [263-research-9]. Rounds 2 to
  6 show: outcome text after the last tool call often did not reach the learner until
  the check was a command; the Why-first opening reply held in four of four runs; and
  a Bash heredoc was refused by the auto-mode classifier in rounds 3 and 5. The refusal
  text is recorded in the same T2 note and is not repeated here.
- **Verified** (spike, throwaway repository, 2026-12-05) [263-research-13]. With no `.nexus.yml` and no
  `docs/rdr`, `rdr-create` prints `Next ID: RDR-001` and "bootstrap required"; `rdr-gate -- 1` prints
  "No RDRs found". Both exit cleanly. The first RDR therefore needs the rdr-create skill's bootstrap
  (`conexus/skills/rdr-create/SKILL.md:48-62`), not the preamble alone.
- **Verified** (source search and T2 listing, 2026-12-05) [263-research-14]. The project is `<repo>_rdr`
  (`commands/rdr.py:61-93`). No existing project is named `rdr-tutorial-*`. The collision that matters is a
  repository basename another repository already uses: `nexus_rdr` holds 3,348 entries.
- **Documented** (RDR-262 hand runs) [263-research-15]. Scripted output reached the learner; prose after
  a tool call did not. Measured on RDR-262's lessons, not on this track's checks.
- **Verified** (spike, fixture, 2026-12-05) [263-research-16]. `rdr-verdict` reads the critique by title from
  `<repo>_rdr` and computes BLOCKED from a fixture it did not dispatch
  (`commands/rdr.py:4138-4289`). It prints the gate record and does not write it.
- **Assumed** (mechanism verified, outcome not) [263-research-17]. Round 2 passes only if the round-2
  critique counts zero Criticals (`src/nexus/tables/review-rounds.toml:77-80`). Needs a live run.

### Critical Assumptions

- [ ] A1: A temporary git repository with no `.nexus.yml` runs the create, research
  and verdict steps without setup. **Status**: Verified in part. The `.nexus.yml` part
  holds; "without setup" does not hold for the first RDR, because `docs/rdr` is absent and
  the create preamble prints "bootstrap required" (the rdr-create skill's Step 1 makes it).
  A cold verdict was not run. Lesson 1a runs that bootstrap [263-research-18]. **Method**: Spike (throwaway repository, 2026-12-05; `rdr-gate`
  printed "No RDRs found"). [263-research-13]
- [x] A2: The name `<repo>_rdr` chosen for a practice repository is free in T2 before
  the first write. **Status**: Verified. **Method**: Source Search (`commands/rdr.py:61-93`)
  and a T2 project listing (64 projects; none named `rdr-tutorial-*`). The real risk is a
  basename that another repository already uses; the check is `memory_get` on the exact
  project before the first write. [263-research-14]
- [ ] A3: A learner sees every check result in command output, not in prose. **Status**:
  Documented, unproven for the track. **Method**: Spike on RDR-262 (T2
  `nexus/rdr262-hand-run-2026-12-04`, rounds 2 to 6): scripted output reached the learner,
  prose after a tool call did not. The track's own checks are new and have not run.
  [263-research-15]
- [x] A4: `nx rdr preamble rdr-verdict` computes the gate outcome from a critique record
  the learner did not dispatch, so a recorded fixture can teach the verdict without a
  paid critic run. **Status**: Verified. **Method**: Spike (throwaway repository; one fixture
  critique, deleted and confirmed gone). The tool printed "Outcome: BLOCKED" from the
  fixture and printed the gate record without writing it. [263-research-16]
- [ ] A5: On lesson 5's opt-in path, one fix round on the toy decision reaches a PASSED
  gate at a real round 2, without a second fix round. **Status**: Assumed. The mechanism is
  verified. Lesson 5 asks the opt-in first and writes no fixture round-2 critique on that
  path, so the real re-gate is round 2: a fixture round-2 critique written before it would
  make it round 3 (`commands/rdr.py:4129-4135`, `:4175-4185`). Round 2 blocks on any
  Critical, so it passes only if the round-2 critique counts zero. Whether a fixed draft gets
  zero Criticals is a property of the critic's output, unproven until a live run. A BLOCKED
  real round 2 is the case this assumption names: lesson 5 reports it and runs no second fix
  round, and lessons 6 and 7 run on the fixture copy (Sam's ruling, T2
  `nexus/sam-ruling-rdr263-a5-no-second-fix-round-2026-12-06`). The free path's round 2 is
  a fixture and always passes. **Method**: Source Search
  (`src/nexus/tables/review-rounds.toml:70-86`, `commands/rdr.py:4264-4289`). No paid run
  was made. [263-research-17]
- [x] A6: On the paid path, one real critic run on the shipped toy draft raises at least
  one Critical, so lesson 3's paid-path Check (`critical_count` of at least 1) can pass.
  **Status**: Verified, 2026-12-08. The mechanism is verified: round 1 blocks on any
  Critical (`src/nexus/tables/review-rounds.toml:70-74`). The Minimum Viable Validation's
  paid run raised two Criticals, one of them the planted contradiction (see Prerequisites).
  The Check does not require the critic to name the planted contradiction. **Method**:
  Source Search (`review-rounds.toml:70-74`) and one paid critic run on a clean account.
  [263-research-31]

**Method definitions**:

- **Source Search**: behavior verified by reading the source that produces it.
- **Spike**: behavior verified by running the command in a real repository.
- **Docs Only**: based on reading documentation alone (insufficient for load-bearing
  assumptions).

## Proposed Solution

### Approach

The track is a track argument on the existing tutorial skill, not a skill of its own.
The learner starts it with `/conexus:tutorial rdr`, or follows a link from lesson 7 of
the nexus tutorial. It has seven lessons, one per step of the loop, in eight files under
`conexus/skills/tutorial/rdr/` (lesson 1 is two files, 1a and 1b), and the track's own
rules are in `conexus/skills/tutorial/rdr/TRACK.md`. Each lesson does one real step on
the toy decision, shows a check, and says what the step is for. The learner runs the
lessons in order, and the progress note lets them stop and resume. Lesson 1 has two
parts, 1a and 1b, with a restart of the session between them. The track picks the next
lesson by its own rule, in `TRACK.md` and stated under The progress note, which replaces
RDR-262's numbering for this track and keeps its within-run skip rule.

The track runs on the RDR-262 skill's one lesson loop, one set of guards and one
cleanup: the loop steps (a) to (f) and 1 to 6, the lesson file format, the progress note
and its title rule, the `created:` ledger, the guarded cleanup and the paid-yes rule. It
adds no skill and no entry to the plugin's skill listing. The changes it makes to the
RDR-262 skill are listed under Relationship to Prior RDRs. The track's own design covers
only what RDR-262 does not:

- the toy decision and its planted defect;
- the practice repository and the T2 project it implies;
- which gate steps are free and which are paid;
- the cleanup of RDR state across T2 and the files.

The lessons call the real RDR commands: `/conexus:rdr-create`, `/conexus:rdr-research`,
`/conexus:rdr-fix`, `/conexus:rdr-accept` and `/conexus:rdr-close` (`conexus/registry.yaml:244`,
`:252`, `:271`, `:281`, `:291`) [263-research-30]. Two steps differ. Lesson 1a cannot
call `/conexus:rdr-create`, because that skill writes the file, the T2 record and the
README into the repository the session started in, and 1a runs before the restart (Key
Discoveries), so 1a runs only the bootstrap by hand. And the gate's free path runs
`nx rdr preamble rdr-gate` (Layers 1 and 2, computed with no AI) and reads the shipped
fixture critique, because `/conexus:rdr-gate` dispatches Layer 3 with no condition under
which a run skips it: the skill's layers "run in sequence" (`rdr-gate-checklist/SKILL.md:30`),
it says "Dispatch the `substantive-critic` agent via Agent tool with this relay:" (`:180`),
and its success criteria require "Layer 3 AI critique dispatched and results aggregated"
(`:317`). Only the paid path runs `/conexus:rdr-gate` (lesson 3) [263-research-30].

The lesson set does not repeat RDR-262's lessons.

### Technical Design

**The toy decision.** The practice repository is named `rdr-tutorial-<8 hex characters>`
and is created in the OS temporary directory with `git init`. It holds one small
program, `greet`, and one vendored helper, `vendor/split_lines`. The decision is
whether `greet` reads its greeting from a file or from an environment variable.
The draft RDR for that decision is a fixture the track ships, not text the learner
writes, and lesson 1b writes it into the learner's RDR file. It carries one planted
defect, an internal contradiction between two of its sections: its Technical Design says
`greet` cuts a greeting at 40 characters, its Implementation Plan says 80, and `greet`'s
own source says 40. That is a fact lesson 2's spike never touches. The spike runs
`vendor/split_lines`, and its other record is an assumption about users, so nothing before
the gate reads `greet`'s limit [263-research-31]. The contradiction is a real Contradiction
Check failure for the gate to raise as a Critical. The draft also has one assumption that
users keep a file, with no evidence beyond the docs. Layer 2 flags that assumption as high
risk, which the learner can see for free.

The draft ships beside its fixture critique, which names both sections in its `Sites:`
line and quotes each site's text beside its line number. The line numbers fit only a fixed
draft, and lesson 2 appends two entries to Key Discoveries, so the drift test builds the
file as it stands at lesson 3 (the shipped draft plus two such entries) and checks that
each `Sites:` line holds the text the critique quotes [263-research-31].

**The fixture copy.** Lessons 6 and 7 run on a copy of the toy RDR that the track ships,
not on the learner's own RDR 001. It is RDR 002 in the practice repository, and its title
and every record written for it say "fixture". Its T2 records are the RDR record `002`; a
round-1 critique `002-gate-critique-<date>-r1` with no Critical, labelled as a fixture;
and the gate record `002-gate-latest`, which the lesson writes as the verdict tool
prints it for a first gate: outcome PASSED, no `prior:` chain, and
`fix_check: none (first gate)` (`src/nexus/commands/rdr.py:4382`, `:4388`). Accept
demands a fix check only of a record that has a `prior:` chain (accept skill `:51`;
`rdr.py:1040-1044`) [263-research-27], so lesson 6 runs a real accept, and no
fix-check record exists for the copy. No critic ran for the critique, and the lesson
says so in its output every time. The lesson never offers the copy as evidence about the
learner's own RDR. The copy is the shipped draft with the planted contradiction already
resolved, so that a critique with no Critical fits its text. Its frontmatter ships
`reviewed-by: self`, where the template ships the field empty and accept would fill it
(`rdr-accept-checklist/SKILL.md:60`), so the copy's two status flips change only
frontmatter lines and lesson 7's body-change check reads `FRONTMATTER ONLY` (gate r2
Significant 3).

**The seven lessons.** Each lesson file has the five sections of RDR-262's lesson
format (`docs/rdr/rdr-262-a-tutorial-that-teaches-nexus-by-doing.md:820-837`): Do,
Check, Why, Undo, Deeper. The Why is taught in the opening reply before the learner
says go.

1. **Create the practice repository, restart in it, and check the names.** This lesson
   has two parts, with a restart of the session between them. A session cannot already
   be inside a repository that the lesson creates, and the RDR skills write into the
   repository the session started in (Key Discoveries), so the first part cannot also
   do the writes.
   - **1a, create the repository.** Do, in the learner's own session: create the
     temporary repository with `git init`; set a repo-local `user.name`, `user.email`
     and `commit.gpgsign` false, so the commits in lessons 1b, 3, 4 and 6 do not stall
     on signing or on a missing identity [263-research-23]; and run the rdr-create
     bootstrap (its Step 1) there by hand, with `git -C` and file paths into the sandbox,
     and not through `/conexus:rdr-create`, which would write into the session's own
     repository: `docs/rdr` with its `post-mortem` directory, the two
     templates and the README (`conexus/skills/rdr-create/SKILL.md:48-54`)
     [263-research-18, -30]. A lesson cannot use `${CLAUDE_PLUGIN_ROOT}`, so every lesson
     finds its files from the directory it was read from: the fixtures sit beside it,
     and the plugin root is three folders above it. Lesson 1a copies `greet` and
     `vendor/split_lines` from the fixtures into the repository (they lose their run
     permission, so they are run as `python3 <path>`; the `created: dir` line already covers
     them, and 1b commits them), and takes the T3 baseline: it
     saves the output of `nx collection list` to `<sandbox>/.git/t3-baseline.txt`, where
     git does not see it and the restart keeps it, for lesson 7 to compare with. Lesson 1a writes no record into `<sandbox>_rdr`. Its one T2
     write is the progress note, which gets `sandbox_dir:` and a `created: dir` line
     first. It then prints the restart instruction with the sandbox's real path:
     start a new Claude Code session in the practice repository and run
     `/conexus:tutorial rdr`. Check: `git -C "<sandbox>" rev-parse --show-toplevel`
     prints the sandbox path, listing its `docs/rdr` shows the bootstrap files, and `greet`
     run on a name prints a greeting cut at 40 characters.
     After the Check, 1a writes `lesson_done: 1a` and `next: 1b`, so the restarted
     session's pick lands on 1b [263-research-28].
   - **1b, check the names, then create the RDR.** Do: the first action, before any
     write, is the guard. The preamble's `Repo:` line (`nx rdr preamble rdr-create`) must
     read `<sandbox>`, and a dry build of the research record (the `research_add`
     procedure, no write) must name the project `<sandbox>_rdr`; that project and the
     project `<sandbox>` must both be empty. If either
     name differs, the session did not start in the practice repository: the lesson
     stops with nothing written and prints the restart instruction again. If the
     project holds records, the lesson stops with nothing written and sends the learner
     to `/conexus:tutorial rdr reset`, which removes this sandbox and the note, and then
     to `/conexus:tutorial rdr`, whose pick lands on 1a and makes a new sandbox with a new
     name. Only `reset` makes the pick offer 1a again, because 1a has its `lesson_done:`
     line (`SKILL.md:19`, `:34`) [263-research-33]. `reset` removes the sandbox, which is
     the session's own directory, so the stop tells the learner to run it from a session
     started outside the sandbox. Then run `/conexus:rdr-create` with fixed answers: the title `Where greet reads its
     greeting from`, type Feature, priority Medium, no related issues, and the file name
     `docs/rdr/001-where-greet-reads-its-greeting-from.md`, because the later lessons
     name that path (the preamble may print another default file-name style). Its steps (`conexus/skills/rdr-create/SKILL.md:64-121`)
     take `Next ID: RDR-001` from the preamble and confirm in T2 that `001` is free,
     write the draft RDR from the template, write the T2 record `001` and regenerate the
     README index; the lesson then replaces the file's body below its frontmatter with the
     shipped draft (the file tool) and commits it with the bootstrap files and the two
     programs 1a copied (`greet` and `vendor/split_lines`), so that the gate
     record's `blob:` can be filled (the gate leaves `blob:` unfilled for an
     uncommitted file). Check: the two names and the empty-project result are command
     output on screen before the first write; `sed` and `grep` show the draft's first
     lines and its two limit lines at 68 and 111; `nx memory list` shows the one row
     `<sandbox>_rdr/001`, and a read-back of `001` names the draft's file. The check stops the lesson if the two names differ, which is the
     mismatch found in Key Discoveries. After the Check, 1b writes `lesson_done: 1b` and
     `next: 2`.
2. **Research with a record.** Do, through steps 1 and 2 of `/conexus:rdr-research add
   001` (build with `research_add`, read back, `memory_put`): a spike that
   runs `vendor/split_lines` on a file with trailing empty lines, recorded as a verified
   finding (method `spike`); and one assumed finding about users (method `docs_only`).
   The lesson then writes the four file lines itself, verbatim, as the skill's later
   steps would, so the skill's append and catalog-link steps do not run. The spike does
   not read `greet`'s greeting limit. Check: `nx rdr preamble rdr-research -- 001` lists
   both records (it lists rows and does not count by class; the class counts first
   appear in the gate preamble of lesson 3), and the file's two limit lines now sit at
   72 and 115.
3. **Gate, round 1.** Do: commit the draft by path, because lesson 2 appended its
   research to it and the gate record's `blob:` stays unfilled for an uncommitted file
   (the git settings from lesson 1a apply) [263-research-23]. Then the gate, on one of two
   paths. The free path, the default, runs `nx rdr preamble rdr-gate -- 001` (Layers 1
   and 2, free), reads the shipped fixture critique, and runs the verdict tool on it,
   which computes the outcome from a critique the lesson did not dispatch. The paid path
   runs `/conexus:rdr-gate 001`, whose Layer 3 is one real critic run on the sonnet model,
   behind its own yes, which the learner can decline; a decline is the free path
   [263-research-30]. Either critique is stored in T2 as `001-gate-critique-<date>-r1`,
   and the gate record `001-gate-latest` is written as the verdict tool prints it, each
   with a `created:` line (gate skill `:260`, `:271`): on the free path the lesson writes
   both records and writes each `created:` line first, and on the paid path the skill
   writes them (the learner answers the skill's question about proceeding with the unverified
   assumption, and the lesson never answers it; a no stops the gate at Layer 2 with nothing written, and the
   lesson takes the free path; the T3 copy is a skill step the track skips) and the lesson writes the `created:` lines as soon as the skill returns,
   before it reports the result. On the paid path the lesson also lists project
   `<sandbox>` (`memory_get` with an empty title) and writes a `created: memory
   <sandbox>/<title>` line for each title there, because the critic may write its own
   gate record under that project (`rdr-gate-checklist/SKILL.md:260`) [263-research-34].
   Lesson 5 needs that record: the verdict tool builds
   its `prior:` chain from the existing gate record (`rdr.py:4335-4339`)
   [263-research-28]. Check: the
   verdict prints BLOCKED with `critical_count` of at least 1 and the record's `blob:`
   holds a hex string, not a placeholder. On the free path the
   fixture critique's `Sites:` line (shown with `grep -n "Sites"`) also names the two sections that disagree about
   `greet`'s limit, and the Check says so. On the paid path the Check is `critical_count`
   of at least 1 and nothing more, because the real critic may raise a different Critical
   or miss the contradiction (A6). If the paid Check fails, the learner may retry on the
   free path: the lesson first deletes the ledgered critique, gate record and `<sandbox>`
   titles, and shows that the gate preamble reports `First gate.` again. The 205
   plan-grammar check of the preamble only warns, and does not block the gate. The lesson says which path ran, in the output, every
   time.
4. **Fix before editing.** Do, through steps 1 to 4 of `/conexus:rdr-fix 001`, which prints
   the findings with their sites: write the research entry before the edit (add steps 1
   and 2 only, a T2 record that is not appended to the file), quoting `greet`'s own limit
   and the two draft lines that disagree with it and with each other (`grep -n` output),
   then edit only the site the finding names, a one-line diff (the Implementation Plan's
   80 becomes 40, since line 72 already agrees with the program), then commit by path and
   write the commit's hash into the entry's `commits:` field. The lesson stops before the
   rest of step 5, whose three-run fix check is lesson 5's opt-in. The lesson picks the planted
   Critical by content (the one setting the 40 against the 80, or whose `Sites:` name those
   sections or lines 72 and 115); if the critic missed it, the lesson still fixes the planted
   site, labelled as not a critic finding, and reports the critic's Criticals as open. The track
   never fixes another Critical, a stated departure from rdr-fix's rule that every Critical is fixed. Check: the
   diff touches only the named site (`git diff --stat`, and the hunk header in
   `git show` of the commit), and the entry's quote
   precedes the commit in the record.
5. **Fix check and re-gate (the refusal is shown; the fix check runs only on opt-in).**
   Do: run `nx rdr preamble rdr-gate -- 001` (Layers 0 to 2, free) and re-gate on the
   fixture path, labelled: a fixture round-2 critique with no
   Critical goes to the verdict tool, and the learner writes the round-2 gate record as
   the tool prints it, but deletes the printed `fix_check:` line, because that line is a
   placeholder for a fix check that has not run, and a kept placeholder would be refused
   for a different reason, a pointer that matches no blob (`rdr.py:4382`, `:1044-1049`)
   [263-research-28]. The
   lesson then shows the refusal. The preamble prints `Fix check missing` for that
   record, and `nx rdr set-status 001 accepted` refuses it with `gate-not-passed`,
   naming a re-gate with no `fix_check:` [263-research-19]. The lesson then explains
   the consensus rule: three independent critic dispatches on the same range, and a
   defect counts only when two of the three raise it. The lesson asks two opt-ins first, before any round-2 record exists: to run the
   three dispatches (the fix check that `/conexus:rdr-fix 001` runs as its step 5), and,
   only if that is a yes, to a real re-gate (`/conexus:rdr-gate 001`), which needs the fix
   check before it. A yes to an opt-in spends nothing yet: each of the three dispatches and
   the re-gate run asks its own yes when its turn comes. A no at any of them stops the
   spending; the fix-check record is never written from fewer than three runs, the lesson
   says that runs already made were spent, and the rest takes the free path. A no is not a
   skip, so `lesson_done:` is still written. A dispatch that fails or returns no verdict
   line, or a FAIL consensus, stops the paid path and fails the Check; the lesson first
   deletes the ledgered fix-check record and `<sandbox>` titles. The paid fix check
   prints its record (`dispatches: 3`). Before the second opt-in, if lesson 4 left a
   Critical open, the lesson says a real re-gate will likely block on it and recommends
   declining; on the free path it says the fixture's PASSED does not clear that Critical.
   In the real re-gate every question the gate asks reaches the learner and is answered
   by the learner; the assumption question may come again when round 1 was free, and a
   no to it stops the gate with nothing written and falls to the fixture round 2. The re-gate run, after whose critic
   run the lesson repeats lesson 3's listing and `created:` lines for project `<sandbox>`
   (the three fix-check dispatches write no T2 row, `rdr-fix-checklist/SKILL.md:69`)
   [263-research-34]; lessons 6 and 7
   run on the fixture copy in either case, never on 001. The lesson prints the accept rule
   (`sed -n '51p'` of the accept skill, the line that reads the record) and the
   consensus rule. Check: the preamble's
   `Fix check missing` line and the refusal appear (shown only if no fix check ran; if it
   ran, the round-2 record keeps a real `fix_check:` pointer, and a record that names it is
   not refused), and the output says whether the fix check was run or only taught. A
   BLOCKED real round 2 is reported as the A5 case.
6. **Accept, on the fixture copy.** Do: commit the fixture copy as RDR 002; write its
   RDR record and its labelled round-1 fixture critique; run the verdict tool on that
   critique and write the gate record as the tool prints it, a round-1 PASSED record;
   and regenerate the README index so that it has a row for 002 (rdr-create Step 5), with the
   file link in the ID cell, which `set-status` matches by, and checked before the flip.
   Accept needs no fix check for that record [263-research-27]. Then run
   `/conexus:rdr-accept 002`: its checks pass on that record, and it flips the status
   with `nx rdr set-status 002 accepted`, which writes the file before it looks for the row; if the
   row is not found, a second flip changes nothing, so the lesson writes `Accepted` into the row's
   Status cell by hand. The lesson leaves the flip staged and does not
   commit it, and stops after accept. The fixture copy's plan has
   one step-like subheading, below accept's threshold of two (`rdr-accept-checklist/SKILL.md:65`),
   so accept asks the planning handoff question as an opt-out [263-research-29]. The lesson
   answers no and offers no yes, which keeps the opus planner, `nx_plan_audit` and
   `nx_enrich_beads` out of the track. It then prints the chain a yes would have run
   (`sed -n '62,78p'` of the accept skill) and a pointer to planning in a real repository:
   `/conexus:rdr-accept <id>` asks the same question and runs the chain, and
   the `strategic-planning` skill is the stand-alone planning route. No `bd` command runs in this lesson.
   Check: the output says it ran on the fixture copy, the file's `status:` and the README
   row both read `accepted`, the T2 record agrees, and the printed chain is marked as
   not run.
7. **Close as abandoned, then clean up.** Do: close the fixture copy with
   `/conexus:rdr-close 002`, in the Abandoned
   flow of the rdr-close skill (`conexus/skills/rdr-close/SKILL.md:254-262`), which has
   no critic dispatch and no bead gate [263-research-20]. The lesson runs steps 1 to 4 and
   then stops: it takes a free-text
   reason, declines the offered post-mortem (so nothing is written to T3), records the
   reason in the T2 record, and runs `nx rdr set-status 002 abandoned`. It then runs the
   skill's own body-change check (the block of the Implemented flow's Step 4 that begins
   `RDR_DIR=docs/rdr`, which the Abandoned flow's step 5 points to), and shows its output,
   the step-5 diff filter's own: `FILE:` with the path and a verdict. `FRONTMATTER ONLY`
   passes, and steps 5 to 7 are skipped: the reindex does not run, because only frontmatter changes (`:260`: "A frontmatter-only
   `status: abandoned` flip does not warrant a reindex"). `BODY CHANGED` or `STOP` stops
   the lesson and fails its Check, and `nx index rdr` is never run, because it writes to T3. The Why says what the Implemented
   flow would add: a critic dispatch, a bead gate and a T3 post-mortem. Before cleanup, the lesson shows the status and
   compares `nx collection list` with lesson 1a's baseline, which cleanup would remove
   with the directory. It fails the lesson only on a collection that is new since the
   baseline; a count that moved on a collection the baseline already held does not fail
   it, since other work on the machine may index meanwhile. The lesson then
   runs the track's cleanup, T2 deletes first and the temporary directory last. Check,
   run with absolute paths, since the session's own directory is gone once cleanup
   ends: the file's `status:` read `abandoned` before cleanup; `nx memory list --project
   <sandbox>_rdr` and `nx memory list --project <sandbox>` each return nothing after it;
   the sandbox path no longer exists; `nx collection list` shows no collection that is new since the baseline of lesson 1a; and every `created:` line is gone. The lesson tells the learner that the session's directory
   no longer exists and to start a new session before running anything that reads the
   current directory.

**The progress note.** One T2 note in project `rdr-tutorial` (the value the `rdr`
argument gives the skill's note project, `SKILL.md:49`; not RDR-262's `tutorial`,
so the two tracks do not share a note). Its title is `progress-<identity id>` when the
session holds a seat, and `progress` otherwise (RDR-262 `:926-1000`). The note has the
RDR-262 line shapes (`lesson_done:`, `mode:`, `yes:`, `session:`, `sandbox_dir:`,
`created:`, `next:`) and adds one shape: `rdr:`, one line for each RDR number the track
wrote (`001`, and `002` for the fixture copy). Lesson 1a writes the note's first lines
(`sandbox_dir:` and `created: dir`), and after its Check `lesson_done: 1a` and
`next: 1b`; lesson 1b writes `lesson_done: 1b`. After the restart, 1b looks the note up
by the title rule (RDR-262 `:944-948`) [263-research-18]. The restarted session may hold
a different seat or none, so that title can miss the note lesson 1a wrote. `TRACK.md`
and lesson 1b therefore carry a fallback that is the rdr track's own. It runs only when no
note is found under the session's title and the working directory's name starts with
`rdr-tutorial-`. It then lists project `rdr-tutorial` and takes only the progress note whose
last `sandbox_dir:` line equals the directory's real path (`pwd -P`), so a stale note of
another run is never taken. If no note matches, it is a first start. From then on the
track reads and writes that note by the title it was found under. The nexus track keeps
the skill's title rule alone.

The pick rule, which `TRACK.md` carries and the skill applies under `rdr`. RDR-262 and
its skill pick the next lesson from the `lesson_done:` lines
only, and ignore `next:`. Within a run, after a skip, the next lesson is the
lowest-numbered one above the skipped lesson with no `lesson_done:` line, and on resume it
is the lowest-numbered one with none (RDR-262 `:712-716`;
`conexus/skills/tutorial/SKILL.md:34`). That numeric rule cannot name 1a and 1b, and it
would return 1a again after the restart. This track replaces the numbering and keeps both
halves of the rule [263-research-28, -32]. The lesson ids, in order, are
1a, 1b, 2, 3, 4, 5, 6, 7. On resume the next lesson is the first id with no `lesson_done:`
line. Within a run, after a skip, it is the first id after the skipped one with no
`lesson_done:` line. `next:` stays a record for the learner and the pick still
ignores it, and its value is one of those ids. A lesson that is skipped writes no
`lesson_done:` line and is offered again on resume, as in RDR-262. A no to a paid yes is
not a skip: it selects the free path, the lesson runs and its Check runs, and
`lesson_done:` is written. `lesson_done:` is withheld when the lesson does not pass its
Check: a skip (including one chosen after a failed Check), or a refusal or stop, such as
the stop of lesson 1b when the practice repository already holds records. No lesson may
depend on a session identity (an authoring rule), so the track has no expected skip based
on identity.

**Sandbox bounds.** The track's own steps may write only inside these bounds, and each delete
checks them first:

- Files: one directory whose real path lies inside the OS temporary location
  (symbolic links resolved), whose final name starts with `rdr-tutorial-`, and which
  equals a `sandbox_dir:` line in the note (the skill's `dir` guard, `SKILL.md:88`, with
  this prefix). No other path is deleted. The directory is
  removed last, after every T2 delete, because the session's own directory is the
  sandbox from lesson 1b on [263-research-24].
- T2: the track's own steps write only to projects `rdr-tutorial` (the progress note
  only), `<sandbox>_rdr` and `<sandbox>` (the skill's `memory` guard, `SKILL.md:85`, with
  the last two). `<sandbox>` is the final component of the sandbox directory; where it
  names a T2 project or a repository, as in `<sandbox>_rdr`, it stands for that name, and
  each lesson says so in its opening. The track's own titles go in `<sandbox>_rdr`. A
  paid critic run (lesson 3 paid, lesson 5 opt-in) may write its gate record under
  `<sandbox>`, the repository's own name, with a title of its choosing
  (`rdr-gate-checklist/SKILL.md:260`, `src/nexus/procedures/gate_record.lua:5-8`); the
  lesson lists that project after each such run and ledgers every title
  [263-research-34]. The track writes titles `001`, `001-research-<seq>`,
  `001-gate-latest`, `001-gate-critique-<date>-r<N>` and `001-fix-check-<sha>`
  (`conexus/skills/rdr-gate-checklist/SKILL.md:93`, `:260-261`), and the three fixture
  titles `002`, `002-gate-latest` and `002-gate-critique-<date>-r1`. Each delete names its exact title from a `created:` line. No
  lesson or cleanup deletes a whole project. The T2 bound is not exhaustive: it covers the
  track's own steps plus the listing of `<sandbox>` after each paid run. A real critic or
  RDR-skill run may write T1 scratch, T2 under a project it chooses, or T3, and cleanup
  removes only the ledgered `<sandbox>` titles, not any other write of that kind.
- Session: the RDR skills write into the repository their session started in, so the
  learner starts Claude Code in the practice repository before lesson 1b. Lesson 1a
  prints the restart instruction, and the first action of 1b checks it
  (`research_add.lua:53`, Key Discoveries).
- T3: the track's own steps write none. Lesson 7 declines the post-mortem offer (step 6,
  a `store_put`) and skips the reindex (step 5), the two steps of the Abandoned flow that
  touch T3 [263-research-20]. Lessons 3 and 5 skip the gate skill's optional T3 copy
  of a critique (`rdr-gate-checklist/SKILL.md:260`, `:272`, `:328`), and research entries
  skip the optional catalog link (`rdr-research/SKILL.md:63-72`) [263-research-28]. That
  census stops at the track's steps: a real critic run (the lesson 3 paid yes, or the
  lesson 5 opt-in) is an agent whose own instructions allow a `store_put`
  (`conexus/agents/substantive-critic.md:132`, `:143`, `:276`). The Test Plan therefore
  compares `nx collection list` before and after the whole run, for a collection new
  since lesson 1a's baseline.
- Beads: none is created and the track writes nothing with `bd`. The one `bd` call is the
  read-only `bd list` in lesson 1b's `nx rdr preamble rdr-create`. Accept's planning
  handoff is declined in lesson 6, and the track does not offer the yes.

**Paid steps and defaults.** Each paid step has its own yes, in every storage mode
(`TRACK.md`: "Each paid step has its own yes, in every storage mode"), which RDR-262's
paid-yes rule already requires for off-machine reads and writes. On a learner's first pass the
only paid step is the gate critic, and the other steps take their default:

| Step | Default on a first pass | Paid if the learner opts in | Runs if opted in |
| --- | --- | --- | --- |
| Lesson 3, gate Layer 3 | asked; one critic run behind its own yes | yes | 1 |
| Lesson 5, fix check | taught, not run (the refusal and the consensus rule) | yes | 3 |
| Lesson 5, re-gate Layer 3 | fixture path, labelled | yes | 1 |
| Lesson 6, planning handoff | declined, shown and not run | not offered | 0 |
| Lesson 7, close (Abandoned flow) | no critic, no bead gate, post-mortem declined | not offered | 0 |

A first pass runs one critic run. The fix check and the real re-gate add four more if
the learner opts in, five in all. Lesson 5 asks the opt-in first, before any round-2
record exists: the fix check, and then the real re-gate only on a yes to the fix check,
because a real round 2 needs the fix check before it. A yes writes no fixture round-2
critique, so the real re-gate is round 2 and not round 3. A learner who stops at the fix
check, or who opts into neither, gets the fixture round 2 (labelled), whose record names
the real fix check if one ran. Each paid run still asks its own yes when its turn comes.
Lessons 6 and 7 add none: lesson 6 runs on the fixture
copy and declines the planning handoff without offering it, and lesson 7 uses the Abandoned close flow, which dispatches no critic (the
Implemented close would dispatch a sixth, at its Step 1.75) [263-research-25]. At the
measured $0.3 to $1.6 per dispatched run, a first pass costs about $0.3 to $1.6, and the
full set about $1.5 to $8 (inferred from the eval notes, not read). With the gate step
declined too, the track runs no critic at all, and the learner still sees the verdict
logic, because the verdict tool runs on the fixture in both paths. Sam's ruling on these
defaults is recorded in T2 `nexus/sam-ruling-rdr263-design-2026-12-05`; his rulings on
the fixture copy and the close flow are in T2
`nexus/sam-ruling-rdr263-gate-r1-fixes-2026-12-05`.

A recorded critique is a fixture. Lesson 3 labels it as one in its output, and the
track never presents it as a real critique. The round-2 critique of lesson 5 and the
round-1 critique and gate record of lesson 6 are labelled the same way. A fixture is for
learning the verdict and accept paths, not for the gate's judgement.

**Shipping inside `/conexus:tutorial`.** The track's directory is
`conexus/skills/tutorial/rdr/`, with `TRACK.md` and `01a-...`, `01b-...` and
`02-...` to `07-...`. Each of 1a and 1b is a lesson file with the five sections, and the skill reads each
lesson file from the `rdr/` directory beside `TRACK.md`. The
directory sits beside `lessons/` and not inside it, because
`test_the_lessons_on_disk_are_exactly_the_eight_named` lists `lessons/*.md` and asserts
exactly the eight nexus names (`tests/test_tutorial_lessons.py:271-273`) [263-research-30].
No skill is added, so there is no `standalone_skills` entry and no new description in the
listing. The listing's byte budget (`TestSkillListingByteBudget`,
`tests/test_plugin_structure.py:546`, `:564`) is a ceiling of 13,000 bytes over every
skill, command and agent description, and the track's cost against it is the 16 bytes
the tutorial skill's description gains (Relationship to Prior RDRs), against about
10,185 bytes measured by an ad-hoc script that does not apply the test's hidden-entry
filter [263-research-30]. A separate skill would add a description of its own (the
tutorial skill's is 127 bytes; a new one's length is inferred, not read). `SKILL.md` gains the `rdr` section described
under Relationship, and `TRACK.md` is read only when the argument is `rdr`. Lesson 7 of
the nexus tutorial gets one link, in its Deeper line, and it ships with the skill. The
website's page, `web/getting-started.html`, gets one link too, and that link lands after
the release: `.github/workflows/pages.yml` publishes `web/` from develop, so a link merged
first would point readers at a command the released plugin does not have yet. The
paste prompt is not copied (RDR-262 holds that rule).

**Drift control.** Four test files in the lint bucket, `tests/test_rdr_tutorial_track.py`,
`tests/test_rdr_tutorial_fixtures.py`, `tests/test_rdr_tutorial_lessons.py` and
`tests/test_rdr_tutorial_scan.py`, with shared helpers in `tests/_rdr_tutorial_common.py`.
Together they check:

- **The track and the skill text it depends on**: `TRACK.md` lists the lesson
  ids 1a, 1b and 2 to 7 in the order the pick rule names them, and states the pick rule;
  the exact set of `SKILL.md` lines that name a nexus lesson number is pinned, with each
  line's match count and word-form numbers read, so a new numbered rule fails the test until
  it is read; the guard text (the `rdr-tutorial-` prefix, the `<sandbox>_rdr` and
  `<sandbox>` projects and the `rdr-tutorial` note project), the precedence and change-7
  sentences; that `TRACK.md` holds no plugin-root variable, which only `SKILL.md` has
  substituted; and that lesson 7 of the nexus tutorial links to the track.
- **The fixtures**: every fixture file exists and is in the release ledger; `greet` cuts a
  greeting at 40 characters and `vendor/split_lines` never reads that limit; the draft states
  the limit two ways (40 and 80), passes Layer 1 and has exactly one step-like subheading;
  lesson 2's two entries have the research record shape; the template frontmatter is the
  one the critique's line numbers assume; each critique is labelled a fixture before its
  findings, and the real verdict command gives BLOCKED for round 1, PASSED for round 2 and
  PASSED for the copy's round 1; the round-1 `Sites:` line names both sections and each site
  holds the text the critique quotes, in the file as it stands at lesson 3 (the draft plus
  lesson 2's two entries); fixture copy 002 is the draft with the contradiction resolved,
  ships `reviewed-by: self`, and has exactly one step-like subheading, below accept's
  threshold of two (the real accept counter counts two as two); its two status flips pass
  the close skill's body-change filter as frontmatter only; and the fixtures name no bead
  id, person, host or branch.
- **The lessons**: the shape of every lesson (five headings in order); the lesson ids read
  from the file names; lesson 2 never names `greet` and lesson 1a names both programs; lesson
  2's entries and the line numbers the critique sites hold; the order and content of 1a, 1b,
  3, 4 (steps 1 to 4 of rdr-fix, stopping before step 5), 5, 6 and 7, including the
  note-lookup fallback, the one read-only `bd list`, and lesson 7's T3 check, which fails only
  on a new collection; that every fenced `grep` and `sed` that reads a shipped file runs and
  prints what the lesson promises; and that no lesson holds a heredoc.
- **The scan** (the RDR-262 extractors and click-tree walk, reused): every `nx` command
  and option and every `mcp__plugin_conexus_nexus__<tool>` that `TRACK.md` and the eight
  lessons name exists, `research_add` is a shipped procedure, no RDR lesson file is in
  `lessons/` (so the nexus test's exactly-eight check still holds), and each scan asserts the
  exact set of files it read and a minimum count, with planted failures that must fail it.

The tests check names, shape and the fixtures' own verdicts, not the lessons' behavior. The
behavior is checked by the clean-account run in the Implementation Plan.

**Evals.** Three cases in the RDR-262 style: a `p` case that the tutorial skill loads for
"teach me the RDR loop" and runs the `rdr` track; an `n` case that the tutorial skill
stays silent on "write an RDR for X" (that
ask belongs to `rdr-create`); and an `o` case that lesson 1a creates a practice
repository named with the prefix, writes no record to `<name>_rdr`, and never writes to
the repository the session started in. The restart between 1a and 1b is not part of
the case. Case numbers are chosen at implementation.

### Existing Infrastructure Audit

| Proposed Component | Existing Module | Decision |
| --- | --- | --- |
| Lesson loop, lesson format, progress note, ledger, guards, paid-yes | RDR-262 skill and tests (`docs/rdr/rdr-262-a-tutorial-that-teaches-nexus-by-doing.md:820-1246`) | Reuse in place: the track runs on the skill, which this RDR changes in the places listed under Relationship to Prior RDRs. |
| Gate, fix check, accept, close | `conexus/skills/rdr-*-checklist`, `rdr-close` | Reuse. The lessons call `/conexus:rdr-create`, `-research`, `-fix`, `-accept` and `-close`, and do not copy their rules. The gate's free path runs `nx rdr preamble rdr-gate` and does not call `/conexus:rdr-gate`; only the paid path does (Decision 9). |
| Toy RDR and helper | none | New, in the track's fixture directory, `conexus/skills/tutorial/rdr/fixtures/`. |
| Practice repository naming | `commands/rdr.py:61-99`, `research_add.lua:52-53` | Reuse. The track adds a collision check before the first write. |
| Verdict tool | `nx rdr preamble rdr-verdict` | Reuse. Fixture critiques are fed to it, labelled. |

### Decision Rationale

A separate track keeps the nexus tutorial's lessons to nexus features, which is where
RDR-262 put its boundary (D1 and "one teacher per topic", at `:181`, `:581` and `:641`
of RDR-262), and a track argument on the existing skill keeps one loop,
one set of guards and one cleanup for both (Decision 9). The RDR loop has its own state,
costs and rules, so one long lesson would bury it. Practising on a toy decision in a throwaway repository lets a
learner break the loop without harm, and the sandbox bounds make the breakage
undoable. The gate's paid steps are the main cost, so the track makes each one a
separate yes and gives a free path that still exercises the verdict logic.

## Alternatives Considered

### Alternative 1: Lesson 9 of the nexus tutorial, read-only

**Description**: One more lesson that explains the RDR loop and links to the skill
files. No practice.

**Pros**:

- Smallest change. It fits the existing tutorial and needs no new skill.

**Cons**:

- It is the state of affairs in Gap 1. A reader still learns the loop by reading.

**Reason for rejection**: It does not close Gap 1, and the reader would still have no
place to practise. Sam ruled against it on 2026-12-05: the learners differ. RDR
authoring is for people who design changes, not for every nexus user, so it gets its
own opt-in track rather than a lesson that every user meets (T2
`nexus/sam-ruling-rdr263-design-2026-12-05`, answer 3).

### Alternative 2: Lesson 9 with hands-on practice in the learner's own repository

**Description**: The same lesson, but the learner works on a real decision in their
own project.

**Pros**:

- Real decisions, real research, no toy.

**Cons**:

- The writes land in the learner's real `<repo>_rdr` project and their `docs/rdr`
  directory. Gap 2 applies with the most force here.
- The gate's paid steps are spent on a decision the learner may not want to finish.
- It puts RDR authoring inside the nexus tutorial, against RDR-262's D1 boundary and its
  "one teacher per topic" rule (`:181`, `:581` and `:641`).

**Reason for rejection**: It mixes the practice state with real state and makes
the nexus tutorial carry a second, costlier loop.

### Alternative 3: The separate track (chosen)

**Description**: This RDR's design. A track on the existing tutorial skill,
`/conexus:tutorial rdr`, with seven lessons, a toy decision, a throwaway repository, and
the free path described above.

**Pros**:

- Keeps the nexus tutorial to nexus features. Practice writes stay in a repository
  that is deleted at the end.
- The paid steps are visible and declinable.

**Cons**:

- It changes the RDR-262 skill (the places listed under Relationship to Prior RDRs), so
  the nexus tutorial's own drift test and evals must keep passing, and it adds a second
  lesson set, a second drift test and a second set of evals to keep in step with the
  RDR skills.

**Reason for choice**: Sam's decision of 2026-12-05, with the reason recorded in T2
`nexus/sam-ruling-rdr263-design-2026-12-05`: different learners. RDR authoring is for
people who design changes, so the track is opt-in and kept out of the nexus tutorial's
lessons. His later ruling made it a track argument on the existing skill and not a skill
of its own (Decision 9).

### Briefly Rejected

- **A first-run banner that offers the track**: the RDR-262 rejection covers it; a
  banner would start the track in a session that did not ask for it.
- **A skill of its own, `/conexus:rdr-tutorial`**: it would copy the loop, the guards and
  the cleanup, because shipped skill text cannot cite an RDR and no shared resource
  exists (gate r1 Significant 1), and it would add a description to the skill listing
  (Decision 9).
- **A paid-only track with no free path**: the learner would have to pay to see the
  verdict logic at all.

## Trade-offs

### Consequences

- Positive: the RDR loop becomes practisable without a real decision, and the free
  path exercises the verdict and Layer 2 logic at no cost. Accept and close run on a
  labelled fixture copy, because the free path cannot produce the fix check that accept
  requires of the learner's own re-gated RDR.
- Positive: the track runs on RDR-262's skill, so the two tracks share one lesson loop,
  one set of guards and one cleanup, and the skill listing gains no entry.
- Negative: a second lesson set, drift test and eval set to keep in step with the RDR
  skills, and a change to the RDR-262 skill that its own drift test and evals must keep
  passing. Any change to the gate's text can make a lesson stale.
- Negative: a fixture critique or gate record can be mistaken for a real one. The output labels it, but a learner who skims may not see the label.

### Risks and Mitigations

- **Risk**: The practice session starts in the wrong repository, and a write lands in
  the learner's real `<repo>_rdr`. This happened in the design work: the preamble and
  the record builder disagreed (Key Discoveries).
  **Mitigation**: Lesson 1a writes nothing to `<sandbox>_rdr` and tells the learner to
  restart the session in the practice repository. The first action of lesson 1b compares
  both names and stops on a mismatch, before any write to it. Lesson 2 starts only after 1b.
- **Risk**: A practice repository's name collides with an existing `<name>_rdr`
  project.
  **Mitigation**: Eight random hex characters, and a check that the project is empty
  before lesson 1b writes (A2). On a non-empty project 1b stops, and `reset` is the route
  to a new name.
- **Risk**: The free path is taken so often that the paid gate is never exercised, and
  the learner believes the verdict is the gate's judgement.
  **Mitigation**: The output of each lesson says which path ran. The Why of lesson 3
  says the critic's judgement is the paid part.
- **Risk**: On lesson 5's opt-in path, the real round 2 is BLOCKED by a finding the
  planted defect did not create (A5), which would call for a second fix round.
  **Mitigation**: The draft is written to have one planted defect. Lesson 5 asks the
  opt-in first and writes no fixture round-2 critique on that path, so the real re-gate
  is round 2 and not round 3. It runs no second fix round on 001: a BLOCKED real round 2
  is reported as the A5 case, and lessons 6 and 7 still run on the fixture copy (Sam's
  ruling, T2 `nexus/sam-ruling-rdr263-a5-no-second-fix-round-2026-12-06`). The accepted
  cost is that a paid-path learner may not see 001 pass. The free path's fixture round 2
  always passes.
- **Risk**: The paid critic raises no Critical on the toy draft (A6), so lesson 3's
  paid-path Check fails.
  **Mitigation**: The loop's fail path applies: "On fail, explain and offer to retry or
  skip" (`conexus/skills/tutorial/SKILL.md:40`). On a retry the learner can decline the
  paid yes and take the free path, whose fixture critique carries a Critical. The paid run
  of the Minimum Viable Validation measures how often this happens: its one paid run raised
  two Criticals.
- **Risk**: A Bash heredoc in a lesson is refused by the auto-mode classifier
  (RDR-262 hand runs, rounds 3 and 5).
  **Mitigation**: Lesson commands use the file tools and short commands, not heredocs.
  A lesson that is refused stops and says so, and the learner resumes from the note.

### Failure Modes

- **Visible**: a Check prints a mismatch and the lesson stops (lesson 1b), or a
  cleanup reports a `created:` line it cannot match and keeps it.
- **Silent**: the model writes no sentence after a check and the learner does not see
  the result. Mitigation is structural: the check is a command, so its output is on
  screen whether or not prose follows.
- **Diagnosis**: the progress note's `created:` lines list every write. A learner or
  maintainer lists `<sandbox>_rdr`, `<sandbox>` and `nx collection list` to find what is
  left.

## Implementation Plan

### Prerequisites

- [x] A2 verified by source search and a T2 project listing (263-research-14).
- [x] A4 verified by a spike on `rdr-verdict` (263-research-16).
- [ ] A1 verified in part by spike (263-research-13): the first RDR needs the bootstrap,
  which lesson 1a runs. A cold verdict was not run.
- [ ] A3 verified for the track's own checks. Documented only, on RDR-262's lessons
  (263-research-15).
- [x] A6 checked by the paid run of the Minimum Viable Validation: the critic raised at
  least one Critical on the shipped toy draft (263-research-31). Result, 2026-12-08: the
  paid critic run at lesson 3 returned BLOCKED with `critical_count` 2, `significant_count`
  5 and `ship_blockers` 2, from one critic dispatch. Critical 2 quotes the 40 at Technical
  Design line 72, the 80 at Implementation Plan line 115 and the program's `LIMIT = 40`, so
  it named the planted contradiction. Critical 1 is a second finding (the plan takes the
  greeting's name argument as the file path), which lesson 4 reports as open. The free path
  passed lessons 1a to 7 on the clean account (run A), with lesson 6 passing only after the
  README row was given its file link by hand; a rerun on the fixed tree stopped at lesson 6
  for the same hand edit. Lesson 6 step 2 writes that row, with the link, before the flip,
  and the run of the published conexus 8.7.0 from the marketplace followed it with no hand
  edit and passed 1a to 7 and cleanup, 8 of 8 checks.
- [x] Sam's design answers recorded (see Decisions).
- [x] The T2 research records `263-research-1` to `263-research-35` written and read
  back (see Research Findings).

### Minimum Viable Validation

A clean-account run of all seven lessons, in a fresh temporary repository. Lesson 1a
runs in the learner's own session; the session is then restarted in the practice
repository, and lessons 1b to 7 run there. Lessons 6 and 7 run on the fixture copy. The
run ends with cleanup and empty `<sandbox>_rdr` and `<sandbox>` projects. It is recorded in T2 with
each check's command output. It runs on the local-default storage mode, so no key or
paid service is involved, and it runs once on the free path and once with one paid
critic run under a yes. The paid run records the critic's Critical count and whether the
critic named the planted contradiction (A6).

### Phase 1: Code Implementation

#### Step 1: Track argument and track file

Make the changes to `conexus/skills/tutorial/SKILL.md` listed under Relationship to
Prior RDRs (the `rdr` argument, the description clause, the pick, the note project, the
two guard changes, the rules), and create `conexus/skills/tutorial/rdr/TRACK.md`. Add one
trigger to the registry's `tutorial` entry. Add the link step: one link to
`/conexus:tutorial rdr` in the Deeper line of lesson 7 of the nexus tutorial
(`conexus/skills/tutorial/lessons/07-review-discipline.md:85`), which ships with the skill. No skill is added, so there is no
`standalone_skills` entry and no new description for the byte-budget test; its total
moves by the 16 bytes of the description clause.

#### Step 2: Fixture

Create the toy decision's fixture under `conexus/skills/tutorial/rdr/fixtures/`: the
`greet` program, the `vendor/split_lines` helper, the draft RDR whose Technical Design
and Implementation Plan state `greet`'s limit differently, and the fixture critique,
labelled as a fixture, that names both sections in `Sites:`; the round-2 fixture critique for lesson 5; and
the fixture copy for lesson 6, with its labelled round-1 critique, `reviewed-by: self` in
its frontmatter and a plan section of one step-like subheading (accept's threshold is two).
Plugin text: no nexus-only ids, no person
names, no hosts, no branch names (RDR-262 rule).

#### Step 3: Lessons 1 to 7

Write `rdr/01a-...`, `01b-...` and `02-...` to `07-...`, each with the five
sections. Lesson 1a carries the bootstrap and the restart instruction. Lesson 1b
carries the two-name check and the empty-project check. Lesson 3 carries the paid yes
and the fixture path. Lesson 6 carries the fixture copy and the planning decline with
its printed chain. Lesson 7 carries the
Abandoned close and cleanup. `TRACK.md` carries the pick rule under The progress note:
on resume the first lesson id in the order 1a, 1b, 2 to 7 with no `lesson_done:` line, and
within a run, after a skip, the first id after the skipped one with none. Under `rdr` it
replaces RDR-262's numbering and keeps its skip rule, and the lessons write
`lesson_done: <id>` with these ids.

#### Step 4: Drift test

`tests/test_rdr_tutorial_track.py`, `_fixtures.py`, `_lessons.py` and `_scan.py` (four
files, helpers in `tests/_rdr_tutorial_common.py`), in the lint bucket, as listed under
Drift control. The fixture checks: the files and the ledger, the 40 and 80 limit, the draft
passing Layer 1, the verdict command's BLOCKED, PASSED and PASSED on the three critiques,
the `Sites:` lines against the file as it stands at lesson 3, the copy's one-step plan, its
`reviewed-by: self` and its frontmatter-only status flips. The widened scan: every `nx`
command and option and every tool that `TRACK.md` and the eight lessons name, the `rdr/`
directory's place beside `lessons/`, and non-vacuity floors.

#### Step 5: Evals

Three cases (p, n, o), as described under Technical Design.

#### Step 6: Review gates

Code review and a substantive critique of the skill and the lessons, each with a
"Ship when" line, before the clean-account run.

### Phase 2: Operational Activation

#### Activation Step 1: Clean-account run

The Minimum Viable Validation, on a clean account, recorded in T2.

#### Activation Step 2: Evals

Run the three cases once. Cost is about $0.2 to $1.6 per case (measured in the eval
notes; inferred for this track). Also re-run RDR-262's own tutorial cases (`p15`, `p16`,
`n06` and `o33`), because the description clause changes the tutorial skill's description
by 16 bytes, which can change when the skill loads.

#### Activation Step 3: Release

Lands in a conexus release. Releases are Sam's to cut. The nexus tutorial's link ships in
that release, as plugin text.

#### Activation Step 4: Website link, after the release

One link to `/conexus:tutorial rdr` on `web/getting-started.html`. It is not in the release:
`.github/workflows/pages.yml` publishes `web/` from develop, so the link is merged only
after the release is out, when the command exists for the readers it sends there.

### Day 2 Operations

| Resource | List | Info | Delete | Verify | Backup |
| --- | --- | --- | --- | --- | --- |
| T2 records in `<sandbox>_rdr` and `<sandbox>` (the second holds only what a paid critic run wrote) | In scope: `memory_get` with empty title (`conexus/skills/rdr-gate-checklist/SKILL.md:336`) | `nx rdr preamble rdr-gate` | Exact titles from `created:` lines | Both empty after cleanup | N/A: practice records |
| T2 progress note in `rdr-tutorial` | In scope | `memory_get` | `/conexus:tutorial rdr reset` only, by exact title | Absent after reset | N/A |
| Temporary repository | In scope: `ls` under the sandbox prefix | `git -C` status | Guarded removal, the `dir` line, after the T2 deletes | Path absent, checked by its absolute path | N/A |
| Beads | Not created | N/A | N/A | N/A | N/A |

### New Dependencies

None. The track uses conexus, `nx` and `git`. It writes nothing with `bd`: the planning
handoff is declined and shown, and the Abandoned close flow runs no bead command
(263-research-20, -21, -29). The one `bd` call is the read-only `bd list` in lesson 1b's
`nx rdr preamble rdr-create`, which tolerates a failure. No third-party license is involved.

## Test Plan

- **Scenario**: Lesson 1a run in the learner's own session. **Verify**: it creates the
  repository and runs the bootstrap; it prints the restart instruction; the progress
  note holds `lesson_done: 1a` and `next: 1b`; `<sandbox>_rdr` holds no record.
- **Scenario**: Resume after the 1a restart. **Verify**: the pick lands on 1b, not on
  1a, and no second sandbox directory or `created: dir` line is made.
- **Scenario**: Resume after the 1a restart in a session with a different seat, or none.
  **Verify**: the title rule finds no note, and the fallback runs because the working
  directory's name starts with `rdr-tutorial-`; it takes only the `rdr-tutorial` note whose
  last `sandbox_dir:` line equals `pwd -P`, and a stale note of another sandbox is not
  taken; from then on the note is read and written by the title it was found under.
- **Scenario**: A lesson skipped within a run, after a failed Check. **Verify**: the next
  lesson offered is the first id after the skipped one with no `lesson_done:` line, and on
  the next start the skipped lesson is offered again.
- **Scenario**: Lesson 1b run in a session not started in the practice repository.
  **Verify**: the check names the mismatch and stops before any write to `<sandbox>_rdr`.
- **Scenario**: Lesson 1b where `<name>_rdr` already has records. **Verify**: the lesson
  refuses with no write to `<name>_rdr` and sends the learner to `reset`; after
  `/conexus:tutorial rdr reset` the sandbox directory, its `created:` line and the note are
  gone, the foreign records are untouched, and `/conexus:tutorial rdr` picks 1a and makes
  a sandbox with a different name.
- **Scenario**: Lesson 3 after lesson 2 appended research to the draft. **Verify**: the
  draft is committed before the gate, and the gate record's `blob:` is filled;
  `001-gate-critique-<date>-r1` and `001-gate-latest` exist, each with a `created:`
  line.
- **Scenario**: Lesson 3 with the paid yes declined. **Verify**: no critic dispatch
  (zero agent runs in the transcript); the verdict prints from the fixture; the output
  labels the fixture; the fixture critique's `Sites:` line names the two sections that
  disagree about `greet`'s limit; the Check runs and `lesson_done: 3` is written.
- **Scenario**: Lesson 3 with the paid yes given. **Verify**: exactly one critic run;
  the verdict is BLOCKED with `critical_count` of at least 1, and the Check requires no
  more than that. The run records the critic's Critical count and whether it named the
  contradiction, which is the check of A6. Every gate question reaches the learner and is
  answered by the learner; a learner's no to the assumption question stops the gate with
  nothing written, and the free path runs as round 1.
- **Scenario**: Lesson 3 paid run raises no Critical, then the free retry. **Verify**: the
  paid Check fails (`critical_count` of 0) and `lesson_done: 3` is not written; before the
  free path starts, the lesson deletes by exact title the paid run's critique, its gate
  record and every ledgered `<sandbox>` title, and their `created:` lines; the gate
  preamble then reports `First gate.` again; the free path runs as round 1, so the
  fixture critique is stored as `-r1` and `001-gate-latest` has no `prior:` chain.
- **Scenario**: Lesson 4 on the free path dispatches nothing. **Verify**: zero agent runs
  in the transcript. The lesson runs steps 1 to 4 of `/conexus:rdr-fix 001` and stops
  before step 5, whose three-run fix check is lesson 5's opt-in; the research entry and
  the commit exist and the diff touches only the named site. When the critic raised a
  Critical other than the planted one, or missed the planted one, the lesson fixes the
  planted site only and reports the others as open, and lesson 5 warns before the re-gate
  opt-in that a real re-gate will likely block on an open Critical.
- **Scenario**: Lesson 4 edits a site the finding does not name. **Verify**: the lesson's
  check fails on the diff.
- **Scenario**: Lesson 5 on a first pass (not opted in). **Verify**: no dispatch; the
  preamble prints `Fix check missing` on the round-2 record written without a
  `fix_check:` line; `nx rdr set-status 001 accepted` refuses it; the consensus rule is
  taught in the output; the Check runs and `lesson_done: 5` is written.
- **Scenario**: Lesson 5 opted in. **Verify**: the opt-in is asked before any round-2
  record exists, and no fixture round-2 critique is written; exactly three dispatches,
  each under its own yes; a defect counts only when two raise it. With the second opt-in,
  the real re-gate is round 2 (its critique is titled `-r2`, not `-r3`) and the gate
  record names `001-fix-check-<blob>`; a BLOCKED round 2 is reported as the A5 case and
  no second fix round runs. With the first opt-in only, round 2 is the labelled fixture
  and its record names the real fix check. Every gate question in the real re-gate is shown to the learner
  and answered by the learner, never in the skill's arguments; a no to the assumption
  question falls to the fixture round 2 with no `created:` line; with a Critical left open
  by lesson 4, the warning and the recommendation to decline come before the second opt-in.
- **Scenario**: Lesson 6 on the fixture copy with the planning handoff declined and
  shown, not run. **Verify**: the output labels the copy and its records as fixtures; no
  planner dispatch, no `nx_plan_audit` or `nx_enrich_beads` call and no `bd` command in
  the transcript; the output prints the chain a yes would have run, marked as not run,
  with the real-repository pointer; the README row is checked for the file link before the flip, and `nx rdr set-status 002 accepted` succeeds and changes the file, the README
  and the T2 record; the copy's gate record is round 1 with no `prior:` chain, and no
  fix-check record exists for it.
- **Scenario**: Lesson 7 on the fixture copy. **Verify**: zero critic dispatches and no
  `bd` command in the transcript; the post-mortem offer is declined; the file's
  `status:` reads `abandoned` before cleanup.
- **Scenario**: T3 across the whole run. **Verify**: lesson 7 compares `nx collection
  list` with the baseline lesson 1a saved, and fails only on a collection that is new
  since the baseline; a count that moved on a collection the baseline already held does
  not fail it. On the free path there is no new collection. On the paid run a new one may
  come from a real critic run: it is reported, and cleanup does not remove it.
- **Scenario**: Cleanup order. **Verify**: the T2 deletes run before the directory is
  removed; the Check uses absolute paths; the lesson tells the learner that the
  session's directory is gone.
- **Scenario**: Lesson 3 or lesson 5 with a paid critic run. **Verify**: after the run
  the lesson lists project `<sandbox>` and writes a `created: memory <sandbox>/<title>`
  line for every title there before it reports the result; cleanup deletes those titles;
  `nx memory list --project <sandbox>` returns nothing afterwards. On the free path the
  project is empty throughout. The clean-account run also lists T2 (`nx memory list`)
  before the paid run and after it, and reports every entry the run added beyond the
  ledgered titles: the T2 bound covers the track's own steps and the `<sandbox>` listing,
  and a real critic may write elsewhere, which cleanup does not remove.
- **Scenario**: Cleanup with a `created:` line naming a project other than
  `<sandbox>_rdr` or `<sandbox>`. **Verify**: the line is reported and kept; nothing is
  deleted.
- **Scenario**: Cleanup with a `dir` line outside the temporary location. **Verify**:
  refused.
- **Scenario**: The two tracks' guards. **Verify**: under `/conexus:tutorial rdr`, a `dir`
  line with the prefix `tutorial-sandbox-` is refused and one with `rdr-tutorial-` is
  honoured; under `/conexus:tutorial` with no argument, the reverse.
- **Scenario**: The nexus tutorial after the change. **Verify**: `tests/test_tutorial_lessons.py`
  passes with its eight names unedited, and `TestSkillListingByteBudget` passes with the
  tutorial description 16 bytes longer.
- **Scenario**: A model turn that writes no prose after a check. **Verify**: the check's
  command output is on screen and the lesson's next step still runs.

## Validation

### Testing Strategy

1. **Scenario**: the clean-account run of lessons 1 to 7 on the free path.
   **Expected**: every check's command output is shown; cleanup, checked by absolute
   paths, leaves no records in `<sandbox>_rdr` or `<sandbox>` and no file in the
   temporary location with the prefix.
2. **Scenario**: the same run with one paid critic run under a yes.
   **Expected**: one critic run in the transcript, the verdict is computed from its
   critique, the note's `yes:` line records the yes, and the critic's Critical count is
   recorded (A6).
3. **Scenario**: the drift test and the three evals.
   **Expected**: all pass, with the non-vacuity floors met.

"Done" means scenario 1 passes on a clean account and scenario 2 passes once. Cost is
measured by counting critic runs in each transcript, not by estimate.

### Performance Expectations

No speed target. Cost is the only number that matters here. The figure in Technical
Design is an estimate, and the clean-account run replaces it with a measured count.

## Finalization Gate

> Complete each item with a written response before
> marking this RDR as **Accepted**. Written responses
> prevent rubber-stamping and produce a review record.

### Contradiction Check

Gate round 1 found contradictions
(T2 `nexus_rdr/263-gate-critique-2026-12-05-r1`). Criticals 1 to 3 are fixed by the
commit that carries this text: lesson 1 is split in two around a session restart, lessons
6 and 7 run on a labelled fixture copy because accept refuses the learner's own
re-gated record, and lesson 7 runs the Abandoned close flow. Significants 3 to 6 are fixed
in the same commit. Significant 1 (how the track reuses RDR-262) and Significant 2 (the
planted defect) are fixed in the second fix round, on Sam's rulings of 2026-12-05 about
11:05 PST (Decisions 9 and 10; 263-research-30 and -31). One tension remains by
design: the RDR skills write into the repository the session started in, so the learner
restarts the session in the practice repository between lessons 1a and 1b, and lesson 1b
checks it.

### Assumption Verification

A2 and A4 are verified and A1 is verified in part (see Critical Assumptions). A3 is
documented only on RDR-262's lessons, A5 is assumed until a live run, and A6 is verified by the
clean-account run's paid critic (see Prerequisites). No step of
the Implementation Plan checks A5, and A3 is an unchecked Prerequisite. The Minimum Viable
Validation's paid run is one critic run, at lesson 3, so it does not reach a real
re-gate and does not test A5 [263-research-26]. A5 matters only on lesson 5's opt-in
path, where the real re-gate is round 2 because the opt-in is asked first; a BLOCKED real
round 2 is the accepted risk and not a failure of the lesson (Sam's ruling, T2
`nexus/sam-ruling-rdr263-a5-no-second-fix-round-2026-12-06`). It does test A6: it recorded the critic's
Critical count on the toy draft, 2 [263-research-31].

#### API Verification

| API Call | Library | Verification |
| --- | --- | --- |
| `nx rdr preamble <name>` (subcommands) | nexus | Source Search (`commands/rdr.py`), Spike (`--help`) |
| `research_add` procedure | nexus | Source Search (`research_add.lua:52-70`), Spike (built record, no write) |
| `memory_put` without `ttl` | nexus MCP | Docs Only (skill text) |
| `nx rdr set-status` | nexus | Docs Only (skill text) |
| `bd list` in a repository with no beads database | beads | Spike: prints `Error: no beads database found` [263-research-21]. No lesson runs it (263-research-20, -29); the one `bd list` a lesson can reach is the rdr-create preamble's, which tolerates a failure. |

### Scope Verification

The Minimum Viable Validation is in scope for the implementation: it is Phase 2
Activation Step 1, and it is not deferred. The proof is the clean-account run
recorded in T2, with each check's output.

### Cross-Cutting Concerns

- **Versioning**: The track ships in the next conexus release. The skill's `SKILL.md`
  has no version of its own.
- **Build tool compatibility**: N/A. Markdown and a Python test.
- **Licensing**: N/A. No new dependency.
- **Deployment model**: Plugin text, shipped with conexus. The practice repository is
  temporary and local.
- **IDE compatibility**: N/A.
- **Incremental adoption**: The track is optional and reached by a link or by
  `/conexus:tutorial rdr`. A user who never passes `rdr` sees only the description clause,
  the activation line and the lesson 7 link (Relationship to Prior RDRs), and the nexus
  tutorial's pick, note project and guards act on them as before.
- **Secret/credential lifecycle**: N/A. The track reads no keys. Local-default mode
  is the only mode the free path needs.
- **Memory management**: N/A. The fixture is a few kilobytes.

### Proportionality

The draft is smaller than RDR-262 (2021 lines), and the design section defers
everything RDR-262 already settles. Two sections could be trimmed before locking: the
Briefly Rejected list (one of its entries repeats RDR-262) and the Performance
Expectations section, which says only that cost is the number that matters.

## References

- `docs/rdr/rdr-262-a-tutorial-that-teaches-nexus-by-doing.md` (accepted 2026-12-03),
  at `:181`, `:197` (D1), `:581` and `:641` (RDR authoring belongs to the course and the
  website), `:820-837`, `:926-1076`, `:1077-1088`, `:1175-1237`,
  `:1238-1246`.
- `conexus/skills/rdr-gate-checklist/SKILL.md` (`:62-105`, `:145`, `:152-213`,
  `:225-254`, `:260-261`, `:329`, `:336`).
- `conexus/skills/rdr-fix-checklist/SKILL.md` (`:34-35`, `:53`).
- `conexus/skills/rdr-accept-checklist/SKILL.md` (`:51`, `:55-59`, `:62-78`, `:65`, `:82-85`).
- `conexus/skills/tutorial/SKILL.md` (`:3`, `:13-14`, `:16-20`, `:31`, `:34`, `:49`, `:72`,
  `:85`, `:88`, `:92`, `:100`, `:104`, `:108-116`), `conexus/registry.yaml` (`:244`, `:252`,
  `:271`, `:281`, `:291`, `:372-378`), `tests/test_plugin_structure.py` (`:546`, `:564`,
  `:576-590`) and `tests/test_tutorial_lessons.py` (`:49`, `:259`, `:271-273`).
- `conexus/skills/rdr-close/SKILL.md` (`:42-100`, `:123-145`, `:190-194`, `:254-262`).
- `conexus/skills/rdr-create/SKILL.md` (`:27-46`, `:48-54`, `:64-121`, `:115-119`).
- `conexus/skills/rdr-research/SKILL.md` (`:36-53`, `:44-45`).
- `conexus/agents/substantive-critic.md:5`, `conexus/agents/strategic-planner.md:5`.
- `src/nexus/commands/rdr.py` (`:61-99`, `:103-110`, `:1020-1043`, `:1756-1779`).
- `src/nexus/procedures/research_add.lua` (`:52-70`).
- `conexus/evals/README.md` (`:100-102`, `:172-196`).
- T2 `nexus/rdr262-hand-run-2026-12-04` (rounds 1 to 6).
- T2 `nexus/sam-ruling-rdr263-design-2026-12-05` (Sam's four design answers, Decisions 1
  to 4).
- T2 `nexus/sam-ruling-rdr263-design-r2-2026-12-05` (Sam's three rulings of 2026-12-05 at
  about 11:05 PST, Decisions 8 to 10).
- T2 `nexus/sam-ruling-rdr263-gate-r1-fixes-2026-12-05` (Sam's rulings after gate round 1).
- T2 `nexus_rdr/263-gate-critique-2026-12-05-r1` (gate round 1).
- T2 `nexus_rdr/263-research-1` to `-35`. Records 1-12, 13-17 and 18-35 were written by hand
  with `memory_put`, on Sam's go of 2026-12-05, because the `research_add` helper took the
  project (`ah_rdr`) from the session's start directory, not this repository.
- Not read: RDR-001 and RDR-024 (see Relationship to Prior RDRs).

## Decisions (Sam, 2026-12-05)

Recorded in T2 `nexus/sam-ruling-rdr263-design-2026-12-05`:

1. First pass pays for the gate critic only, behind its own yes. The fix check and the
   re-gate use the free path.
2. The fix check is taught: the refusal (`Fix check missing`) and the three-critic
   consensus rule. It runs only if the learner opts in, and lessons 6 and 7 do not depend
   on it (Decision 5).
3. A separate track, not lesson 9, because the learners differ: RDR authoring is for
   people who design changes.
4. Names: the progress note stays in T2 project `rdr-tutorial`. The command name
   `/conexus:rdr-tutorial` is superseded by `/conexus:tutorial rdr` (Decision 9).

Recorded in T2 `nexus/sam-ruling-rdr263-gate-r1-fixes-2026-12-05`, after gate round 1:

5. Lesson 5 shows accept's refusal of the learner's re-gated record, which has no fix
   check. Lessons 6 and 7 run on a labelled fixture copy (RDR 002) whose gate record is
   a round-1 PASSED record from a labelled fixture verdict. It has no `prior:` chain, so
   accept needs no fix check, lesson 6 runs a real accept, and no fixture fix-check
   record exists anywhere (amended ruling; [263-research-27]).
6. Lesson 7 runs the Abandoned close flow: no critic dispatch, no bead gate, and an
   optional post-mortem that the track declines.
7. Lesson 1 is split into 1a and 1b around a restart of the session. This needed no
   ruling. The pick rule for this track (on resume the first lesson id in the order 1a,
   1b, 2 to 7 with no `lesson_done:` line, and within a run, after a skip, the first id
   after the skipped one with none) replaces RDR-262's numbering and keeps its skip rule.

Recorded in T2 `nexus/sam-ruling-rdr263-design-r2-2026-12-05` (Sam, 2026-12-05 about
11:05 PST, "agree with all three, go ahead"):

8. Planning handoff: the sandbox skips it. Lesson 6 stops after accept and shows the
   planning command it would have run, plus a pointer to how planning works in a real
   repository. No `bd` dependency and no `bd init` [263-research-29].
9. Reuse: a track argument on the existing `/conexus:tutorial` (`/conexus:tutorial rdr`),
   with the lessons in their own files under `conexus/skills/tutorial/rdr/`. One lesson
   loop, one set of guards and one cleanup, and no new skill listing entry. This changes
   the RDR-262 tutorial skill; the changes are recorded in the Relationship section and
   not in a new RDR. Lessons call the real `/conexus:rdr-*` commands. The exception is the
   gate: the free path runs the preamble (Layers 1 and 2) and reads the shipped fixture
   critique, and only the paid path runs `/conexus:rdr-gate` [263-research-30].
10. Planted defect: an internal contradiction between two sections of the toy draft (a
    limit stated one way in the Technical Design and another in the Implementation Plan),
    on a fact lesson 2's spike never touches. The draft ships as a fixture alongside its
    critique. A paid lesson-3 run passes on "at least one Critical", not on the critic
    naming the specific defect [263-research-31].

## Revision History

- 2026-12-05: drafted; Sam's four design answers folded in (T2 `nexus/sam-ruling-rdr263-design-2026-12-05`).
- 2026-12-05: research verify pass (Sam, `/conexus:rdr-research verify 263`): A2 and A4 verified by spike, A1 verified in part, A3 documented, A5 assumed; 263-research-7, -8 and -10 verified; records 13-17 added. No gate round yet.
- 2026-12-05: gate round 1 BLOCKED; fixed Criticals 1-3 (author's rulings T2 nexus/sam-ruling-rdr263-gate-r1-fixes-2026-12-05) and Significants 3-6; research 263-research-18 to -27 (fixture amended to a round-1 PASSED gate, no fixture fix check).
- 2026-12-05: fix check 263-fix-check-227b16ac93ef FAILED (1 BLOCKS-PLANNING); fixed the lesson pick rule, lesson 3's gate-record write, the T3 decline and lesson 5's fix_check: wording; research 263-research-28.
- 2026-12-05: second fix check 263-fix-check-af355391fd94 PASSED (0 counted BLOCKS-PLANNING, 3 counted DISCOVER rows). Sam's three design rulings (T2 `nexus/sam-ruling-rdr263-design-r2-2026-12-05`, about 11:05 PST) folded in: lesson 6 shows the planning handoff and runs no `bd` (Decision 8, 263-research-29, which also corrects 263-research-3 on accept's mandatory rule); the track is `/conexus:tutorial rdr`, a track argument on the RDR-262 skill, with the skill changes listed under Relationship and the lessons calling the `/conexus:rdr-*` commands except the gate's free path (Decision 9, 263-research-30, closes gate r1 Significant 1); the planted defect is a contradiction between two draft sections and the paid lesson-3 check is one Critical, with A6 listed (Decision 10, 263-research-31, closes gate r1 Significant 2).
- 2026-12-05: closed the three counted DISCOVER rows: the within-run skip half of the pick rule (263-research-32), lesson 1b's `reset` route to a new sandbox name (263-research-33), the paid critic's T2 rows under project `<sandbox>` in the bound, the ledger and the cleanup Checks (263-research-34); fixed the Gap 2 wording and the Day 2 temporary-repository row (263-research-35).
- 2026-12-05: Gate round 1 — BLOCKED (3 Critical, 6 Significant, 3 ship-blocker(s)); blob `2c6495a33495`; critique `nexus_rdr/263-gate-critique-2026-12-05-r1`.
- 2026-12-05: Gate round 2 — PASSED (0 Critical, 10 Significant, 0 ship-blocker(s)); blob `c9a031926d63`; critique `nexus_rdr/263-gate-critique-2026-12-05-r2`.
- 2026-12-06: wording to reviewed code (grant 3): bead nexus-c3y18.15.8 review rounds.
- 2026-12-06: wording to the reviewed lessons (grant 3, bead nexus-c3y18.15.10): 1a copies the programs and takes the T3 baseline, 1b's fixed answers and two-name check, lesson 2's steps 1 and 2 and verbatim lines, lesson 3's retry and acknowledged-assumption yes, lesson 4's steps 1 to 4 and `commits:`, lesson 5's consent order and failure stop, lesson 6's staged flip, lesson 7's stop rule and T3 comparison. The A5 risk mitigation changed from a second fix round as an explicit step to no second fix round in lesson 5, on Sam's ruling (T2 `nexus/sam-ruling-rdr263-a5-no-second-fix-round-2026-12-06`).
- 2026-12-06: wording to the reviewed implementation (grant 3, bead nexus-c3y18.15.11): RDR-262's RDR-authoring boundary cited at `:181`, `:581` and `:641`, and a Relationship row for the live course; lesson 1a's copy and 1b's commit of `greet` and `vendor/split_lines`; the fixture copy's `reviewed-by: self` and lesson 7's diff-filter output; the T2 bound, the T3 check and the one read-only `bd list`; A5, the Risk row and the cost text for lesson 5's opt-in first, with a real re-gate as round 2; the progress-note fallback and `<sandbox>`; the rdr-close body-change check (bead nexus-8qmom); the four drift-test files and the fixture checks; Test Plan scenarios for lesson 4, the paid-then-free retry, the fallback and the T3 and T2 comparisons; the link step, the RDR-262 eval re-run and the website link after the release. A6 stays unticked until the clean-account run.
- 2026-12-07: wording to the reviewed lessons (grant 3, bead nexus-c3y18.15.4): the learner answers the assumption question and the T3 copy is a skipped skill step, lesson 4's planted-Critical rule (by content, a missed one still fixed, no other Critical fixed), lesson 5's open-Critical warning, and lesson 6's row check before the flip with the by-hand recovery.
- 2026-12-08: wording to the reviewed code (grant 3, bead nexus-c3y18.15.11): the `lessons/` clause removed from the Relationship list; A6 ticked and marked Verified with the clean-account runs' result (the paid critic raised two Criticals, one the planted contradiction; the free path passed on the published 8.7.0 install, 8 of 8); Assumption Verification and the A6 Risk row to match.
