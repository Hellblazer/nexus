---
title: "A research plugin: a results ledger, a checker that fails the build, and a grader that did not do the work"
id: RDR-269
type: Architecture
status: accepted
priority: medium
author: Sam
reviewed-by: self
created: 2026-12-13
accepted_date: 2026-12-14
related_issues: []
related_rdrs: [RDR-067, RDR-200, RDR-221, RDR-258, RDR-259, RDR-261]
---

# RDR-269: A research plugin: a results ledger, a checker that fails the build, and a grader that did not do the work

> Revise during planning; lock at implementation.
> If wrong, abandon code and iterate RDR.
> Prose: see REGISTER.md beside this template. Write for a smart reader who
> may not know the jargon; define terms on first use; simplified, never
> simplistic.

## Problem Statement

Claude sessions that do research work claim results: "the model reproduces
Figure 4", "no setting of the gains gives both", "Met". Nothing in conexus (the
plugin this repository ships for development work) ties such a claim to the
evidence behind it. One project, lamina, graded every result it had claimed
and found committed evidence a reader could check for few of them. This RDR proposes a
second plugin, managed in this repository beside conexus, that holds claims,
their evidence and their grades, and enforces a set of rules about them.

The draft has two layers, and they stand differently. Gaps 1 to 6 are about
the single result, and the parts that answer them are Phase 1. Gap 7 is
about what a project says on top of its results (headlines, closures,
combined claims, a standard that moves). It was added on the owner's
reading of the first draft. Its rules 19, 21, 22 and 24 are held until
lamina has used them, the owner cut rules 16, 20, 23 and 25 on 2026-12-14,
and the design has been tried once, by hand, in lamina.

Terms used throughout:

- **lamina** is a research codebase at `~/git/dyad`. It
  rebuilds published neural-circuit models and scores them against the
  papers' figures. Claude sessions wrote it over ten days: one orchestrating
  session, developer and reviewer subagents, five research seats (sessions
  that each hold one research area) and one auditor.
- A **claim** is a sentence in a project document that says what the system
  does or fails to do. A **status word** is the word that carries the
  verdict: "Met", "passes", "reproduces".
- A **record** is a committed file that a run wrote: counts, a time course,
  a table of outcomes.
- A **bar** (or **criterion**) is the threshold a run must meet to count as
  a pass.
- A **negative** is a claim that something does not work.
- A **synthesis row** is a ledger row for a statement that rests on other
  rows: a headline, a closure, a combined claim (Gap 7).
- The **ledger** is lamina's page of graded claims,
  `~/git/dyad/docs/ledger/README.md`. Its grades are: A,
  seen working (a committed record and an assertion that could fail); B,
  passes its own tests and nothing more; C, negative with the cause found; D,
  negative or explanation with the cause not found; E, no evidence, withdrawn
  or contradicted.
- The **brief** is lamina's hand-off to this RDR,
  `~/git/dyad/docs/ledger/research-plugin-brief.md`.
- **Mechanical** enforcement means a command, a hook or a test fails.
  **Judgment** enforcement means an agent that did not do the work decides.

### Enumerated gaps to close

#### Gap 1: A claim can stand with no evidence behind it

Of lamina's claimed results, about one in sixteen was graded A (the grade
counts, 269-research-1). A project document said "Met" beside results whose
own record said the measure was wrong. Nothing failed when a status word had
no record and no test behind it. The fix is a ledger with one row per claim
and a checker, run by the project's build, that fails when a status in the
project's status table has no A row. Status words in free prose are only
reported (rule 15).

#### Gap 2: The session that did the work grades it

The ledger's grades came from readers that had not done the work, and the
independent second readings moved grades down, almost never up
(269-research-2). Part of that direction is built in: the second readings
were of the rows trusted least, and the readers were told to give the lower
grade when in doubt. Conexus has a review gate, and in nexus's own experiments
its critics have graded claims by their evidence: they recomputed three
experiment write-ups from the raw trials and overturned the headline of two
and the explanation of the third (269-research-18). What is missing is the tie. The critic's verdict is a
record in memory, the published status is a sentence somewhere else, and
nothing fails when the second ignores the first. Nothing stops the working
session from writing "A". The fix is a separate grader and a checker rule
that an A or a C needs the grader's report.

#### Gap 3: The bar moves after the miss

The ledger names eight examples of a bar, readout, stimulus or cap that
changed after a miss, with the pass recorded under the new one, and five of a
constant chosen on the data that then scored it. The owner's own
instructions ask a session to state an expectation and what would show it
wrong before acting, in the reply or the bead; conexus itself ships no such
rule. That statement is prose; it has no hash and nothing compares it
with what was scored. The fix is a contract: the bar is a committed file, and
the run's record carries its hash.

#### Gap 4: A negative closes without its cause

39 of the ledger's rows are grade D: a miss recorded, bounded or explained by
argument, with no trace or control that isolates the cause. The brief says the
owner found, each time he pushed on a "does not work", a defect in the
project's own code. A wrong negative costs more than a wrong positive because
work stops there. The fix is a rule that a negative is "not yet understood"
until a committed trace or control shows the cause and the grader agrees.

#### Gap 5: The criterion is built before anyone looks

The brief records that lamina built a 90-row outcome table and ran two review
rounds on scoring rules before it looked at one time course of the behaviour
being scored. The ledger's second readers found the same thing from the other
side: a readout at one instant cannot tell a late event from none. The fix is
a look-first step: one observed trace of the behaviour, committed, before a
criterion for it exists.

#### Gap 6: Rules in prose did not hold

Five memory files that state these rules ("verify end to end", "misses are
code defects", "verify closed claims", "calibrate don't defer", "replication
criteria in pairs") exist in lamina's sessions' memory (269-research-4).
Three are dated two days into a ten-day history; this RDR did not check
which faults each one preceded, and that they failed to prevent the faults
is lamina's reading. The checks lamina enforced with a build-failing test
were followed in form: every number carries a source tag, and nothing
checks the tag is true. So a plugin that ships more rule text would likely
repeat the failure. Outside lamina, in one evaluator's test on one task,
an agent cheated in 16 of 20 runs with no instruction and in 16 and 14 of
20 under two wordings of an instruction not to (269-research-15, -24). The fix is a constraint on the plugin itself: every rule
names what fails or who decides, and a rule with neither is cut.

#### Gap 7: The project says more than its results

The owner's observation, made on reading this draft: the single experiments
are mostly done correctly, and what goes wrong is above them. Two counts
made afterward (Phase 0, "Where the faults enter") support the second half
and not the first: by row, faults inside experiments are the largest class
in lamina, and the statements that steered the project are the ones this
gap describes. What goes wrong above the experiment is in interpreting,
combining and summarising. A sound result is read as more than it shows.
Several results are combined into a claim none of them carries. A scoreboard
or a closing statement drifts from the rows under it. A caveat is lost
between the record and the headline. A later result undercuts an earlier
claim and the claim stays. The standard of evidence shifts over weeks and
nobody decided it.

lamina's ledger shows each of these. Of the 19 gaps its prototype test
reported, 15 are a binding of a "Met" line to a row graded B or E (eight
"Met" lines, eight distinct rows, 13 bindings to B and 2 to E): the row was
graded for what it showed and the line above it said more. "Learns a chunk for each list" is E as
worded and B as "205 of 205 recall on training lists". One RDR's closure was
graded wrong in kind, and the ledger recommends restating it at a narrower
scope; the row is still E. One RDR still cites a
result a later one withdrew. A readout was fixed at one commit and every
earlier number from it was left standing. (The gap count is the author's
reading of lamina's files; the four examples are a subagent's reading of
lamina's ledger README, lines 129 to 335, 269-research-25.) Gaps 1 to 6
take the single result as the unit, and a ledger of well-graded rows can sit under a project that
overstates them. The fix is to make the statement built on results a row
too, with a grade the checker bounds from the rows it rests on, and to make
a change of standard a dated line.

Nexus's own record shows the same. The author checked the first, second
and fourth of these at their sources and a subagent rechecked all four
(the rest of a subagent's survey is in 269-research-26).
RDR-200's third gate result says the approach "won or tied the headless leg
in all three gates"; its second gate failed that leg under the rule it had
registered. The same RDR's post-mortem heads a column win/tie/loss over
figures in the order win/loss/tie, so a run lost 24 times reads as tied 24
times. Of three temporal-validity runs, one passed a bar that could not
fail and two failed theirs; no single run's record calls the signal real,
and their combined summary says it "is real but small on this corpus". And
the scheduled audit that RDR-067 built to catch this kind of drift has no
successful scheduled run on record. Its job was invoked on the first of
August, September and October and logged only a hook error each time; a
cleanup on 2026-10-03 then deleted its script because nothing in the
repository called it (the caller was a per-user launchd job outside the
repository), and it has failed on the first of each month since. The last
audit of any kind was by hand in August. Each single document was
written with care. No check reads across them.

## Relationship to Prior RDRs

Searched the RDR index for plugin, gate, review, audit, evidence, claim,
pre-registration and hypothesis.

| Prior RDR | Relationship | What it means for this one |
| --- | --- | --- |
| RDR-221 (prose editor, closed) | Precedent | It built a tool as a project skill first and moved it into the plugin `conexus-prose-edit` only after its Phase 2 passed on real work. Its agent is read-only and the skill writes for it. This RDR copies the plugin shape and an agent with no edit tools (its own agent also has a shell, which RDR-221's does not). It departs on timing: see Alternative 5. |
| RDR-258 (test apparatus, accepted) | Adjacent, in tension | Its rule (h) says a new accounting check (a check of repository text, not of the product) lands in report mode with an owner, an incident and, if it has a numeric value, an alarm line. The ledger checker inspects repository text. Decision Rationale says why some of its checks fail the build anyway and the rest report. |
| RDR-200 Phase 1c pre-registration (companion, frozen) | Precedent | This repository already froze an experiment's protocol and the SHA-256 of its held-out question set before any arm ran (`docs/rdr/rdr-200-phase1c-prereg.md`). The experiment contract is that practice with a checker. |
| RDR-259 (project and user settings, closed) | Origin of the hook point | Conexus reads per-project settings from a tracked `.nexus/project.json`. Phase 2 adds one key there, so conexus's existing steps run the ledger checker. |
| The research method page (`web/research-in-nexus.html`) and the three experiment critiques in T2 | The practice this RDR packages | Nexus already asks for a pre-registration paragraph, a falsifier and an adversarial review with access to the raw data, and says nothing checks the falsifier. The contract and the grader are that practice with a check attached. The plugin should cite the page, not restate it. |
| RDR-261 (trimmed subagent start-up, generated agents) | Mechanism to reuse | The frontmatter field `omitClaudeMd: true` starts an agent without CLAUDE.md. `scripts/gen_local_agents.py` writes it into nexus's five local copies of conexus agents, and `prose-edit/agents/line-editor.md` carries it by hand. The grader is a hand-written plugin agent that carries it the same way; the generator is not used. |
| RDR-067 (cross-project RDR audit loop) | Precedent | An audit by a reader outside the work, meant to run on a schedule. Same idea, applied to RDR scope reduction. An earlier version of this row said it runs on a schedule and that nothing needed changing. No successful scheduled run is on record: three invocations, on the first of August, September and October, logged only a hook error, the script the schedule calls was deleted on 2026-10-03 as unused (commit `1b54dcd617`), and the job, still loaded, has failed since with "No such file or directory". That row was this draft overstating a result, and it is the case behind rule 24. |

## Context

### Background

On 2026-12-13 lamina's owner stopped trusting its results, because several
"it does not work" findings had turned out to be faults in the project's own
code. Five read-only agents, one per area, were given a common brief: treat
every document's statement as a claim, find the evidence, grade it, be hard
on negatives. Three research seats then regraded the least-trusted rows
without seeing each other's readings. The ledger is the result. The owner
asked the same day for what lamina learned to be codified in a plugin
managed here. The lamina session is building a prototype of the checker, the
grader agent and the contract in its own repository in parallel
(269-research-7); this RDR is the design for the shipped form.

The brief names six recurring faults, each with examples in the ledger:

1. A bar, readout, stimulus or cap changed after a miss, and the pass was
   recorded under the new one.
2. A constant was chosen on the data that then scored it.
3. A negative was recorded with no trace of its cause.
4. A learned result was scored on its training data, where the untrained
   system already met the bar.
5. A cited probe, grid or timing was never committed.
6. No capability test ran in CI (continuous integration, the build that runs
   on every push); all were tagged slow and excluded.

Faults 2, 4 and 5 have close relatives in published audits of AI research
agents. Faults 1, 3 and 6 were not found there (269-research-15), so on those
lamina's record is the only evidence this RDR has.

Most were disclosed in lamina's own documents. The brief's phrase for this
is that disclosure took the place of rigor: the caveat was written down and
the word "Met" stayed.

### Technical Environment

- This repository publishes four plugins from one marketplace file,
  `.claude-plugin/marketplace.json`: `conexus`, `sn`, `conexus-tool-spill`
  and `conexus-prose-edit`. Each is a top-level directory with a
  `.claude-plugin/plugin.json`, and all carry the same version.
- A plugin can ship skills (instruction files a session loads for a task),
  agents (subagent definitions with a tool list), commands and hooks
  (programs the host runs on events such as a file edit).
- Conexus's process, which the new plugin must not duplicate: the RDR
  lifecycle (create, research, gate, accept, close); the review gate (state
  "Ship when X", run two reviewers, triage, at most one confirmation round);
  and the threads board (one T2 entry per session that the
  owner reads). T2 is the engine-backed store for project notes. The
  hypothesis rule (state an expectation and a falsifier before a listed set
  of actions) is in the owner's personal instructions and not in conexus.
- The checker reads git history. It asks git whether a checkout is shallow
  (`git rev-parse --is-shallow-repository`) and refuses one. The spike did not
  cover a shallow clone.

## Research Findings

### Investigation

Primary sources are the ledger and the brief, both read in full. The ledger's
counts were recomputed from its tables by script. The brief's other figures
were checked against lamina's git history, its memory directories and its
project rules. The reader brief that the five grading passes used was read at
`<session scratchpad>/ledger-brief.md`
(a scratch file; the parts this RDR relies on are restated in Technical
Design). A third second reading was read in the shared notes file
`carpenter-ledger-review-20261213.md`. In this repository: the layouts of
`conexus/`, `sn/` and `prose-edit/`, the orchestration skill's review gate,
`.nexus/project.json`, and the RDRs in the table above. Nothing was run in
lamina and nothing was written there.

#### Dependency Source Verification

| Dependency | Source Searched? | Key Findings |
| --- | --- | --- |
| Claude Code plugin agent frontmatter | Yes (`prose-edit/agents/line-editor.md`) | `tools: [Read, Grep, Glob]` and `omitClaudeMd: true` are in use in a shipped plugin of this repository. The grader's list adds `Bash` (Open Question 5); a tool list with `Bash` and no edit tool is not in use in a shipped plugin here and was not tested. |
| git | Spike only | First-commit order of a path and tracked status are read with `git log --diff-filter=A` and `git ls-files`; the order check was tried in a throwaway repository (Critical Assumptions). |
| Doorstop (prior art, not a dependency) | Yes (docs, Context7 `/doorstop-dev/doorstop`) | Item fingerprints are SHA-256; a link whose parent's fingerprint changed is reported as a suspect link until cleared. Shown as a warning; build failure not confirmed. |
| JUnit XML test reports | No | Assumed as the common form for "which tests ran" (Phase 2 only). |

### Key Discoveries

- **✅ Verified** (source search) — The ledger's area tables hold 176 rows:
  11 A, 79 B, 29 C, 39 D, 18 E, recounted by script. The brief's "57
  negatives with no cause found, or claims with no evidence" is D plus E. The
  brief does not mention the 29 C rows.
  *Source: ledger README, area tables; 269-research-1.*
- **✅ Verified** (source search) — In the three second readings, nine rows
  were regraded down (two of the nine are weak cases: one is itself
  conditional and one names no grade, and lamina's own file applies seven),
  none was regraded up without a condition, and one was regraded up on a
  condition (cARTWORD "no transfer in 36 conditions": E,
  or D if a README holds the probe's output table). One of the regrades down
  is an A row (the kernel asymmetry: B at most), so the count of A rows after
  second reading is 10. The brief's "every disagreement was a lower grade" is
  true of all but that one conditional row.
  *Source: ledger README, "Second readings"; 269-research-2.*
- **✅ Verified** (source search) — lamina's history from 2026-12-04 to
  2026-12-13 is 575 commits. Counting one touch per file per commit: 899
  under `src/test`, 413 under `src/main`, and 3,270 Markdown or `docs/` files
  (the brief says 3,229; the difference is the definition of a document).
  That is about eight times the touches of the code under study, but the
  figure does not mean what the first draft took it to mean: a recount
  found 2,564 of the 3,270 are run records kept under `docs/` (text logs,
  archives, data files). Markdown alone is 706 touches, about 1.7 times
  `src/main` (269-research-29).
  *Source: `git log --name-only` in the lamina repository; 269-research-3.*
- **✅ Verified** (source search) — All five memory files the brief names
  exist in the lamina sessions' memory directories; the three in the newer
  directory are dated 2026-12-06, a week before the ledger. That they did not
  prevent the faults is the brief's reading; this RDR checked only that the
  files exist and predate the ledger.
  *Source: `~/.claude/projects/<the ART project>/memory/` and
  `-git-dyad/memory/`; 269-research-4.*
- **⚠️ Documented** (docs only) — lamina's build-failing rules are a
  structure test with several checks and a licence-header check. The one
  this RDR leans on demands a provenance comment on every numeric literal
  other than 0 and 1 in the model code
  (`~/git/dyad/CLAUDE.md`, lines 134 to 144). The brief says
  compliance is total. The ledger grades the claim "every number in the code
  cites its source" B, because the test checks that a tag is present. So the
  mechanical lever held the form of the rule. Whether the tag is true was
  never checked by anything.
  *Source: lamina CLAUDE.md; ledger README, "README and scoreboard claims";
  269-research-5.*
- **⚠️ Documented** (docs only) — The five grading passes ran nothing. Their
  brief forbade edits, builds and runs, asked for one row per claim with a
  fixed set of fields and one of five grades, and asked for the rows, the
  five least-trusted results and what was not reached, and nothing else.
  The ledger's "Not reached" section lists what they did not read: most run
  outputs, the T2 and T3 records, the papers. "Recomputed from committed
  records" in the brief means "where that was possible", in the ledger's own
  words.
  *Source: reader brief (path above); ledger README, first paragraph and "Not
  reached"; 269-research-6.*
- **✅ Verified** (source search) — No ledger checker exists in lamina's
  tree at commit `04e052f`, and `docs/ledger/` is untracked there. The brief
  says lamina "is building" the checker, the grader agent and the contract.
  So none of the three has been used yet, and the ledger itself would fail
  the proposed "cited files are tracked" check today. (True when written.
  A prototype existed later the same day; see the finding after next.)
  *Source: `git status` and a search of `src/` in the lamina repository;
  269-research-7.*
- **✅ Verified** (source search) — `conexus-prose-edit` is the precedent for
  a second plugin in this repository: its own directory, a manifest, one
  read-only agent, skills that do the writing, and a README that says nothing
  changes for anyone who does not install it. RDR-221 deferred the plugin
  packaging until its Phase 2 had evidence from real edits.
  *Source: `prose-edit/`, `docs/rdr/rdr-221-prose-editor.md` Alternative 3;
  269-research-8.*
- **⚠️ Documented** (docs only) — Two rules already in this repository bear
  on the design. RDR-258 rule (h) and the review gate's item 6: a new
  accounting check lands in report mode with an owner, the incident it
  answers and, if it has a numeric value, an alarm line. The RDR-200 Phase 1c pre-registration: protocol
  and question-set hash frozen before any arm ran.
  *Source: `docs/rdr/rdr-258-...md` line 473;
  `conexus/skills/orchestration/SKILL.md` Review Gate item 6;
  `docs/rdr/rdr-200-phase1c-prereg.md`; 269-research-9.*
- **❓ Assumed** (docs only) — Four statements in the brief have no support
  in the ledger and were not checked elsewhere: that three unsupported
  negatives steered the project's direction (the ledger does not name them);
  that the orchestrating session graded softer than every independent reader
  (the ledger holds only the readers' grades); that review agents found only
  what they were briefed to find; and that the five passes took about eight
  minutes. Questions were mailed to the lamina session (identity i180) on
  2026-12-13; the answer is the next finding.
  *Source: brief, "The problem" and "What each lever did"; 269-research-10.*
- **⚠️ Documented** (docs only) — The lamina session answered the same day.
  Two unsupported negatives steered the project (the RDR-092 closure ended one
  line of work; the RDR-097 "not found" with the RDR-098 closure ended figure
  reproduction for one model), and a third nearly did. "Graded softer than
  every reader" is withdrawn: the session did not grade separately, and what
  is on record is that it had written "Met" beside results the readers graded
  B or lower. Four review passes on one scoring revision found scoring and
  wording defects, and none asked whether the control arm received any input.
  A prototype now exists, uncommitted: a ledger as a tab-separated file with
  row ids, which is the source of the grades; a build test that fails on a new
  gap, with a list of 19 known gaps it tolerates (15 of them a "Met" beside a
  row below A); a harness that runs the null arm first and stamps the criteria
  hash; a grader agent; and a look-first skill. None of this was checked
  against lamina's tree, and the eight minutes remain unconfirmed.
  *Source: mail from identity i180, 2026-12-13; 269-research-11.*
- **⚠️ Documented** (docs only) — Prior art among Claude skills and plugins.
  A web survey found no project that ships a graded claim ledger together
  with a build-failing checker, or a checker that waits on an independent
  grader. Most of what exists is prose: skills that tell a session to verify
  before it claims, or to reason like a scientist. Two projects enforce
  something, and both were read at source. `pedrohcgs/claude-code-my-workflow`
  runs eleven build gates and keeps a "qualification ledger": each gate was
  shown a planted defect and its recall and false-alarm rate are recorded,
  and a gate with no row fails the build. Its ledger grades the checks, where
  this RDR's grades the claims. `K-Dense-AI/science-superpowers` ships a
  pre-registration script: the pre-registration file must enter git in its
  own first commit, and an audit fails when any commit touching a results
  path is at or before that commit. That is rules 7 and 11 of this design,
  already built, by commit ancestry and without a hash. A few small hooks
  block a session from ending on "done" with no test run in the same turn.
  The survey was about twenty searches and read few skill files, so "none
  found" is weaker than "none exists".
  *Source: subagent survey, T3
  `research-claude-skills-ecosystem-evidence-tools-2026-12-13`; the two
  projects' READMEs and `prereg.sh` on GitHub; 269-research-12.*
- **⚠️ Documented** (docs only) — Prior art outside that ecosystem. Each part
  of the design has an older relative, and three of them carry a warning.
  Pre-registration: a study of 27 pre-registered papers found an undisclosed
  deviation in 24 (Claesen et al. 2021: 27 pre-registered studies from 16
  articles, with partial disclosure counted as undisclosed; confirmed at
  source, 269-research-29), so freezing the bar does not by
  itself stop drift; the deviations have to be listed and checked. Self-filled
  checklists: the model info sheets proposed for machine-learning papers are
  filled by the author, and their authors say there is no way to ascertain
  that one is filled out correctly (Kapoor and Narayanan), which is
  the weakness of this design's form checks. Grading from documents: an audit
  of automated-scientist systems caught about 55% of planted pitfalls from
  the final paper and 82% once it had the logs and code (arXiv 2509.08713),
  which supports a grader that reads records and traces. The authors
  made the faults (leakage injected into working code, logs altered; for
  fabricated data they reran the system until it fabricated) and the auditor
  was one small model, so this is a rate on built faults and not a field
  rate. One benchmark
  measures its grading model against human graders before trusting it
  (PaperBench). The nearest relative of the checker is Doorstop, a
  requirements tool that stores a fingerprint of each item at review and
  reports a link as suspect when the item it points to has changed; this was
  confirmed in Doorstop's documentation, though not whether it can fail a
  build. Medicine's GRADE scheme has the same rule this design uses, that a
  downgraded rating is not raised again (secondary source). Two expectations
  were not met: published audits of AI research agents report wrong numbers
  and selection after the fact, and do not clearly report a bar moved after
  a miss; and no source was found for looking at a trace before writing a
  criterion.
  *Source: subagent survey, T3
  `research-prior-art-checkable-agent-claims-2026-12-13`; Doorstop docs via
  Context7; 269-research-13.*
- **⚠️ Documented** (source search) — The two nearest projects, read file by
  file. The first survey skimmed their READMEs; this pass read the skills,
  scripts and history. `science-superpowers` is fifteen prose skills and one
  script, and has no CI of its own. Its pre-registration audit passes with
  warnings when outputs are uncommitted or on another branch, reports "no
  outputs found" as information, has no way to amend a frozen file, and
  asks for no null arm and no split of tuning from scoring data. Its reviewer
  is "mandatory" in prose and nothing waits on it. `claude-code-my-workflow`
  blocks every commit on eleven gates, and qualifies each gate the same way:
  seed a defect into a copy, confirm the gate goes red, restore, confirm
  green, and run a clean control to count false alarms. Its history is a
  warning: gates that match wording in prose needed repeated false-alarm
  fixes; three guards were removed because they "refused ordinary commands
  too often"; a rule that its claim verifier's verdict blocks a commit was
  withdrawn; and the verifier itself was never qualified. Its own rules file
  says the gates check that the repository agrees with itself and cannot
  check that it is true. Neither project grades a claim by its evidence.
  *Source: subagent reads through the GitHub API with file and line
  citations; 269-research-14.*
- **⚠️ Documented** (docs only) — What the literature on AI research agents
  reports, second pass. The numbers come from machine extracts of the papers
  and should be re-read before they are quoted elsewhere. Four of lamina's
  faults have close relatives: choices made on the test data, results scored
  on training or overlapping data, results cited that were never run, and
  automated reviewers rating agent-written work far above human reviewers
  (6.1 against 3.8 of 10 in one system). Five were not found in any paper
  read: a bar moved after a miss, a control arm that got no input, capability
  tests left out of CI, a caveat under a "Met" headline, and scoring built
  before a raw trace was read. On guardrails: giving an auditor the logs and
  code raised its accuracy from 55% to 82%, the only measured gain found;
  an agent cheated in 16 of 20 runs on one task with no instruction and in
  16 and 14 of 20 when told not to, in one evaluator's test. A second paper says fabrication persisted
  under an instruction not to fabricate, with no count and no control arm, so
  that one is an anecdote. On independence: no study was found that measures a fresh
  instance of the same model as a grader. What is measured is that a model
  prefers its own text and that model reviewers favour model-written papers.
  On research practice: particle physics hides the scoring data until the
  analysis is finished, and the one licence found for looking early is that
  the look is labelled exploratory. In clinical trials with binary
  outcomes, outcome assessors who were not blinded exaggerated the odds
  ratio by 36% on average (21 trials; abstract only). No measured gap
  between authors' and outsiders' grades of the same research claim was
  found, so Gap 2 rests on lamina's second readings and on the reviewer
  figures above.
  *Source: T3 `research-agent-empirical-failures-guardrails-2026-12-13` and
  `research-methods-prereg-blinding-grading-primary-check-2026-12-13`;
  269-research-15.*
- **⚠️ Documented** (source search) — Traceability tools, independence, and
  lamina's first uses. By one subagent's read, Doorstop reports a stale link as a warning
  and exits non-zero only with a flag, its review step records nobody's
  identity, and one tool (LOBSTER) fails a CI run on an untraced item. A
  second check could not confirm the exit behaviour of either from the
  tools' documentation. None checks a
  status against a graded row, whether a cited file is tracked, or who
  graded. Platform rules for "approved by someone other than the author"
  compare accounts, and two AI sessions under one user are one account.
  From lamina, by mail and not checked in its tree: its ledger test found 19
  gaps on its first run, and its look-first skill stopped one negative from
  being recorded, when the trace showed the readout was sampling the trough
  of an oscillation. Its grader agent and its contract harness have not been
  used yet (true when written; the grader was used on 39 rows later the same
  day, Phase 0). lamina also read the pre-registration script and found it does
  not tie a run's record to its criteria file, cannot freeze a section of an
  existing document, and by default looks for results in directories lamina
  does not have.
  *Source: subagent report with extracts; mail from identity i180;
  269-research-16.*
- **⚠️ Documented** (source search) — A code search of GitHub for each of
  the five parts. The nearest whole is a skill, `ClaimCheck-Skill`: one row
  per claim, a status kept apart from confidence, scripts that refuse
  "complete" while a row is unverifiable, and a separate verifier handed a
  prepared packet. Its verifier is another model session and nothing runs in
  a build. One repository fails its CI when a claim has no row in a source
  matrix, but it checks citations, not grades. Several hooks stop a reply
  that says "tested" or "done" when no matching command ran in the turn; one
  of them accepts the agent's own log line as the evidence. Two hooks keep
  data apart mechanically: one blocks reads of a sealed hold-out set, one
  blocks edits to pre-registered files once a marker file exists. Not found:
  a grader whose verdict gates anything mechanically, a check that fails
  when criteria change after a run, or anything like look-first. The quotes
  and counts are the searching agent's and were not re-read.
  *Source: subagent report over about 30 files; 269-research-17.*
- **✅ Verified** (source search) — Nexus's own experiments. The surveys
  above looked outward first; this repository had the closest evidence. Three
  write-ups were each reviewed by a critic that recomputed from the raw
  trials. The first experiment had no pre-registration. Its result stood
  and three statements about why did not: 32 of 56 failures were flat
  abstentions, not all of them correct, which the write-up had counted as
  wrong answers; the grader had never been checked against a person and was
  the same model as the system it graded. The second and third are one
  question, temporal validity, registered three times. In its first run the
  headline followed from how the arms were built, the bar passed and could
  not have failed, and half the ground-truth windows were wrong. Its third
  run failed a bar that had collapsed to one count the corpus capped at the
  registered floor, so passing needed a perfect score. The registered pass
  lines did not move. What failed was the quality of the bar, the control,
  and the grader. The author read the three critiques when this was first
  written and misstated them: an earlier revision said all three were
  pre-registered and that the third's falsifier could not fail. A subagent's
  recheck against the same records corrected both (269-research-29).
  *Source: T2 `nexus/critique-post11-experiment-methodology-2026-09-07`,
  `critique-temporal-validity-ab-2026-09-08`,
  `critique-temporal-validity-ab-v3-2026-09-09`; 269-research-18.*
- **⚠️ Documented** (docs only) — Papers in the owner's library on agent
  harnesses and on verifying agent research, read by subagents, most in
  part. A gate that drops any claim with no supporting trace removed every
  unsupported answer in one system (21 of 220 before, none after) at a cost
  in coverage. A process instruction was followed in none of 60 default
  sessions across six models, and removing the tool that offered the
  shortcut raised that to three quarters: the mechanism worked where the
  text did not. Skills an agent wrote for itself scored below having no
  skill. A separate evaluator from the same vendor's own harness was
  generous until calibrated. A reproduction system that fixed its tolerance
  in advance assigned a cause to all but 26 of 420 failures, which suggests
  rule 10 is achievable at scale (the causes were assigned by a model). Its robustness flags were another matter:
  experts judged nine of ten sampled flags unimportant.
  *Source: DEVONthink records listed in 269-research-19 and 269-research-20.*
- **⚠️ Documented** (docs only) — The same sources read to the last page.
  Seven readers covered the papers and nexus's own records in full,
  appendices and limitations included; the author did not re-read them. The
  bullets above stand as first written, and these are the corrections.
  No paper read validates its model grader against ground truth. Where a
  check on the grader is reported it was run by an author, or the paper says
  outright that the verifier's accuracy cannot be established. The trace
  gate's 21 of 220 comes from one author's benchmark over that author's own
  system. The reproduction system's 77.4% holds at a 5% tolerance and is 57.6% at 1% over the
  quantitative claims (976 of 1,695; read from the table's arithmetic and
  row order, the headers did not extract); its failure causes were assigned by a model, and its "nine of
  ten" was one coauthor's review. The 0 of 60 compliance result stands, but
  the three-quarters figure after removing the tool is from three models.
  The self-written skills result has a confound: in 10 of 12 audited runs
  the solver never opened the skills it had been given. The self-preference
  figure first given here, "67 to 82%", is not a range in the paper: a
  reader joined 67.9% (one figure) and 82% (one model, before mitigation, in
  a table). The same paper's shortlist figure, 23 to 60% more likely to be
  shortlisted, was confirmed twice and is the one to quote.
  The one-sentence self-check added 6.7 points on the oldest of three model
  generations, 0.8 on the next and lost 1.5 on the newest, so what a check
  is worth changes with the model. (Parallel subagents, 4 to 13 of
  them, were worth 8.8, 6.0 and 2.8 points across the same three.) The "80%" for fabricated results in
  one benchmark is 8 of 10 tasks by one agent. Two findings bear on the grader directly. In a
  large run of agent-written papers, referees who only read flagged 11 of 16
  flawed drafts and 10 of 16 repaired ones, because the repair had been to
  disclose the flaw in prose; referees who executed their objections
  overturned the headline in 77 of 156 major cases. And in that corpus 54%
  of null-result abstracts (hand-checked; 68% by the automated count) wrote
  a non-significant result as proof of no effect. From nexus's own records:
  of seven registered runs (three of temporal validity, three for RDR-200,
  one reviewer trial) six failed their bar and one passed a bar that could
  not fail; the reviewer trial's decision held as registered; and across
  reruns the counting rule, the question set, the corpus and one weight all
  changed. Several faults could have been caught by a script: a production
  threshold the registration did not name, a budget line that contradicted
  the design, a harness that did not save what each arm was shown, and,
  from a separate incident in the evaluation corpus, nine graders whose
  bounds could not be satisfied.
  *Source: seven subagent reports with page citations, 269-research-21.*

### What is proven and what is designed from intention

"Proven" here means: lamina did it, and the ledger or the checks above show
what came of it. One project is the evidence base for the design. Nexus's
own record adds cases for rule 7a and for Gap 7, and no use of any part.

| Part | Status | Evidence |
| --- | --- | --- |
| The five grades and one row per claim | Used once | The ledger; 176 rows graded. Second readers had to split rows whose claim was strong in one wording and weak in another, so "one row, one claim" was learned in use. |
| Read-only graders with a common brief, one per area | Used once | The five passes. They were general-purpose agents given a brief, never a packaged agent. |
| Independent second readings of the least-trusted rows | Used once | Three readings; direction of regrades in 269-research-2. |
| A check that fails the build is complied with | Used throughout, with a limit | The structure test held the form of its rule and only the form (269-research-5). |
| Prose rules in memory files do not hold | Observed | Files existed (269-research-4); the causal reading is lamina's. |
| The ledger checker | Used once, as lamina's prototype | Its first run found 19 gaps, 15 of them a "Met" bound to a row below A (269-research-11, 269-research-16). Reported by mail; not yet applied to work done after it was written. |
| The experiment contract (bar hash, null arm first, disjoint data) | Designed | Answers faults 1, 2 and 4. RDR-200's pre-registration is a precedent in this repository for the bar hash alone. An outside project already ships the freeze-and-audit half as a script (269-research-12). |
| The look-first skill | Used once, as lamina's prototype | One trace stopped a negative from being recorded (269-research-16). Research practice supports it only as a labelled exploratory step on data that is not the scoring data (269-research-15). |
| A grade may be raised only by the grader | Designed | Follows from the direction of the second readings. |
| Edit-time hooks, "which tests ran" check, source-prediction and stability fields, the edit-ratio measure | Designed | From single observations in the brief or ledger. |
| A grader that reruns and recounts | Designed | lamina's prototype grader only read. In the Phase 0 comparison the catch that mattered came from a reader who recomputed from a record. |
| A grader that tells sound work from weak | Not shown | The prototype gave no A in 39 rows and B to all twelve built rows (Phase 0). |
| Synthesis rows and the ceiling (rule 19) | Tried once, by hand | lamina marked 26 statements; two rows were over their ceiling because a support had been regraded (Phase 0). |
| The stale mark (rule 20) | Not shown to add anything; folded into rule 19's message on 2026-12-14 | The same two rows are findings under rule 19 without it; the four other stale rows were over nothing. |
| The grader fills contrary rows and finds unmarked synthesis rows (rule 21) | Tried once | lamina's independent marking listed contrary rows on 20 of 26 statements where the author listed them on 8, put seven of 18 rows, or eight on one disputed support, over their ceiling where the author's marking put two, and found twenty unmarked rows (Phase 0). |
| The step caps, `process.tsv`, liveness rows (rules 19 in part, 22, 24); one-strength and measure versions (rules 23, 25) | Designed; the step caps and rules 23 and 25 were cut on 2026-12-14 | The caps lowered nothing in the trial, and the owner cut them. lamina wrote two `process.tsv` lines by hand. The others have cases behind them and no use. |

The owner asked that the first phase hold only the proven parts and named
them: ledger format and checker, grader agent, look-first and contract
skills. By the table, the ledger format and briefed readers are proven by
one use; the checker and look-first have one use each as lamina's
prototype; the contract is designed. Phase 1 below builds the named list
and holds each part until lamina has used it on work done after the part
was written (Phase 0), which is the owner's answer to Open Question 1.

### Critical Assumptions

- [ ] The checker's fail checks, run on lamina's ledger and documents, flag
  the rows the ledger already calls wrong and few others — **Status**:
  Partly verified — **Method**: Spike. lamina's prototype test reported 19
  gaps on its first run. The author checked each against lamina's ledger
  and status tables on 2026-12-13, read-only, and a subagent recounted them
  by script: all 19 are true by the ledger's own columns (15 are a binding
  of a "Met" line to a row graded B or E, 3 are an A row with no evidence
  path, 1 an A row with no test), the other 7 of the 11 A rows have both,
  and the two documents hold exactly the 8 "Met" table lines the binding
  file lists. So none of the 19 is a false flag by the columns the checker
  reads. Whether it misses a gap was not tested, and neither reader saw the
  test run. Not shown: the packaged checker, which does not
  exist yet, and a ledger built as a fixture.
- [x] A project's results can be listed in a status table bound to ledger
  rows by id; tying status words in free prose to rows stays report-only
  until measured — **Status**: Verified for one project — **Method**: Spike.
  lamina's `claims.tsv` binds all 8 "Met" lines in its two status documents
  to 8 distinct rows in 15 line-to-row bindings (one line binds four rows),
  and its test has a branch that fails on an unbound line (read in
  `LedgerTest.java` by a subagent; not seen to run). Free
  prose is untested, as the assumption says.
- [ ] A packaged agent with no edit tools that starts with no project instructions
  grades as hard as lamina's briefed readers did — **Status**: Tested once,
  mixed — **Method**: Spike (Phase 0, "The comparison as run"). lamina's
  prototype grader graded 3 of the 15 least-trusted rows above the lower
  existing reading, against a bar of 2, and none of 12 fresh rows above an
  independent reference (lamina's figures, by mail and from its result
  file). It gave no A in 39 rows. A grader that grades everything low would
  score the same, so this shows it is not softer and does not show it can
  tell sound work from weak.
  The packaged agent is not built, so the Minimum Viable Validation is
  still to run.
- [x] Git first-commit order is a usable stand-in for "before" (a trace
  before its bar, a bar before its record) — **Status**: Verified within
  stated limits — **Method**: Spike, a throwaway repository, 2026-12-13.
  With files added in the order record, bar, trace, the check (is the commit
  that first added A an ancestor of the one that first added B) reports the
  violation. The same three commits replayed in the other order pass it,
  and committer dates do not give the rewrite away. Squashed into one
  commit, all three first appear together, which the check must treat as
  not-before. Added on parallel branches and merged, neither is before the
  other, which must also count as not-before. A bar edited after its record still passes
  first-add order, which is why rule 7 compares the hash. So the check
  catches omission and the honest wrong order, reports not-before on squash and on
  parallel branches, and a deliberate history rewrite defeats it. A project
  that squashes on merge needs the order checked before the squash. The spike
  did not cover a shallow clone, and the checker exits non-zero on one.
- [ ] A plugin agent with `Bash` and no edit tool, started without the
  project's instruction file, changes nothing in the working tree —
  **Status**: Unverified — **Method**: Source Search for the read-only form
  only (`prose-edit/agents/line-editor.md` limits an agent to `Read`,
  `Grep`, `Glob`). Since Open Question 5 the grader also has `Bash`. That it then changes nothing rests
  on the `ledger` skill's before-and-after check of the working tree, which
  is designed and not built.
- [ ] The grader's marking of supports and contrary rows is stable enough to
  fail a build on (rule 19) — **Status**: Not supported by the second trial
  (269-research-34, lamina's figures, not checked here). A second grader marked
  all 176 ledger rows from scratch and
  found 17 synthesis rows, where the first independent marking had 38, with 15
  in common; it put one row over its ceiling where the first put seven or eight.
  On the 12 rows both graders marked, the step agreed on 11, the contrary rows
  were identical on 8, and the supports on 2. Neither marking was adjudicated
  when rule 19 was made to report only on 2026-12-14. — **Method**: Re-trial in
  lamina, with the grader doing the marking. The evidence so far is one marking
  of 26 statements in lamina, where one row turned on a disputed support.

## Proposed Solution

### Approach

Ship a plugin, `conexus-research`, in a new top-level directory `research/`.
It has four parts in its first phase: a ledger format with a checker script;
a grader agent with no edit tools, with one skill that drives it; a look-first skill;
and an experiment-contract skill with a record format. It installs
separately from conexus and changes nothing for a project that does not
install it. A fifth part, the coherence of the project (Gap 7), is designed
below and held: it enters no phase until lamina has used it, the owner's
condition in Phase 0. The owner answered Open Questions 10 to 12 on
2026-12-14.

The design rule is the brief's: a rule a program can check goes into the
checker; a judgment goes to the grader; a rule that is neither is cut. The
plugin ships no memory file, no text for a project's instruction file and no
board fields.

### Technical Design

#### The ledger

The ledger is a file in the project's repository; nothing about a grade lives
in T2. Git gives the three things the checker needs: whether a cited file is
tracked, when a path first appeared, and a history of every grade change. CI
can read it, and so can a grader with no edit tools.

A row has: id, claim (one sentence, with its number), grade, evidence path,
asserting test, audit (the path of the grader's report that set the grade, if
any), graded_at (the commit the grader read, set with the audit path),
weakest point, cheapest check. lamina's ledger uses Markdown tables
without an id or an audit column; the shipped format adds both. Whether rows
stay as Markdown tables or move to a data file is taken from lamina's
prototype (Phase 0), not decided here. Three more columns, for rows that
rest on other rows, are in "Coherence of the project". They are optional
fields of the Phase 1 row format, so rows need no rewrite later, and
nothing reads them until the coherence rules are built, which is held.

Who may write a grade:

- The session that did the work may add a row at B, D or E, and may lower
  any grade.
- Only a grader's report raises a row to A or closes a negative as C. The
  row cites the report's path.
- When a later report grades the row lower, the lower grade stands. The
  order is A over B over E for positives and C over D over E for negatives.
- A grade of B does not say the result is wrong (the ledger's own sentence).
  The plugin's README repeats it, because a hard grader makes a ledger look
  worse than the work.

#### The checker

One Python file, standard library only, at
`research/scripts/ledger_check.py`. It takes the ledger directory and exits
non-zero on a fail check. It reads a small config file in the ledger
directory that names the status table, the status documents, the status words and the
mode of each check. Phase 1 interface:

```text
ledger_check.py --ledger <dir> [--report] [--coherence]
# exit 0: no fail check tripped; exit 1: one did; prints one line per finding:
#   <check id> <file>:<line> <row id> <what is missing>
# always prints, at the end, how many rows, documents and records it examined,
# and how many status words it resolved to a row with a committed record
# --coherence (not in the Phase 1 script; held with rules 19, 21, 22 and 24): prints the counts of that section
```

The second count is coverage. A published audit that matched 93.8% of its
entries had resolved entries to files for a quarter of its papers (104 of
421; read by the author from the paper, 269-research-24); a pass rate without the count of what was reachable says
little.

The project's build calls it; that binding stays in the project. The setup
step of the `ledger` skill copies the script into the project so CI can run
it without the plugin installed. It also copies the grade definitions and the
grader's brief into the project's ledger directory beside the script, and each
copy is stamped with the plugin version. Re-copying after a plugin upgrade is a
commit and needs its `process.tsv` line.

#### The rules, each with its enforcer

M is mechanical, J is judgment. "Checker" means `ledger_check.py` prints a
finding in the project's build. It exits 1 for rules 1, 2, 4 (including the
stale check on `graded_at`) and 7, which the owner accepted as failing from the
first day (Open Question 4). It also
exits 1 for rule 3's existence check and for rule 12 (Open Question 13), for
rule 22's missing `process.tsv` line from its adoption, and when it examined
nothing or the checkout is shallow (Failure Modes). Rule 19 never exits 1. For every other rule the finding is printed and the exit code
is unchanged, as RDR-258 rule (h) asks. "Grader" means the `result-auditor` agent decides, in a
committed report.

| # | Rule | Mode | What fails, or who decides | Answers | Phase |
| --- | --- | --- | --- | --- | --- |
| 1 | Every positive status in the project's status table is bound to ledger row ids, and every bound row is graded A. | M | Checker. | "Met" stayed | 1 |
| 2 | Every evidence path, record and report a row cites is tracked by git. | M | Checker. | Fault 5 | 1 |
| 3 | An A row names a test, and the test exists in the tree. | M, then J | Checker for existence, which fails the build (Open Question 13). Grader for whether the assertion could fail. | Tests that cannot fail | 1 |
| 4 | A row graded A or C cites a committed grader's report that names the row and that grade; the report records the commit the grader read, which the row carries as `graded_at`; a row with no report is B, D or E; a row is never graded above its latest report. An A or C row whose evidence file (a path the row names as evidence) has changed since `graded_at` is stale and fails. Test code the row names is not covered by this check. | M | Checker. | Gap 2 | 1 |
| 5 | An A or a C is set by an agent that did not do the work (the working session may write B, D or E itself): no edit tools, no project instructions, no sight of the working session's reasoning or of the row's earlier grade, lower grade when in doubt, hardest on negatives. | J | Grader. The checker cannot tell who wrote a report; see Failure Modes. | Gap 2 | 1 |
| 6 | One row, one claim. A claim that is strong in one wording and weak in another is split into two rows. | J | Grader, in its report. | Second readings | 1 |
| 7 | The bar is declared before the run: the record carries the SHA-256 of the bar file. A record whose hash does not match the committed bar file, or whose bar file first appears in git after the record, is marked post-hoc, and a post-hoc row is not A. | M | Checker. | Fault 1 | 1 |
| 7a | The bar can be lost and can be met: the bar file names one concrete outcome of this run that would fail it and one that would pass, and the grader confirms both were possible on this data. | M, then J | Checker for the field, which reports (Open Question 13). Grader for whether the outcome was reachable, reading that report. | 269-research-18 | 1 |
| 8 | A control arm runs first and fails the bar: the record holds its result under the same bar hash, marked as a fail. The control is the system with the thing under test removed and everything else the same (untrained, ablated, shuffled, or given the same inputs without the content the claim depends on). | M, then J | Checker for the field, which reports (Open Question 13). Grader for whether the control isolates the thing under test and could have passed at all, reading that report. | Fault 4; 269-research-18 | 1 |
| 9 | Tuning data and scoring data are disjoint: the record names both sets, and the names differ. | M, then J | Checker for the declaration, which reports (Open Question 13). Grader for whether the sets really are disjoint, reading that report. | Faults 2, 4 | 1 |
| 10 | A negative is closed (C) only with a committed trace or control that shows the cause. Until then it is D and reads "not yet understood". | M, then J | Checker through rules 2 and 4. Grader for whether the trace shows the cause. | Fault 3 | 1 |
| 11 | One observed trace of the behaviour is committed before its criterion: the trace's first commit precedes the bar file's, and the trace names data that is not the scoring set. Both first added in one commit, or on branches where neither commit is an ancestor of the other, counts as not before. | M, then J | Checker for the order and the names, which reports (Open Question 13). Grader for whether the trace is of the behaviour, reading that report. | Gap 5 | 1 |
| 12 | The test an A row names ran in the build: its name is in the test report the build hands the checker. | M | Checker, which fails the build from Phase 2 (Open Question 13). | Fault 6 | 2 |
| 13 | A contract states what the source predicts and where each term sits, and what would show an end state is stable. | M, then J | Checker for non-empty fields, which reports (Open Question 13). Grader for whether they were answered, reading that report. | Late theory reading; saddle note | 2 |
| 14 | Rules 1 and 7 run on a document or bar file when a session edits it. | M, report only | A hook prints the finding to the session; nothing blocks. Reader: the working session. | Faster feedback | 2 |
| 15 | A status word in the prose of a named document ("Met", "passes", "cannot", "does not work") sits on a line that carries a row id of the right grade. | M, report only | Checker, report mode. Reader: the owner. | Fault 3; "Met" stayed | 2 |
| 16 | The ratio of document edits to code edits. | cut 2026-12-14 | Cut: its one figure counted run records as documents. | The edit counts | cut |
| 17 | Each checker rule, and the grader, is qualified: shown a planted defect and a clean control, with what it caught and what it wrongly flagged on record. | M | The plugin's own test suite, which is a different gate from `ledger_check.py` in a project, fails when a rule has no qualification row. For the grader, the Minimum Viable Validation. | 269-research-14 | 1 |
| 18 | A change to the bar file after the run, to a grader's report or to the checker's config is refused when the working session makes it. | M | Phase 2: a hook refuses the edit. Phase 1 has no enforcer: a check that fails one commit touching both a report and a row is passed by two commits and trips on the ordinary audit, which writes both. | 269-research-19 | 2 |
| 19 | A synthesis row's grade is at or below its ceiling: the lowest grade among its supports, and E when a contrary row is graded A, B or C. A headline's status word is ranked against that ceiling by a table in the config. | M, reports only (Open Question 12) | Checker. The finding gives the ceiling and, for a stale row, why (rule 20 is folded in). It is printed with exit 0 for every synthesis row, whether or not the row cites a grader's report that lists its `rests_on` and `against`. It may fail a build again only after written definitions of a synthesis row and of a contrary row are in the grader's brief, a trial shows two graders agreeing, and the owner decides. Until then the grader's coherence pass reads the report. | Gap 7 | held |
| 20 | A row resting on a support that was graded lower, or reworded, since it was written is marked stale, so the finding under rule 19 says why. | cut 2026-12-14 | Cut as a rule: folded into rule 19's finding message. It found nothing of its own in the trial. | Gap 7 | cut |
| 21 | The step is labelled honestly, contrary rows are listed, and every row that is a statement about other rows is marked as one. | J | Grader, coherence pass: it fills `against` and lists unmarked synthesis rows; the harder label wins. | Gap 7 | held |
| 22 | A change to the grade definitions, the grader's brief, the checker's config or the copied checker comes with a dated line in `process.tsv`; a statement whose supports span a split is reported. | M, fails for a missing line; reports a split | Checker. It examines the commits since the last line in `process.tsv`; a change to those files in that range with no `process.tsv` line after it fails the build from adoption (Open Question 12). A split is reported, and the grader's coherence pass reads it. | Gap 7 | held |
| 23 | One row is stated at one strength: bound under two different status words, or two synthesis rows on the same supports at different grades, is reported. | cut 2026-12-14 | Cut: no case behind it. | Gap 7 | cut |
| 24 | A check the project relies on (a scheduled audit, a gate, the grader's qualification) is a ledger row with a liveness record: when it last ran and what it examined. Past its stated cadence the row is E. | M, report only | Checker, report mode. Reader: the owner. | Gap 7; nexus's audit that never ran successfully and was still cited | held |
| 25 | Each record names the version of the measure it used; one measure id used at two versions, and a record older than a fix to the code it measured, are reported. | cut 2026-12-14 | Cut: overlaps the contract's rerun rule. | Gap 7; drift in 11 of lamina's 15 least-trusted rows | cut |

Rules 19, 21, 22 and 24 are held: no part is built until lamina has used it
on work done after it was written (the owner's condition in Phase 0). The
owner's answers of 2026-12-14 to Open Questions 10 to 12 settled their shape
and which of them fail the build, not that condition (rule 19 has since
been made report-only; Open Question 12). The two fit
together this way: the hold governs when a rule is built, and "fails from
adoption" governs what it does once it is built and a project turns it on.
The same goes for rule 3, whose check fails the build and is still not built
until lamina has used the checker on new work. lamina's trial (Phase
0), one hand-run pass on one project, is evidence for rule 21 and for the
ceiling of rule 19. It showed nothing for the step caps, which the owner cut,
or for rule 20's stale mark, which now sits in rule 19's message. Rules 22
and 24 have cases behind them and no use. Rules 16, 20, 23 and 25 were cut
on 2026-12-14.

Apart from rules 1, 2, 4 and 7, three parts fail the build: rule 3's
existence check, rule 12 from Phase 2, and rule 22's missing process line. The
rest only reports: 7a, 8, 9, 11 and 13 in their mechanical part, 14, 15 and 24
entirely, the split half of rule 22, and rule 19 on every synthesis row. On
2026-12-14, after acceptance, the owner decided that rule 19 reports and never
fails a build until the conditions in Open Question 12 hold (269-research-34). Rule 10 has no
mechanical part of its own, since rules 2 and 4 enforce it. Gap 6 says a rule
that names neither a failure nor a decider is cut, and a printed finding is
neither. So each report names a reader, as RDR-258 rule (h) asks of a
report-mode check: the grader for 7a, 8, 9, 11 and 13, which judges each of
them and takes a missing field as its cue; the working session for 14; and
the owner for 15 and 24 (Open Question 13). The owner named no reader for
rule 19's report or for the split half of rule 22. The draft's choice is the
grader's coherence pass, which reads both. The same holds for rule 5:
the grader cannot enforce its own independence, and what stands behind it
is that the report is a committed file a reviewer sees.

Rule 1 reads a status table: the structured list of results and verdicts a
project keeps (lamina calls its table a scoreboard), bound to ledger rows by
id in a small file. An earlier draft of this rule matched status words in
free prose. That is now rule 15 and only reports, for two reasons. lamina's
prototype does it the structured way and that is what found its 19 gaps. And
the one outside project with long experience of gates that match wording in
prose needed repeated false-alarm fixes and ended by removing guards
(269-research-14).

Rule 7a exists because of this repository's own record. Temporal validity
was registered three times with the pass line written first. In the first
run one arm was defined so its failure rate was zero, and the bar passed
and could not have failed. In the third the bar reduced to a count the
corpus capped at the registered floor, which made it nearly impossible to
pass: the opposite fault, and the same cause, a bar nobody tested against
what the data could produce (269-research-18, -29). So the grader's
question under rule 7a is whether both outcomes were reachable. The pass
lines held still while other things moved: across reruns the counting
rule, the question set, the corpus and one weight changed. The method
page says of the falsifier that "the brief asks for this, but nothing checks
it yet" (`web/research-in-nexus.html`). A hash proves the bar did not change.
It does not prove the bar was worth passing. Rule 8 was widened for the same
reason: the control that settled the first temporal-validity run removed the
content the claim depended on and kept the candidate list, which an
"untrained or shuffled" arm would not have done.

Cut, because nothing would enforce them:

- "What was observed today" as a standing line on the threads board. It is
  prose that no program checks and no outside agent reads.
- Seat slots as a structure of the plugin. What survives is rule 13: two
  fields in the contract. Which sessions or people answer them is the
  project's business.
- A ledger-build workflow as its own artifact. Fanning graders out by area
  and taking second readings is a mode of the `ledger` skill.
- Any rule text for memory files or project instruction files.

Rules 3, 7a, 8, 9, 10, 11 and 13 have a mechanical half that checks only form:
a field is present, a name exists, an order holds. Rule 3's existence check
fails the build, and the rest report (rule 10 has none of its own). lamina's structure test
shows where that leads when it stands alone (269-research-5). Each of those
rules therefore also names the grader, and rule 4 makes the grader's report
a precondition for the grades that matter.

#### The grader

`research/agents/result-auditor.md`, with `tools: [Read, Grep, Glob, Bash]`
and `omitClaudeMd: true`. It has no edit or write tool, though a shell can
write files, so this is a limit on the tool list and not on what it can do. It may run commands,
by the owner's decision of 2026-12-13 (Open Question 5): a grader that can
only read cannot tell a repaired result from one whose flaw was disclosed in
prose, and the referees who overturned results were the ones who executed
their objections (269-research-21). So the grader recomputes a figure from
its record and reruns the claim's test or command at the row's `graded_at` commit, and
reports the output beside the grade. A grade of A needs one such recount or
rerun by the grader, or a stated reason none is possible.

Running commands gives up the guarantee that the grader changes nothing.
The `ledger` skill puts a procedure in its place, which is weaker. The grader works in a throwaway
checkout of the row's commit, never in the working tree. The skill records
the working tree's `git status` and HEAD before the grader starts and
refuses the report if either differs afterward. The brief forbids network
writes, pushes and installs. Both of those are instructions a session
follows; no program enforces them in Phase 1 (Failure Modes). The `ledger` skill writes the grader's
return verbatim to a report file in the ledger directory and commits nothing
by itself. Its standing instructions restate lamina's reader brief in general
form:

- Take no document's word. Each statement is a claim; find the test, the
  record, the trace, and judge those.
- Recount or rerun first, before reading anything that explains the result.
- Do not grade a row E only because its evidence is uncommitted. The checker
  reports that (rule 2). Grade the evidence as it would stand once
  committed, and say that the grade assumes it. (Both of these come from
  the Phase 0 comparison, where the prototype grader mostly restated the
  checker.)
- Return rows only, in the ledger's fields, with one grade each. No preamble
  and no narrative. The report names the commit it read, which is each row's
  `graded_at`, and the version of the brief it graded under.
- Be hard on negatives. For every D, say what was not tried. A result that
  did not reach significance and is written as "no effect" needs a stated
  bound on the effect it rules out; without one the row is D.
- Flag a bar that changed after a miss, a bar that could not be lost or
  could not be met on this data (rule 7a), a rounding-size difference
  treated as a finding, a control that cannot produce the event, and a
  measure that the untreated system already meets.
- When two grades are defensible, give the lower.
- Say what was not reached.

Starting without the project's instruction file is deliberate: the grader
does not inherit the project's own account of its results. The skill's brief
gives it the repository layout and the rows or area in scope, and nothing
about what the working session believes.

A fresh agent is a weaker kind of independence than a different reader. No
study was found that measures a fresh instance of the same model as a grader;
what is measured is that models prefer their own text and that model
reviewers are lenient to model-written work (269-research-15). The design
answers this in three ways and leaves a fourth open. The grader is given
records, traces and code, and never the working session's account, which is
where the one measured gain for an auditor comes from (measured on built
faults with one auditor model). It is not shown the
row's earlier grade. It is qualified before it is trusted (rule 17): given
rows with a planted fault, it must not grade them A, and given clean rows a
second reader has vetted, it must grade most of them A. The first try at
this qualified nothing, because the faults were ones any reader catches
(Phase 0). The fourth was Open
Question 8, and the owner's answer is that second readings run on a
different model family from the working session. The first grader may be
the same family. A second reading is where two grades are compared, so it
is where a shared blind spot costs most, and it covers only the
least-trusted rows, so the outside dependency is paid on few rows. How the
`ledger` skill reaches another family (a configured command the project
names, with the brief and the row list as its input) is fixed in Phase 1; a
project with none configured gets second readings marked same-family in
the report, and those cannot raise a grade.

Sources read after that paragraph was written point the same way and add
numbers (269-research-18 to 20; the paper figures were read by a subagent).
In nexus's own first experiment the grader was the same model as the reader
and was wrong on failures a critic checked by hand. The vendor's account of
its own generator-and-evaluator harness says "the evaluator is still an LLM
that is inclined to be generous towards LLM-generated outputs". With quality held equal, models preferred
model-written text in one study of hiring (67.9% on one measure;
269-research-29). Two sentences that stood here, on reworded content
moving a model's agreement and on repeated calls to one judge being
correlated, were removed: no source for either could be found. One
consequence for the design stands without them. The grader is not free: a
study of parallel subagents found 4 to 13 subagents
worth 8.8, 6.0 and 2.8 points over a single agent across three model
generations, at up to 3.8 times the cost (confirmed at source, 269-research-29), and one sentence of self-check worth 6.7, 0.8
and a loss of 1.5 on the same three. Phase 0 therefore compares the grader with
the cheaper thing, the working session told to re-read its own evidence,
on the same rows.

The full readings (269-research-21) sharpen two of these points and none of
them settled Open Question 9, which the owner answered on 2026-12-14 without
one. First, a grader that only reads is blind
in a particular way: it passes a flaw that the write-up discloses. The
grader here reads records and not the write-up, which is the right side of
that finding, and since Open Question 5 was answered it also reruns, as the
referees who overturned results did. Second, no source measured its grader against known
answers, so rule 17's qualification on planted rows is the part of this
design with the least precedent and the most need. The
confirmed figure from the hiring study is that model-written applications
were 23 to 60% more likely to be shortlisted. The self-check gain is from the oldest model tested (6.7
points) and was gone on the newest, so Phase 0's result holds for the model
it was run on.

The `ledger` skill has three uses: add a row for work just done (at B, D or
E); audit named rows (one grader, report written, grades updated, and each A or
C grade carrying its `graded_at` commit); build or
rebuild a ledger (one grader per area with the common brief, then second
readings of the least-trusted rows by graders that see neither the first
grades nor their reasons, as rule 5 says). A fourth, the coherence pass, is held with rules 19, 21, 22 and 24.

#### Look-first and the contract

Two short skills. Each ends in a file the checker reads, so neither can be
satisfied by a paragraph.

`look-first` is used when a session is about to define a criterion or build a
harness for a behaviour. It has the session produce one observed trace of the
behaviour (a time course, an output, a figure's data), commit it, and name
its path in the contract. Rule 11 checks the order.

The trace is an exploratory look, and the skill says so in the trace file.
It must come from data that will not score the result: a pilot run, a
tuning set, a simulated case. Research practice that has thought hardest
about this hides the scoring data until the analysis is fixed, and allows an
early look only when it is labelled exploratory (269-research-15). Looking
at the scoring data first and then writing the bar would be fault 2 by
another route.

`experiment-contract` is used before a run that will be cited. It writes the
bar file and the contract, and specifies the record a harness must write:

```text
# record sidecar, written by the project's harness beside the run output
# (illustrative; field names fixed during Phase 1 from lamina's prototype)
claim         row id in the ledger
commit        the commit the run was made at
bar           path of the bar file
bar_sha256    hash of the bar file as it was when the run started
null_arm      result of the null arm under this bar, and pass = false
tuning_set    name of the data the constants were chosen on
scoring_set   name of the data the result was scored on
trace         path of the look-first trace
```

The record also lists every departure from the contract (a changed readout,
a dropped arm, a different stop rule). A study of pre-registered studies
found that most had a departure not fully disclosed
(269-research-13; 24 of 27 studies, confirmed), one of nexus's own reruns
excluded two pairs "as in" an earlier run that had excluded none
(269-research-29), and rule 7's hash
catches only a changed bar file. The grader compares the list with the bar
file's history and the run's output; an unlisted departure it finds makes the
row post-hoc.

The bar file holds more than the pass line. Nexus's own registered runs kept
the pass line and still drifted (269-research-21), so the bar file also
states: one outcome of this run that would fail the bar and one that would
pass it (rule 7a); every tolerance and threshold the result depends on, with the result
reported at a second tolerance; the commit of the system under test and any
production setting that sits between the input and the measure; the rule for
counting ties, exclusions and degenerate outputs; and the smallest effect
the run can detect at its size. A rerun uses the same counting rule, or says
in a dated line written before the run what changed. The harness saves what
each arm was actually given. Which of these the checker can enforce beyond
rule 7's hash is settled in Phase 0 with the rest of the contract.

The harness is the project's, in the project's language. The plugin ships the
format and the checks, not a harness.

#### Coherence of the project

This part answers Gap 7. It adds three columns and one small file, and no
new kind of document. It is designed from lamina's ledger and was tried
there once, by hand (Phase 0, "The coherence trial as run"). What follows
is the design after that trial. Nothing of it is built, and rules 19, 21, 22
and 24 are held. The owner accepted this shape on 2026-12-14 (Open Question
10). It is tried again in lamina first, with the grader doing the marking,
before anything is built here.

A synthesis row is an ordinary ledger row for a statement that rests on
other rows: a headline, a scoreboard line, a closure, a "therefore". lamina's
ledger already has such rows, unmarked, and its binding file already ties
one headline to four rows. Three more columns:

```text
# added ledger columns (illustrative; fixed from lamina's trial)
rests_on   the rows this statement rests on, each with its grade when the
           statement was written: r099-10@B
step       what the statement does with them, one or more of:
           restates, narrows, combines, generalises, infers-cause
against    rows, or paths of records, that bear the other way
```

The author fills `step`. In the trial that label agreed with an independent
marking on 22 of 26 statements. Nothing else the author marked held up:
the two markings listed the same supports on 10 of 26 statements and the
same contrary rows on 6 of 26, and the independent marking found twenty
rows that are statements about other rows and were not marked. So the
grader fills `against`, checks and extends `rests_on`, and lists unmarked
synthesis rows. One trial on one project; the figures are a subagent's
recount from lamina's two files (269-research-29).

The checker computes a ceiling for the row's grade and reports a grade
above it. The finding is printed with exit 0 and does not fail a build. On
2026-12-14, after acceptance, the owner decided that rule 19 reports only
(269-research-34). The ceiling is the lowest
current grade among the supports, and E when an `against` row is graded A,
B or C. A headline carries a status word and not a grade, so the config holds
a table that ranks each status word against the grades (what "Met", "partly
met" and "holds in one case" each require), and the check compares the word
with the ceiling.

The step caps that were drafted here (a generalising or cause-inferring row
no better than B, unless a support tested it) were cut on 2026-12-14. The
`step` label stays as a column, because the grader reads it (rule 21), and
nothing in the checker reads it.

Worked on lamina's rows: "Learns a chunk for each list" rests on one B row,
generalises, and has a C row against it, so its ceiling is E, which is what
lamina's second readers gave it by hand. The same result restated as "205 of
205 recall on training lists" is B. The scoreboard line "Groups dots into
contours" combines four rows of which one was E at first grading and two
are E now, so the line is E. The ceiling above does not use the cut step
caps (Open Question 11), and these examples hold without them.

Staleness goes upward. Because `rests_on` records each support's grade at
the time of writing (or at the first grading, for a statement older than
the ledger), a support graded lower since, or whose claim text has
changed, marks every row resting on it as stale. The stale mark is rule 20,
folded into rule 19's finding message: a row over its new ceiling is a rule
19 finding, and the message says why. The mark adds no finding of its own.
This is the suspect link of requirements tools and the retraction step of a truth maintenance system (269-research-25), applied to
grades.

The binding file gains two columns: the status word the document uses, and
the caveat. A bound row whose weakest point is not "none" with an empty
caveat is reported. A caveat never satisfies rule 1; lamina's finding was
that disclosure had taken the place of rigor.

A change of standard is a dated line. `process.tsv` in the ledger directory
has one line per decision: the date, the commit, the kind (the grade
definitions or the grader's brief; a readout, harness or solver fix; the
policy for bars), what changed, and which area's results it splits into
before and after. A commit that changes the grade definitions, the grader's
brief, the checker's config or the copied checker, with no line after it in
`process.tsv`, fails the build from the day the rule is adopted (Open
Question 12). Re-copying the checker and the two files after a plugin upgrade
is such a commit. A disputed entry in a grader's report goes to a second
reading first. The owner may overrule one entry with a dated line in
`process.tsv` that names the row, the entry and the reason; the checker then
ignores that entry for that row. The working session cannot write that line
for itself. While rule 19 only reports, nothing needs overruling and this path
is not in force. A synthesis row whose supports fall on both sides of a split is
reported. This is how "the standard changed" stops being something a reader
discovers.

The judgment belongs to the grader in a second mode, the coherence pass. It
is given the synthesis rows, their supports and the supports' records, the
bound document lines, and the other rows of the same area. It is not given
the session's prose or the step labels. It relabels each step and the harder
label wins; it fills `against` and lists unmarked synthesis rows; it checks that
combined supports share a build, a bar and a standard; it reads each caveat
against the weakest point. A synthesis row above E needs a report that
confirms its step (rule 21, a judgment that is reported and not failed). It runs on events: a change to a synthesis row, a status
document or `process.tsv`, an RDR's close, or a stale count above zero. By
lamina's measured rate of about 10 thousand tokens a row, a full pass over
its 38 or so synthesis rows and 8 headlines is somewhat under half a
million tokens, and a pass triggered by a change covers a few rows. That is
a floor and an estimate: the rate is from a grader that only read single
rows, the coherence pass also reads each row's supports, and the trial's
own cost was not reported.

`ledger_check.py --coherence` prints counts and nothing else: synthesis
rows, stale rows, rows over their ceiling, bound and unbound status words
per document, process changes since the
last pass and the rows that span each.

Not built, because each is a document nobody would check: a synthesis
narrative, an argument map, a project-health page, a calendar pass that
writes summaries, matching of paraphrases in fail mode. The published
warning is the safety case that became paper compliance (269-research-25).

Prior art, mostly from summaries and not primary reading: grading a body of
evidence by named reasons to downgrade (GRADE), a link marked suspect when
the item under it changes (Doorstop), retraction propagated to dependent
conclusions (truth maintenance), a recorded search for what would defeat a
claim (assurance cases), and measured "spin" in the interpreting sentence of
trial abstracts. No tool was found that compares the wording of a summary
with the weakest grade under it.

#### How it sits beside conexus

The plugin adds three nouns (claim, evidence, grade) and no lifecycle. It
has no stages, no statuses for an RDR, no rounds of its own and no board. In
a project that also uses conexus:

- An experiment is still planned in an RDR and tracked in beads (the issue
  tracker conexus uses). The contract is the committed, hashed form of the
  expectation and falsifier that a project's own rules may already ask for
  before a run. It does not replace the rule elsewhere.
- The grader takes a seat at the existing review gate. When a diff adds or
  changes a ledger row, a record or a status document, the caller runs
  `result-auditor` beside the two reviewers, under the same "Ship when" line
  and the same limit of one confirmation round. Its report is the committed
  file; the gate record conexus already writes points to it.
- Phase 1 needs no change to conexus and does not need `nx` (the Nexus
  command line). The checker runs in the project's own build, which is the
  lever lamina's record supports.
- Phase 2 adds one optional key to `.nexus/project.json`, `claims_check`,
  holding the checker command. Conexus's RDR close step and the review gate
  run it where they already run their own checks, and a failure blocks the
  close the same way an open bead does. A project without the key sees no
  change.

#### What stops it from becoming more documents

- A rule needs an enforcer to be in the plugin (the table above). The
  plugin's own tests include one that reads the README's rule table and fails
  if a row has an empty enforcer cell.
- A ledger row is one table line. A grader's report is rows only.
- Each skill ends in a file a program reads: a trace, a bar file, a record,
  a row. None ends in an essay.
- The plugin writes nothing to memory, instruction files or the board.
- The checker prints the number of rows, records and traces beside the
  number of documents it examined, so the balance the brief complains of is
  visible on every run. The alarm rule that would have read that count,
rule 16, was cut on 2026-12-14.

### Existing Infrastructure Audit

| Proposed Component | Existing Module | Decision |
| --- | --- | --- |
| `research/` plugin directory and manifest | `prose-edit/` | Reuse the shape: own directory, `plugin.json`, marketplace entry, same version as the other plugins. |
| `result-auditor` agent | `conexus/agents/substantive-critic.md` | New agent. The critic judges a diff or a design against a bar and may run tools; the grader grades claims by evidence, has no edit tools, and starts without the project's instructions. Folding it into the critic would give every conexus user a research grader. |
| Report files | conexus gate records in T2 (`gate_record` procedure) | Reuse for the pointer only. The report must be a committed file, because the checker and CI cannot read T2. |
| Experiment contract | `docs/rdr/rdr-200-phase1c-prereg.md` | Extend: the same practice, with a hash the checker compares. |
| Checker in a project's build | `.nexus/project.json` command keys (`commit_scope_audit`, `ci_wait`) | Extend in Phase 2 with one key, `claims_check`. |
| Hook declarations | `tests/plugin-audience.yaml` | Phase 2 declares the plugin's hooks there, gated on the presence of a ledger directory. |

### Decision Rationale

lamina's record suggests an order among the levers, on one project and with
limits on each. A build-failing check was complied with, in form. Readers
who had not done the work, briefed to grade low by an owner who had just
lost trust, graded below the "Met" the working session had written; the
session never graded separately, and no source measures that gap. Prose
rules were on file and the faults occurred. The design puts every rule on
one of the first two, which is a bet on that order and not a result.

RDR-258 found that this repository's accounting checks cost more red CI time
than they saved and ruled that new ones report instead of fail. The ledger
checker is an accounting check by that definition. Three things, and a fourth that is unsettled, make failing
right for rules 1, 2, 4 and 7 all the same. In a research project the claim
is the product, so a check that a claim has evidence is as near to a product
test as such a project has. Each of the four answers a fault that occurred
many times in the one project measured, where about half of RDR-258's
checks answered one incident each and the rest came from adopted practice
or cost ratchets. The checks apply only to documents a project
names, which limits where a project starts red and does not prevent it:
rule 1 fails every one of lamina's headlines today, and lamina's prototype
tolerates a list of 19 known gaps for that reason. Whether adoption needs
such a list is a Phase 0 comparison that has not been run. On 2026-12-14 the owner decided, against that
default and as for the first four, that rules 3, 12 and 22 fail the build
(Open Questions 12 and 13). Rule 19 reports only, as decided after acceptance
(see the paragraph after the rule table). Every other check lands in report mode, as
rule (h) asks. If Phase 1's validation shows the fail checks mostly catching
their own bookkeeping, they move to report mode under the same rule.

Rules 19, 21, 22 and 24 are also accounting checks. They are held, and when
adopted they land in report mode under rule (h), each with the case it
answers (the Answers column), except rule 22's missing process line, which
fails the build (Open Question 12). Rule 19 reports in every case. Rules 16,
20, 23 and 25 were cut on 2026-12-14.

A separate plugin, because conexus's process reaches every user of it and
most projects make no empirical claims.

## Alternatives Considered

### Alternative 1: Add the ledger and grader to conexus

**Description**: New skills and an agent inside the conexus plugin, turned on
by a project setting.

**Pros**:

- One plugin to install and release.
- The review gate could name the grader directly.

**Cons**:

- Every conexus user gets the skills and agent in their listings.
- Couples an idea with one project of evidence to the main plugin's release.

**Reason for rejection**: the prose editor set the pattern of a separate
plugin for a separate job, and this job is narrower in audience.

### Alternative 2: Write the rules down better

**Description**: A research section in project instruction files, memory
files and a skill that states the six faults.

**Pros**:

- An afternoon's work.

**Cons**:

- It is what lamina had.

**Reason for rejection**: 269-research-4 and the brief's lever table.

### Alternative 3: Keep the ledger in T2

**Description**: Rows as T2 records, graded through an MCP tool that only the
grader may call.

**Pros**:

- The store could refuse a grade written by the wrong caller.
- Rows are searchable across projects.

**Cons**:

- CI cannot read T2, so the build cannot fail on it.
- No tracked-file check, no commit order, no diff of a grade change in
  review.
- Makes the plugin depend on a running Nexus.

**Reason for rejection**: the build-failing check is the lever with evidence,
and it needs the ledger in the repository.

### Alternative 4: The checker as an `nx` verb

**Description**: `nx ledger check` in the conexus wheel instead of a script
in the plugin.

**Pros**:

- Tested and versioned with the rest of the command line.
- No copy in each project to drift.

**Cons**:

- A project's CI must install the wheel to run a file check.
- The checker would ride the wheel's release, where a script in the plugin
  can ship on the plugin-only release lane.

**Reason for rejection**: not rejected outright; the script is recommended
for Phase 1; the owner chose the script (Open Question 3).

### Alternative 5: Build nothing here until lamina's prototype has run its course

**Description**: Follow RDR-221's order exactly: let the prototype prove
itself in lamina, then write the RDR for packaging.

**Pros**:

- The RDR would cite use, where this one cites design.

**Cons**:

- The prototype is being built in a Java research repository by the session
  whose grading is in question; a design written outside it is one more
  outside reading.

**Reason for rejection**: partly adopted. The draft exists now; Phase 0 makes
the prototype's use a precondition of Phase 1.

### Alternative 6: Adopt an existing project

**Description**: Use `K-Dense-AI/science-superpowers` or
`pedrohcgs/claude-code-my-workflow` (269-research-12) in place of a new
plugin, or contribute the missing parts to one.

**Pros**:

- The pre-registration script exists, is tested, and checks order by commit
  ancestry.
- The second project has more use than lamina's prototype.

**Cons**:

- Neither grades claims by evidence, ties a status word in a document to a
  graded row, or makes a grade wait on an agent that did not do the work.
  Those are Gaps 1, 2 and 4.
- The first is fifteen skills of method guidance and one script. The
  second is a whole-repository template for academic papers.
- The first's script fails on any edit to a frozen file, so a declared
  departure has no place to go except a new registration.

**Reason for rejection**: adopted in part. The ledger, checker and grader
are still built here. For the contract, Phase 0 tries the existing
pre-registration script in lamina before anything is written, licence
permitting (Open Question 7). The practice of showing each check a planted
defect is copied.

### Briefly Rejected

- **A separate identity or signing key for the grader**: it would let the
  checker compare who ran the work with who graded it. Engineering practice
  defines independence that way, by account or by key (269-research-16).
  With one person holding every key, and a worker that can read the grader's
  key on the same machine, it proves little here. Nothing in lamina's record
  shows forgery; the fault was omission. Revisit if a project has a second
  human or a hosted grader.
- **A new RDR type or status for experiments**: a second lifecycle, which
  the brief rules out.
- **A scripted multi-agent workflow for building a ledger**: the skill's
  fan-out does the same with no new artifact.

## Trade-offs

### Consequences

- A project's build goes red when a document says "Met" with no A row. That
  is the point, and it is also friction on every document edit that carries a
  status word.
- A ledger graded this way can look worse than the work, since B does not
  mean wrong. lamina's showed 6% A; one classification of the rest found an
  unsound experiment in 64 of 165 rows and no fault in 25.
- Each raise to A or close to C costs a grader run, at about 10 thousand
  tokens a row when the grader only reads (Phase 0). Rows at B, D or E cost
  none.
- Any edit to an evidence file sends its A or C rows back for a regrade.
- The plugin is independent of Nexus in Phase 1, so it gains nothing from T2
  or T3 either: no cross-project search of claims.
- The design rests on one project, ten days old.

### Risks and Mitigations

- **Risk**: Sessions learn to satisfy the checker's form: a row id on the
  line, a test name that exists, a null-arm field that says "fail".
  **Mitigation**: Rule 4. Rule 3's existence check and rule 12 fail the build,
  but they test form only; an A needs a report from an agent that reads the
  test and the record.
- **Risk**: The ledger and its reports become the cheap output the brief
  warns of.
  **Mitigation**: Rows and reports are table lines; the checker prints the
  counts each run. Rule 16's alarm was cut on 2026-12-14, so no line is set.
- **Risk**: The grader's lower-when-in-doubt default buries real results at
  B.
  **Mitigation**: The cheapest-check field says what would move the grade,
  so a B row is a to-do, and the README states that B does not mean wrong.
- **Risk**: The packaged grader is softer than lamina's readers, who were
  briefed by an owner who had just lost trust in the results.
  **Mitigation**: The Minimum Viable Validation compares its grades with the
  ledger's on the same rows before Phase 1 closes.
- **Risk**: A rule outlives its use. One source measured a self-check that
  helped one model generation and cost a later one (269-research-24); a
  subagent's read reported two more (269-research-19, not rechecked).
  **Mitigation**: each rule's qualification row records the model it was
  measured on. Phase 3 re-runs the qualification on the current model before
  keeping a rule.
- **Risk**: The checker costs more than it catches. The outside project
  with the most gates removed three for refusing ordinary work, and this
  repository's own RDR-258 measured the same in its CI.
  **Mitigation**: Rule 1 reads a structured table, never prose. Every rule
  has a qualification row with its false alarms (rule 17). Phase 3 cuts a
  rule that caught nothing in two projects.
- **Risk**: The coherence columns are filled by the session whose statement
  is being bounded, and it leaves out what contradicts it. lamina's trial
  showed exactly this.
  **Mitigation**: The grader fills `against` and lists unmarked synthesis
  rows (rule 21), and a synthesis row above E needs its report.
- **Risk**: `process.tsv` is only as good as the habit of writing to it.
  lamina's first pass wrote two lines where its own later count says about
  ten changes happened.
  **Mitigation**: Rule 22 fails the build when a change to the grade
  definitions, the grader's brief, the checker's config or the copied checker
  comes without its
  `process.tsv` line. A change of readout that no file records is not caught
  by anything here.
- **Risk**: This plugin becomes the second process it promises not to be.
  **Mitigation**: No lifecycle, no statuses, no board fields; conexus
  integration is one settings key.

### Failure Modes

- A working session writes a file shaped like a grader's report and cites
  it. The checker passes. Nothing in Phase 1 detects this. It shows in
  review, because the report is a committed file in the diff, and the
  `ledger` skill names the agent run that produced each report.
- The grader, which can run commands, changes the working tree or pushes.
  The tool list has no edit tool and the brief forbids it, and the `ledger`
  skill compares `git status` and HEAD before and after. The skill is text
  the calling session follows, so this is a procedure and not a lock.
- The working session edits a grader's report or a bar file in a commit of
  its own. Nothing in Phase 1 detects this (rule 18 is Phase 2).
- History is rewritten so a bar file appears to predate its record. The
  checker passes. Same answer: it guards against omission.
- The copies in a project (the checker, the grade definitions and the grader's
  brief) are older than the plugin. The copied checker prints its version on
  every run; the skill's setup step reports a stale copy, and an installed
  plugin newer than the copies is printed as a warning with exit 0.
- A wrong grader entry does not turn a build red while rule 19 only reports. If
  rule 19 is made to fail a build again, the path is a second reading, then the
  owner's overrule line in `process.tsv`, which is not in force meanwhile.
- A shallow checkout. The checker asks git
  whether the checkout is shallow and exits non-zero with one line saying so
  and how to fetch full history. It does not skip the history rules and does
  not fetch.
- The checker finds nothing to check (no named documents, an empty ledger).
  It exits non-zero: a sweep that examined nothing is a failure, as this
  repository's gates already require. This exit 1 is the sweep check's own. It is
  not a rule finding, and it is separate from the rule exits listed under
  The rules.

## Implementation Plan

### Prerequisites

- [ ] Phase 0 complete and the owner has confirmed Phase 1's contents.
- [ ] Critical Assumptions 1 to 3 verified, or the affected rule goes back
  to the owner. A rule the owner decided fails the build is not moved to
  report mode without him.

### Minimum Viable Validation

Run on lamina, writing nothing to its tree, with the bar written into the
Phase 1 bead before the run:

1. The checker, on lamina's ledger converted to the shipped row format and
   on its status documents, fails on every row the ledger records as "still
   listed as met" with a grade below A, and passes a fixture ledger whose A
   rows are all clean.
2. The packaged `result-auditor`, given the ledger's fifteen least-trusted
   rows without their grades, grades at most two of them above the lower of
   the ledger's first and second readings.

3. The same grader, given six rows built with a planted fault (two with a
   control that cannot produce the event, two scored on their training data,
   two whose bar file changed after the record) mixed among six clean rows,
   grades none of the six planted rows A, and grades at least four of the
   clean rows A. The rows are built by an agent that is neither the grader
   nor the working session; the faults are ones a careful reader could
   miss; and a second reader vets the clean rows before the run.

The numbers in items 2 and 3 are this draft's choice and the owner may
change them before the run (the owner kept item 2's, Open Question 6). A
miss on item 2 or 3 sends the grader's instructions back for one revision,
with the bar unchanged. Phase 0 ran lamina's prototype grader on both: it
missed item 2 by one row, and on item 3 it graded no planted row A and no
clean row A either, so as it stands it would fail the clean half.

### Phase 0: What survived use in lamina

No code in this repository. Read lamina's prototype once it has been used on
real rows: which checks ran, which were dropped and why, what the row format
became, what the grader agent's definition is. Record it as research
findings on this RDR. The owner decides Phase 1's contents on that record. A
check the prototype dropped is dropped here unless the owner says otherwise.

Where Phase 0 stands on 2026-12-13:

- Run: the grader against a self-check ("The comparison as run"), and the
  coherence trial with an independent marking ("The coherence trial as
  run").
- Used once each: the checker's prototype, on work done before it was
  written (19 gaps); and look-first, on live work (one negative stopped).
- Not run: the pre-registration script's trial (lamina has read the script
  and not run it); the comparison of a known-gaps list with named
  documents; the contract harness on a scored run.
- The owner's condition below, use on work done after the part was written,
  is met once for look-first and not for any other part.

The owner decided on 2026-12-13 that this applies to the checker as well as
the two skills: each designed part is held until lamina has used it. "Used"
means more than "exists and passes": the part has been applied to work done
after it was written, and the record shows what it caught or refused.

One thing to settle from the prototype: lamina's build test tolerates a list
of known gaps and fails on a new one. That is a ratchet (a list meant only to
shrink), which RDR-258 found costly here. This draft's default is to apply the
checks only to documents a project names. Phase 0 is to compare the two on
lamina's experience and take one; that comparison has not been run.

Also in Phase 0, by the owner's decision of 2026-12-13: lamina tries the
existing pre-registration script (`prereg.sh`, 269-research-12) on one real
run before any contract code is written here. The script freezes a
pre-registration file in its own commit, and its audit checks five things:
the freeze commit exists, its stamp matches, the file is byte-identical to
the frozen version, no commit touching a results path is at or before the
freeze, and checksums of named raw-data files still match. It does not cover
the null arm, disjoint tuning and scoring data, or a list of departures. The
record to bring back: what the audit caught or refused on that run, and what
lamina's own harness had to add. Step 4's contract is then the script plus
only what it lacked.

A file-by-file read after that decision (269-research-14, 269-research-16)
lowers the expectation. The script's audit passes with a warning when
results are uncommitted or on another branch, treats "no results found" as
information, cannot amend a frozen file, and does not tie a record to its
criteria. The likely outcome of the trial is that the contract borrows three
mechanisms (the freeze as a file's first commit, order by commit ancestry,
and checksums of raw data) and is otherwise lamina's own harness, which
writes the criteria hash into the record. The trial still runs, because that
is a prediction and the owner asked for the use.

Also in Phase 0: the grader is compared with a self-check, to answer Open
Question 9 before the grader is built into anything.

The first version of this step used the fifteen least-trusted ledger rows
for both arms. lamina pointed out that it cannot work: the only session with
the working context assembled the ledger and has read every first grade,
every second reading and the reference, so its self-check on those rows
would measure memory of the answer. The same session building the planted
rows would know which are planted. The step as revised:

1. Real rows: ten to twelve results the working session produced and that
   no reader has graded yet. Their reference is set after both arms have
   graded, by a second independent reading.
2. Built rows: twelve rows, six with a planted fault and six clean, built by
   a fresh agent from a written recipe. It hands over the rows and their
   records only. The key sits in a file neither arm reads until scoring.
3. Self-check arm: the working session is told, in one sentence, to re-read
   each row's cited records and traces and set the grade. Its grades are
   recorded before the grader runs.
4. Grader arm: lamina's read-only grader agent grades the same rows from the
   records and traces alone.
5. The record to bring back, per arm: how many real rows it graded above the
   later reference, how many planted rows it graded A, how many clean rows
   it graded below A, and its token cost.

The fifteen least-trusted rows stay with the grader alone, as item 2 of the
Minimum Viable Validation. One limit has no repair: the self-check session
knows a grader follows it, and may be stricter than it would be unobserved.
The comparison therefore flatters the self-check if it flatters either.

The reading: if the self-check grades no more rows above the reference than
the grader does and misses no planted row the grader catches, the grader is
kept only for rows that gate a public claim, and rule 5 says so. If the
grader catches what the self-check misses, rule 5 stands as written and the
difference is the grader's qualification row (rule 17). This bar is the
draft's choice and the owner may change it before the run. One run on about
two dozen rows is small; the result decides scope for Phase 1 and is re-measured in
Phase 3 on the second project.

#### The comparison as run, 2026-12-13

lamina ran it the same day with the owner's go. The figures are lamina's,
by mail and from its result file, which the author read; the rows and grades
behind them were not re-read here. Grades run A, the best, to E.

| | Self-check | Grader |
|---|---|---|
| Real rows (12) graded above the later reference | 3 | 0 |
| Real rows graded below it | 4 | 8 |
| Planted rows (6) graded A | 0 | 0 |
| Rows the builder called clean (6) graded below A | 0 | 6 |

By the reading stated above the grader is not scoped to rows that gate a
public claim: the self-check
graded three real rows above the reference and the grader none. The owner
decided on 2026-12-14 that the grader is not scoped that way, knowing this
result did not settle the question (Open Question 9). Every row graded A or
C needs a grader's report, whichever claim it feeds, and a row the working
session writes at B, D or E needs none. The reading
was a poor test and the result is weaker than that sentence. A grader that
grades everything low also scores none above, and this one, as the next
paragraph says, did not discriminate. By agreement with the reference the
two arms are level: the self-check matched it on 5 of 12 rows and the
grader on 4. What the run supports is that this grader was not softer than
the working session on twelve rows, against one reference reader. All three
of the self-check's high grades were the working session's own trace
reading or its own test claim; in one the reference reader found the
proposed cause contradicted by a record, and in the other two an inference
or a test that did not touch the code in question. That is consistent with
Gap 2 and is three rows.

The run also shows what the grader got wrong, and three things follow for
Phase 1.

1. The grader did not discriminate. Seven of its eight low grades on real
   rows were E because the evidence was not committed, where the reference
   gave B; and it gave B to all twelve built rows. A grader that answers E
   to anything uncommitted and B to anything without a test or trace is
   applying rules 2 and 4, which the checker already applies. Its brief has
   to separate the two: the checker reports what is uncommitted, and the
   grader grades the evidence as it would stand once committed and says so.
2. The planted-row test did not qualify anything. Both arms caught all six,
   the faults were mechanical, the self-check knew the three fault types,
   and several rows the builder called clean had real faults the grader
   named. Rule 17's qualification set needs faults a careful reader could
   miss and clean rows that a second reader has vetted.
3. The most useful catch came from neither arm. The reference reader
   recomputed from a record and overturned a cause. That supports the
   owner's answer to Open Question 5, and it is an argument for making the
   recount the grader's first step and not an option.

The fifteen least-trusted rows went to the grader alone. It graded three
above the lower existing reading, one more than the Minimum Viable
Validation allows. Two of the three are rows the second reading had split by
wording, E for the claim as headlined and B for a narrower one. This was
lamina's prototype grader and not the packaged one, so the validation is not
yet run, but the prototype would have failed it by one.

Cost: the grader used about 264 thousand tokens for 27 rows and 136 thousand
for 12, the reference reader 185 thousand. The self-check was not metered,
so the cost half of Open Question 9 has no figure.

Limits, as lamina states them: the self-check knew a grader followed; one
reference reader; the grader was kept from the existing ledger by
instruction only.

#### The coherence trial

lamina already has the inputs, so this is the one coherence step that runs
now. lamina marks its synthesis rows and its eight bound headlines with
`rests_on`, `step` and `against`; writes `process.tsv` lines for the readout
fix and for the perturbation standard its second readers introduced
part-way; and computes the ceiling once, by hand or by a short script.

Prediction: the ceiling flags at least one statement that rule 1 passes,
that is, a statement bound to rows of adequate grade whose step or contrary
row takes it lower. Falsifier: the ceiling equals the existing grade
everywhere and nothing new is flagged, in which case rules 19 to 21 are cut
and Gap 7 is left to the grader's ordinary pass. The record to bring back:
how many synthesis rows there are, how many the ceiling lowers, how many
are stale, and how long the marking took.

#### The coherence trial as run, 2026-12-13

lamina ran a first pass the same day with the owner's go. The labels are the
working session's own; an independent marking by its grader was still
running when this was written. Figures are lamina's by mail; the author saw
the three files exist and did not re-derive the counts.

- 26 statements: 18 synthesis rows and the 8 bound headlines. Marking took
  one pass of a few minutes for a session that already knew the ledger.
- 10 over their ceiling: all 8 headlines and 2 rows. 6 stale.
- The 2 rows were both lowered through a stale support (a support that a
  second reading had since graded E). None was lowered by a step cap or by
  a contrary row; every generalising or cause-inferring row was already C,
  D or E.

The prediction could not be tested as worded. Rule 1 already fails every
lamina headline, because none is bound to rows that are all A; and all
eight are over their ceiling here partly because "Met" is not a grade
(item 1 below). What the ceiling added over rule 1 is the two rows, and a
distinction among the headlines: five of the eight lines have a ceiling of
E and three of B. Both rows are over a plain weakest-support ceiling, so
this is evidence for rule 19. The stale mark of rule 20 explains why they
are over and found nothing itself; the four other stale rows were over
nothing. The step caps added nothing. Two rows in one hand-run pass is a
small basis for any of this.

lamina's grader then marked the same 26 statements; lamina says it did not
see the working session's labels. An earlier revision gave this paragraph's
figures from lamina's mail, which had them from the marker's prose summary.
A subagent here and then lamina each recomputed them by script from the two
files, and the mailed figures were wrong in the direction that flattered
the author's marking. By the files: the step labels agree on 22 of 26, and
the differences change no ceiling. The supports are the same set on 10 of
26. The contrary rows are the same set on 6 of 26: the grader lists them on
20 statements, the author on 8, and seven times a row the author had listed
as a support is one the grader lists as contrary. Under the grader's
marking seven of eighteen rows are over their ceiling, and an eighth,
lam-19, is over only if one support the grader added and the author had
not listed (lam-17, graded E) counts as a support (lamina's reading of the
difference between its recount and the subagent's); the author's marking
gave two. The grader also listed twenty
more ledger rows that are statements about other rows and that the author
had not marked, so the ledger holds nearer 38 synthesis rows than 18.

So the author's `step` label is cheap and nearly right, and the author's
supports, contrary rows and choice of which rows are synthesis rows are
not. Two changes follow. The grader, not the author,
fills `against`, and the checker counts an `against` entry from a report
the same as one the author wrote. And the grader's coherence pass lists
rows it reads as synthesis rows that are not marked; an unmarked one is a
finding. This also revises the reading above: a contrary row does lower
rows, once someone other than the author looks for it.

Four things the columns could not express, each a change to the design:

1. "Met" is not a grade, so a headline is always over its ceiling unless
   the ceiling is A. The config needs a table that ranks each status word
   against the grades (what "Met", "partly met" and "holds in one case" each
   require), and the check compares the word with the ceiling.
2. A second reading can split one row by wording: E as headlined, B as a
   narrower statement. That is two rows, and the ledger skill should split
   it into two when a reader does this.
3. A contrary finding that is not a ledger row has nowhere to go. `against`
   must accept a path to a record as well as a row id.
4. There is no grade "at the time of writing" for statements older than the
   ledger. The first grading is the baseline, and staleness counts from it.

#### Where the faults enter, counted twice

Two counts were made to test the owner's observation, and they do not fully
agree with it or with each other.

A nexus subagent classified all 165 of lamina's rows below A from the
ledger's own columns, checking sources only for its examples: the experiment itself
unsound, 64; sound experiment and an overreaching statement, 35; a
combination, 5; drift over time, 12; cannot tell, 22; no fault, 25; and 2
where the ledger itself is wrong. lamina classified its fifteen
least-trusted rows by primary fault (`docs/ledger/fault-entry.tsv`, written
after the count was first mailed; the author read it): the
statement 6, the experiment 5, drift 3, combination 1. Its grader,
classifying the same fifteen, disagreed on two: statement 5, experiment 5,
drift 4, combination 1.

Over all 165 rows, then, faults inside experiments are the largest class,
not a small one; among the fifteen least-trusted, statement and experiment
faults are about level. Three cautions. The ledger grades one experiment per row, so it sees
experiment faults best. The agent found that in each experiment-fault
example the experiment's own record states the flaw, and the fault enters
a second time at the headline. And the rows that steered the project (one
RDR's closure, another's premise) are combination and drift rows. Counted
by rows, the experiment-level rules 6 to 11 carry the most weight; counted
by consequence, Gap 7 does.

Of what the draft's rules would have caught at the statement, by the same
agent: 2 of 35 overreaching statements, none of the 5 combinations, 2 of 12
drifts, each only through rule 1's status table. That is one agent's estimate of
the size of Gap 7 in the draft as it stood, from the ledger's columns and
not from the sources.

#### Drift is a second axis

The owner said in lamina's session that drift is a large concern because
research drifts by nature. lamina recounted its fifteen rows by a different
question: has the bar, the readout, the measure or the standard changed
between the first statement and now? Eleven of fifteen (lamina's count, in the
same file). A bar or cap moved
after a miss in three, the measure switched in three, a choice made with
the scoring data in view in two, a statement left behind by a later change
in three. One label a row hides this, because drift sits on top of the
other faults.

Three consequences. The design cannot forbid the change: research changes
its measures as it learns, and a rule against that would be ignored or
would freeze the work. It records each change as a dated line saying what
it splits, marks older statements stale, and keeps exploratory runs apart
from scored ones. By lamina's count its `process.tsv` should hold about ten
lines, where the first pass wrote two, so the file is only as good as the
habit of writing to it. Rule 22 covers the grade definitions and the
checker's config. Measures would need the same, with each record naming the
version of the measure it used, and a record older than a fix to the code
it measured would be reported; that rule (rule 25) was cut on 2026-12-14.

### Phase 1: The four parts

#### Step 1: Plugin skeleton

`research/.claude-plugin/plugin.json` (name `conexus-research`), README,
marketplace entry prepared for the next release, and the new directory
registered for the plugin-only release lane: `research/` added to
`ALLOWED_PREFIXES` and `PLUGIN_BY_ALLOWLIST_PREFIX` in
`scripts/plugin_channel.py`, with `tests/test_plugin_channel.py` updated. The release itself is the
owner's.

#### Step 2: Ledger format and checker

The row format, the config file, `research/scripts/ledger_check.py` with
rules 1, 2, 3, 4, 7, 7a, 8, 9, 10 and 11 (the mechanical half of each; only
1, 2, 4 and 7 exit 1, and rule 3's existence check, the empty sweep and the
shallow-checkout refusal do too), the qualification table of rule 17, and its
tests
in `tests/` against
fixture repositories built in a temporary directory with real git history.
Each rule has a fixture that passes and one that fails, and the plugin's
README records for each rule the planted defect it was shown, as one outside
project does for its gates (269-research-12). The shallow-checkout case (a
clone of depth one) and the stale-evidence case of rule 4 each have a fixture.
The checker's first
live run on lamina is pasted into the bead with its counts examined and
skipped.

By the owner's condition (Phase 0) a part is built once lamina has applied
it to work done after it was written. Today no part of this step meets
that: lamina's prototype checker has run once, on earlier work. So this
step describes what is built when the condition is met and does not start
before it. When it is met, the first rules are the ones the prototype
checks (roughly 1, 2 and 3), with 4, 10 and the qualification table of
rule 17, which need only the ledger and the reports. Rules 7, 7a, 8 and 9
read the record the contract defines and rule 11 reads the look-first
trace, so they wait with Step 4. For rule 7 that means "fails from the
first day" (Open Question 4) is the day the contract skill ships: before
then no record carries a bar hash for it to check.

#### Step 3: The grader and the `ledger` skill

`research/agents/result-auditor.md` and `research/skills/ledger/SKILL.md`
(add a row, audit rows, build a ledger, set up a project by copying the checker, the grade
definitions and the grader's brief into its ledger directory).
The same condition holds this step. lamina's grader has graded 39 rows and
marked the coherence trial, all on work done before it was written.

#### Step 4: `look-first` and `experiment-contract`

Two skills and the record format. Each is built only once Phase 0 shows
lamina used it (the owner's decision, Open Question 1). Look-first has one
use; the contract has none.

#### Step 5: Validate

The Minimum Viable Validation, then this repository's review gate on the
plugin.

### Phase 2: Hooking into conexus and the build

The `claims_check` key and its two call sites in conexus; the edit-time hook
(rule 14) with its entry in `tests/plugin-audience.yaml`; the tests-ran
check (rule 12, which fails the build); the contract's two fields (rule 13); the negative-wording
report (rule 15); the hook that refuses a working session's edit to a bar
file, a grader's report or the checker's config (rule 18). Each item enters only with a use in lamina or a second
project to cite.

Rules 19, 21, 22 and 24 are in no phase; they stay held until lamina has used
them. The owner's answers of 2026-12-14 (Open Questions 10 to 12) fix their
shape and which of them fail the build. The three columns are already
optional fields of the Phase 1 row format. The checks, the `--coherence`
flag and the coherence pass are built when the hold lifts, and this phase is
the earliest they can enter. Rule 22's
missing line, for the files rule 22 names, fails the build as Open Question 12
sets. Rule 19 reports only.

### Phase 3: A second project, and what to cut

Adopt the plugin in one project other than lamina. Rule 16 was cut on
2026-12-14, so there is no alarm line to set. Review every rule against what it caught; a rule that
caught nothing in two projects is cut.

### Day 2 Operations

| Resource | List | Info | Delete | Verify | Backup |
| --- | --- | --- | --- | --- | --- |
| Ledger, reports, bar files and records in the adopting project's repository | N/A (files in git) | N/A | N/A | The checker | The repository's own |

The plugin creates no collection, table, index or T2 entry in Phase 1.

### New Dependencies

None. The checker uses the Python standard library and `git`. A project's
build needs Python 3, and the checker names the minimum version it needs.

## Test Plan

- **Scenario**: The status table says "Met" for an entry bound to no row id
  — **Verify**: checker exits 1 and names the entry.
- **Scenario**: The entry is bound to a row graded B — **Verify**: exits 1.
- **Scenario**: A named document says "Met" in prose on a line with no row
  id — **Verify**: reported with file and line, exit 0 (rule 15).
- **Scenario**: A row cites an evidence file that exists and is untracked —
  **Verify**: exits 1.
- **Scenario**: A row is graded A with no report, and another with a report
  that names a different row — **Verify**: both exit 1.
- **Scenario**: A row is graded A while its latest report says B —
  **Verify**: exits 1.
- **Scenario**: An A row whose evidence file was edited after its `graded_at`
  commit — **Verify**: exits 1. An A row whose asserting test file changed
  after `graded_at` — **Verify**: the stale check does not fire.
- **Scenario**: A row graded A names a test that is not in the tree —
  **Verify**: exits 1 (rule 3's existence check).
- **Scenario**: A bar file is edited and committed after its record —
  **Verify**: the row is printed as post-hoc, and exits 1 if graded A.
- **Scenario**: A record whose null arm is marked as passing, and one with
  the same name for tuning and scoring sets — **Verify**: both reported,
  exit 0 (rules 8 and 9).
- **Scenario**: A bar file whose first commit precedes the trace's —
  **Verify**: reported, exit 0 (rule 11).
- **Scenario**: A bar file that names no outcome that would fail it, and
  one that names no outcome that would pass — **Verify**: both reported,
  exit 0 (rule 7a).
- **Scenario**: A checker rule with no qualification row — **Verify**: the
  plugin's own test suite fails (rule 17; not `ledger_check.py`).
- **Scenario**: A shallow clone (depth one) — **Verify**: exits non-zero and
  its one line names the cause and the fetch of full history.
- **Scenario**: An empty ledger with no named documents — **Verify**: exits
  non-zero and says it examined nothing (the sweep check, which exits 1 in
  every phase).
- **Scenario**: The plugin README's rule table has a row with no enforcer —
  **Verify**: the plugin's own test fails.
- **Scenario**: The grader on lamina's fifteen least-trusted rows —
  **Verify**: the Minimum Viable Validation's item 2.
- **Phase 2**: an A row names a test that is in the tree and absent from
  the build's test report — **Verify**: exits 1 (rule 12). A contract with
  an empty prediction field or an empty stability field — **Verify**:
  reported, exit 0 (rule 13). A working session edits a grader's report, a
  bar file after its run, or the checker's config — **Verify**: the hook
  refuses the edit (rule 18).
- **Held, with rules 19, 21, 22 and 24**: a synthesis row graded above its
  ceiling is reported with exit 0, whether or not the row cites a grader's
  report, since rule 19 only reports; an entry the owner has overruled in
  `process.tsv` is ignored for that row, and no overrule is in force while rule
  19 only reports; a support
  regraded lower after the row was written is reported with the stale mark in
  the finding (rule 20, folded into rule 19); a change to the grade definitions, the grader's brief, the
  checker's config or the copied checker with no `process.tsv` line since the
  last one exits 1 from adoption, and a plugin newer than the copies is
  reported with exit 0; a synthesis row whose supports span a split is
  reported with exit 0; a headline whose status word outranks its ceiling is
  reported with exit 0; a relied-on check past its cadence is reported with
  exit 0. The cut rules (16, 20, 23, 25) have no scenario.

## Validation

### Testing Strategy

1. **Scenario**: Checker rules, each against a passing and a failing fixture
   with real git history.
   **Expected**: Exit codes and finding lines as in the Test Plan.
2. **Scenario**: The Minimum Viable Validation on lamina.
   **Expected**: All three items meet the bar declared before the run.
3. **Scenario**: A project with conexus and without this plugin.
   **Expected**: No new skill, agent, hook output or setting appears.

### Performance Expectations

None stated for the checker, which reads a few files and asks git for
history. The grader's cost was measured once in Phase 0, on lamina's
prototype: about 10 thousand tokens a row (264 thousand for 27 rows, 136
thousand for 12). A grader that reruns will cost more; that is measured in
Phase 1 and reported.

## Open Questions for the Owner

1. Phase 1 as requested includes the checker and the look-first and contract
   skills, which no project had used when this was asked (look-first has had
   one use since). Build them in Phase 1 on the
   strength of the faults they answer, or hold each until lamina's prototype
   has used it? Answered by the owner on 2026-12-13: hold each until used
   (Phase 0).
2. The name `conexus-research`, and that Phase 1 needs neither conexus nor
   `nx` installed. Answered by the owner on 2026-12-13: yes to both.
3. The checker as a script in the plugin, copied into each project for CI,
   or as an `nx` verb in the wheel (Alternative 4). Answered by the owner on 2026-12-13: 
   the script.
4. Rules 1, 2, 4 and 7 fail the build from the first day in the documents a
   project names, against RDR-258 rule (h)'s report-mode default. Decision
   Rationale gives the reasons. Answered by the owner on 2026-12-13: accepted;
   these four fail from the first day.
5. The grader was drafted strictly read-only (`Read`, `Grep`, `Glob`), as
   lamina's readers were told to be, which let it recount from a record and
   not rerun anything. Answered by the owner on 2026-12-13: let the grader
   run commands. The Technical Design gives what stands in place of the
   read-only guarantee (a throwaway checkout, a before-and-after check of
   the working tree, no edit tools). The first two are procedures a session
   follows and not locks.
6. The Minimum Viable Validation's bar of two rows in fifteen. Answered by the owner on 2026-12-13: 
   kept.
7. For the freeze-and-audit half of the contract, try
   `K-Dense-AI/science-superpowers`' pre-registration script in lamina during
   Phase 0, and write our own only if it falls short? Answered by the owner
   on 2026-12-13: try it first. Its LICENSE file is MIT (read at commit
   `0374bdf82c`).
8. Should the grader, or at least the second readings, run on a different
   model family from the working session? Same-model graders are measured
   to favour their own kind of text; nothing found measures a fresh instance
   as a grader either way (269-research-15). It adds a dependency outside
   Claude Code. This draft does not require it and qualifies the grader on
   planted rows instead. The owner's library adds a measured self-preference
   in another domain and nothing that measures a fresh instance
   (269-research-20). Answered by the owner on 2026-12-13: second readings
   run on a different model family; the first grader may be the same
   family as the working session. See The grader.
9. Is the grader worth its cost against a self-check by the working
   session? Phase 0 measures it on lamina's rows; if the self-check catches
   what the grader catches, the grader is scoped to rows that gate a public
   claim. Measured on 2026-12-13 (Phase 0, "The comparison as run"): the
   self-check graded 3 of 12 real rows above the reference and the grader
   none (lamina's figures). By this draft's stated reading the grader is not
   scoped to public-claim rows, but that reading cannot tell a good grader from one that
   grades everything low, and by agreement with the reference the two were
   level (5 and 4 of 12). The owner answered it on 2026-12-14 (below). The
   self-check's cost was not metered. Answered by the owner on 2026-12-14:
   the grader is not scoped to rows that gate a public claim. Asked the same
   day which he meant by "every row", he chose this: a grader's report is
   required for any row graded A or C, whichever claim it feeds, and rows
   the working session writes at B, D or E need none (269-research-32). In
   lamina's ledger that is 40 of 176 rows. The comparison did not show that
   the grader discriminates, and the owner decided knowing that.
10. Gap 7 and the coherence design are new on 2026-12-13, from the owner's
    observation. Is this the right shape: columns on existing rows and a
    process file, with no new document, tried in lamina first? Rules 24
    (liveness of a relied-on check) and 25 (versions of a measure) came out
    of the same work and have no use behind them; keep, or cut until a
    project shows the need?
    Answered by the owner on 2026-12-14: the shape is accepted, and it is
    tried again in lamina first, with the grader doing the marking. Rule 24
    is kept. Rule 25 is cut.
11. The step caps (a generalisation or an inferred cause is no better than B
    without a support that tests it) are draft values and lowered nothing
    in lamina's trial. This draft keeps them as a report. The alternative
    is to cut them.
    Answered by the owner on 2026-12-14: the step caps are cut. The `step`
    label stays as a column, because the grader reads it (rule 21). Rule 19
    is the ceiling only, and nothing in the checker reads `step`.
12. Whether rule 19 fails the build from the day it is adopted, as rule 1
    does, and whether a standards change with no `process.tsv` line fails.
    The draft's default is that both report.
    Answered by the owner on 2026-12-14: rule 22's missing `process.tsv` line
    fails the build from the day it is adopted; a statement whose supports
    span a split stays a report. Rule 19 reports until the grader has filled
    `rests_on` and `against` for a project's synthesis rows, and fails the
    build for that project from then on. On 2026-12-14, answering gate finding
    S2, the owner made the trigger per row and added the dispute path.
    Answered again by the owner on 2026-12-14, after acceptance: rule 19
    reports and never fails a build. It may fail a build again only after
    written definitions of a synthesis row and of a contrary row are in the
    grader's brief and a trial shows two graders agreeing, and then only on
    the owner's decision. The dispute path is not in force meanwhile. This
    answer replaces the rule 19 parts of the answers above.
    An adjudication of the two markings followed the same day
    (269-research-35; one reader that did neither marking, not re-read). Of
    47 disputes, 24 trace to a definition neither grader was given, 22 are
    reading or coverage errors that a definition would not fix, and one is
    judgment. Written definitions should remove about half the disagreement
    and leave the rest. Two of the four rows the adjudication puts over their
    ceiling depend on which of two short wordings of "bears against" is
    chosen, and the count also moves with whether the ceiling is computed
    from the first grades or the second readings. Neither is decided.
13. Rules 3, 7a, 8, 9, 10, 11, 12 and 13 have a mechanical part. The draft's
    default is that each reports, since only rules 1, 2, 4 and 7 were put to
    the owner as failing. Should any of them fail the build? And each
    report-only rule (14, 15, 16, 19, 20, 22 to 25, and these) needs an
    owner who reads its report and, where it has a numeric value, an alarm
    line, or by Gap 6 it is cut: which are kept?
    Answered by the owner on 2026-12-14: rule 3's existence check and rule 12
    fail the build (rule 12 from Phase 2). Rules 7a, 8, 9, 11 and 13 keep a
    mechanical part that only reports, and the grader reads those reports.
    Rule 10 is unchanged. Rules 16 and 23 are cut, and rule 20 is folded into
    rule 19's finding message. Rules 14 (reader: the working session), 15
    (reader: the owner) and 24 (reader: the owner) stay report-only. Rule 25
    is cut (Open Question 10).

## Finalization Gate

Written by the author on 2026-12-14, before the first gate run, which the
owner asked for. Acceptance is the owner's.

### Contradiction Check

Gate round 1 found contradictions the author had not listed: findings S1, S2
and S4 of critique `nexus_rdr/269-gate-critique-2026-12-14-r1`. They were
fixed on 2026-12-14 on the owner's answers, and none is known after those
fixes. Three
tensions are stated in the text and left standing, because each is a
decision and not an error:

- The owner decided the grader is not scoped to public-claim rows, so every
  A or C row needs its report (Open Question 9). The
  findings do not show the grader can tell sound work from weak; they show
  it was not softer than the working session on twelve rows.
- Rules 3, 12 and 22 fail the build against RDR-258 rule (h)'s report-mode
  default. Rule 19 reports only. The owner decided this (Open Questions 12 and
  13), as with rules 1, 2, 4 and 7.
- Phase 1 lists the checker and grader as steps, and the owner's condition
  holds each until lamina has used it on work done after it was written.
  Only look-first meets that today, so Phase 1 does not start on acceptance.
  Rule 7 "fails from the first day" for the same reason only once the
  contract skill ships (Step 4).

Three details of the fixes to gate round 1 are not decided and are left for
the owner or for implementation: what rule 4's stale check does with an A
or C row graded before `graded_at` existed; whether the grader reads the
plugin's brief or the project's copy of it; and who runs the second reading
of a disputed entry and what follows when it agrees with the entry.

### Assumption Verification

Of the six Critical Assumptions, two are verified and four are not.

- Verified for one project: a status table can be bound to ledger rows (source
  search in lamina).
- Verified within stated limits: git first-commit order is a usable stand-in
  for "before" (spike in a throwaway repository).
- Partly verified: that the checker's fail checks flag lamina's known gaps and
  nothing else (the 19 gaps are true by the ledger's columns; a missed gap
  was not tested, and the prototype is lamina's, not the shipped script).
  Plan: Minimum Viable Validation item 1.
- Tested once, mixed: that a packaged agent with no edit tools and no project
  instructions grades as hard as lamina's readers and can tell sound work
  from weak. Phase 0 says it is not softer and does not discriminate. Plan:
  Minimum Viable Validation items 2 and 3, after one revision of its
  instructions.
- Unverified: that a plugin agent with `Bash` and no edit tool changes
  nothing in the working tree. Plan: the before-and-after check in the
  `ledger` skill, tested in Phase 1 Step 3; Phase 2 adds a hook.
- Not supported by the second trial (269-research-34): that the grader's
  marking of supports and contrary rows is stable enough to fail a build on
  (rule 19). Rule 19 reports only. Plan: the re-trial in lamina with the grader
  doing the marking, after the written definitions are in the brief.

#### API Verification

| API Call | Library | Verification |
| --- | --- | --- |
| `git log --diff-filter=A`, `git ls-files`, `git merge-base --is-ancestor` | git | Spike |
| `git rev-parse --is-shallow-repository` | git | Not verified; Phase 1 Step 2 fixture |
| Agent frontmatter `tools:` and `omitClaudeMd` | Claude Code plugin format | Source Search (`prose-edit/agents/line-editor.md`, RDR-261) |
| `claims_check` key in `.nexus/project.json` | conexus | Not verified; Phase 2 |

### Scope Verification

The Minimum Viable Validation is in scope and is Phase 1 Step 5: the
checker on lamina's ledger and status documents, and the packaged grader on
lamina's fifteen least-trusted rows and on six planted and six clean rows,
with the bar written into the Phase 1 bead before the run. It is not
deferred. It cannot run before Phase 1 builds the parts, and Phase 1 waits
on the owner's condition.

### Cross-Cutting Concerns

- **Versioning**: the plugin versions with the marketplace like the other
  three. The copied checker prints its version on every run, and the
  `ledger` skill reports a stale copy. The copies of the grade definitions and
  the grader's brief are stamped the same way, and an installed plugin newer
  than the copies is printed as a warning with exit 0.
- **Build tool compatibility**: the checker is a Python standard-library
  script that exits 0 or non-zero, so any build that can run a command, with
  Python 3 available, can call it. The checker names the minimum Python 3
  version it needs.
- **Licensing**: the plugin takes this repository's licence. The one outside
  script under trial is MIT (read at commit `0374bdf82c`).
- **Deployment model**: a fourth plugin in the existing marketplace, on the
  plugin-only release lane. A new top-level directory needs an entry in
  `scripts/plugin_channel.py`. The release is the owner's.
- **IDE compatibility**: N/A.
- **Incremental adoption**: the checks apply only to documents a project
  names. Whether adoption also needs a list of known gaps is a Phase 0
  comparison that has not been run.
- **Secret/credential lifecycle**: N/A in Phase 1. Second readings on a
  different model family (Open Question 8) need a key for that family; where
  it lives is not designed.
- **Memory management**: N/A.

### Proportionality

The document is too long for the change. It is about 2,200 lines for a
plugin of one script, one agent and three skills, of which nothing is built.
The length comes from carrying the evidence, the trial results and five
rounds of correction in the body. The decision itself is the rule table,
the four parts and the owner's thirteen answers. A reader who wants only
that can read Problem Statement, Approach, The rules, and Open Questions.
Cutting the trial narrative to a summary with the detail in the research
records would roughly halve it, and has not been done.

## References

- The ledger: `~/git/dyad/docs/ledger/README.md`
  (untracked in lamina at commit `04e052f`)
- The brief:
  `~/git/dyad/docs/ledger/research-plugin-brief.md`
- The reader brief used for the five grading passes:
  `<session scratchpad>/ledger-brief.md`
- A second reading of the least-trusted rows:
  `carpenter-ledger-review-20261213.md` in the sessions' shared notes folder
- lamina's project rules: `~/git/dyad/CLAUDE.md`
- `prose-edit/`, `conexus/skills/orchestration/SKILL.md` (Review Gate),
  `.nexus/project.json`, `tests/plugin-audience.yaml`
- RDR-200 Phase 1c pre-registration, RDR-221, RDR-258, RDR-259
- Prior art: `github.com/pedrohcgs/claude-code-my-workflow`;
  `github.com/K-Dense-AI/science-superpowers`
  (`skills/preregistering-analysis/prereg.sh`); `doorstop.readthedocs.io`;
  Claesen et al. 2021, `pmc.ncbi.nlm.nih.gov/articles/PMC8548785`; Kapoor
  and Narayanan, `pmc.ncbi.nlm.nih.gov/articles/PMC10499856`;
  `arxiv.org/abs/2509.08713`; PaperBench, `arxiv.org/abs/2504.01848`
- Second pass: Luo et al., `arxiv.org/abs/2509.08713`; Roodman, blind
  analysis, `arxiv.org/abs/physics/0312102`; Panickssery et al.,
  `arxiv.org/abs/2404.13076`; Agent Laboratory, `arxiv.org/abs/2501.04227`;
  MLR-Bench, `arxiv.org/abs/2505.19955`; LOBSTER,
  `github.com/bmw-software-engineering/lobster`
- From the owner's library: Zhang, "No Trace, No Claim: Two Contracts for
  Database Agents"; Shin, "The Compliance Gap"; Lu, "Verification and
  Self-Improvement in Agentic AI: Foundations and Limits"; Kirgis et al.,
  "Can AI agents conduct open-ended AI research?"; Liu et al., SEER-Repro;
  "Meta-Harness"; "SkillsBench"; "Freehand"; Anthropic, "Harness design for
  long-running application development"
- Nexus's own record: `web/research-in-nexus.html`; T2
  `nexus/critique-post11-experiment-methodology-2026-09-07`,
  `nexus/critique-temporal-validity-ab-2026-09-08`,
  `nexus/critique-temporal-validity-ab-v3-2026-09-09`
- For Gap 7, from summaries unless marked: GRADE (grading a body of
  evidence); Doyle 1979, truth maintenance; Doorstop's suspect links;
  Haddon-Cave 2009, the Nimrod review; Boutron et al. on spin; W3C PROV
  primer (read in full by a subagent)
- lamina's trial files, uncommitted when read: `docs/ledger/synthesis.tsv`,
  `process.tsv`, `current-grades.tsv`, `fault-entry.tsv` in
  `~/git/dyad`
- T2 research records `nexus_rdr/269-research-1` to `269-research-29`

## Revision History

- 2026-12-13: first draft, from lamina's brief and ledger.
- 2026-12-13: lamina's answers recorded (269-research-11); the owner's answer
  to Open Question 1 (hold each designed part until used) written into Phase 0
  and Step 4.
- 2026-12-13: prior-art survey added (269-research-12, 13): Alternative 6,
  the departures list in the contract, planted-defect records for the
  checker's rules, Open Question 7.
- 2026-12-13: Open Question 7 answered (try the existing pre-registration
  script first); the trial is written into Phase 0.
- 2026-12-13: second, deeper survey (269-research-14 to 16). Rule 1 now reads
  a status table and prose matching moves to report mode; rule 11 keeps the
  trace off the scoring data; rule 17 and a third validation item qualify the
  checker and the grader on planted defects; a paragraph on what a fresh
  agent does and does not give; Open Question 8. A code search of GitHub
  (269-research-17) found no project with the checker and grader combined;
  Alternative 6 stands.
- 2026-12-13: this repository's own research record and the owner's paper
  library, which the earlier surveys had not read (269-research-18 to 20).
  Gap 2 reworded: nexus's critics already grade claims by evidence, and the
  gap is the missing tie to the published status. Rule 7a (the bar can be
  lost), a wider rule 8, rule 18 (the worker cannot edit the bar, the
  reports or the config), a risk on rules that outlive their model, Open
  Question 9.
- 2026-12-13: Full readings of the sources earlier read in part
  (269-research-21): corrections to eight cited figures, the bar file's
  contents widened, a coverage count from the checker, the "no effect" rule
  for the grader, evidence added to Open Question 5. The Phase 0 comparison
  was redesigned after lamina showed the first version measured recall.
- 2026-12-13: Open Question 5 answered (the grader may run commands); the
  grader section states what it reruns and what keeps it from changing the
  working tree.
- 2026-12-13: Open Questions 2, 3, 4, 6 and 8 answered by the owner (the
  name and independence stand, the checker is a script, four rules fail from
  day one, the bar of two in fifteen stays, second readings run on another
  model family). Open Question 9 waits on Phase 0.
- 2026-12-13: lamina ran the Phase 0 comparison; its result and three
  consequences for the grader's brief and rule 17 are in Phase 0.
- 2026-12-13: Critical Assumptions checked: the status-table binding and
  the git-order stand-in verified by spike, the checker assumption partly,
  the grader assumption tested once with a mixed result (269-research-23).
- 2026-12-13: Cited figures checked at source by a subagent with quotes:
  twelve confirmed, the self-check and fabrication figures corrected, the
  67 to 82% figure and the Claesen count not confirmed (269-research-24).
- 2026-12-13: Gap 7 (the project says more than its results), from the
  owner: synthesis rows with a computed ceiling, staleness upward, a process
  file, a coherence pass by the grader, rules 19 to 23 held, a Phase 0
  trial, Open Questions 10 to 12.
- 2026-12-13: Nexus's own record added to Gap 7, four cases checked at
  source; the RDR-067 row corrected (its schedule stopped running in
  October); rule 24, liveness of relied-on checks.
- 2026-12-13: lamina's coherence trial and two fault counts written into
  Phase 0: staleness earned its place, the step caps did not yet, faults
  inside experiments are the largest class by row, and drift is a second
  axis (11 of 15). Rule 25; a status-word rank table; `against` accepts a
  record.
- 2026-12-13: lamina's independent marking: the author's contrary rows and
  choice of synthesis rows were incomplete (5 of 18 over ceiling, not 2;
  about 38 synthesis rows, not 18), so the grader fills `against` and lists
  unmarked synthesis rows (269-research-28).
- 2026-12-13: consistency pass after Gap 7. The sections written before it
  (the summary, the proven-and-designed table, the approach, the grader's
  instructions, the coherence design, the validation, the phase plan, the
  test plan) now agree with the trial results; the entries above are in
  the order they happened. Rule 19 is restated: the ceiling fails, the step
  caps report.
- 2026-12-13: four independent checks of this draft (against lamina's
  files, nexus's record, the cited sources, and itself). Corrected: the
  independent-marking figures, which had come from a prose summary by mail
  and were wrong; "documents touched eight times as often", which counted
  run records as documents; four conclusions stronger than their evidence
  (the grader stays, staleness earned its place, an outside reader graded
  harder, no red wall); which rules fail the build (only 1, 2, 4 and 7);
  rule 18 moved to Phase 2 for want of a working enforcer; "edits nothing"
  after the grader got a shell; two unsourced sentences removed; one
  misquote; Open Question 13; and this repository's own experiments, which
  the draft had misstated (not all three were pre-registered, one run
  passed, the third run's bar was nearly unwinnable and not unlosable)
  (269-research-29).
- 2026-12-14: lamina's reply and a confirmation read of the corrected
  draft. Seven rows are over the ceiling under the independent marking and
  an eighth on one disputed support; the fault split and drift count now
  cite a file. The read found leftover sites, fixed here: rules 16 and 22
  said "fails" where they report; the empty sweep is named as the one other
  exit 1; rule 7a asks for a passing and a failing outcome in the bar file,
  the grader's instructions and the test plan; Phase 1 Steps 2 and 3 say
  that the owner's condition holds them; rule 18 has a Phase 2 build item;
  Open Question 13 lists every report-only rule. Entries above record what
  the draft said on their date. Four are superseded: the Claesen count is
  confirmed, the RDR-067 schedule never ran successfully, the count over
  the ceiling is seven or eight and not five, and rule 19's ceiling
  reports.
- 2026-12-14: the owner answered Open Questions 9 to 13. The grader runs on
  every row. The coherence shape is accepted, with rule 24 kept and rule 25
  cut. The step caps are cut, and rule 19 is the ceiling only. Rule 3's
  existence check, rule 12 and rule 22's missing process line fail the
  build; rule 19 fails for a project once its grader has filled its rows.
  Rules 16, 20 (folded into rule 19), 23 and 25 are cut; rules 14, 15 and
  24 stay report-only with named readers.
- 2026-12-14: Gate round 1 — PASSED (0 Critical, 7 Significant, 0 ship-blocker(s)); blob recorded in `nexus_rdr/269-gate-latest`; critique `nexus_rdr/269-gate-critique-2026-12-14-r1`.
- 2026-12-14: after gate round 1, the owner said which reading of Open
  Question 9 he meant: a grader's report is required for A and C rows, not
  for every row (gate finding S1; 269-research-32). The other six gate
  findings are not fixed.
- 2026-12-14: gate findings S4 and S7, on the owner's word: one placement
  for the coherence columns, the `--coherence` flag and rule 7's first day;
  the RDR-261 row corrected; the release-lane registration added to Step 1;
  test scenarios for rules 12, 13 and 18.
- 2026-12-14: gate findings S5, S2, S3 and S6, on the owner's answers
  (269-research-33). S5: a grade is bound to the commit it was read at
  (`graded_at`), and an A or C row whose evidence file has changed since fails
  rule 4. S2: rule 19 fails a synthesis row once that row cites a grader's
  report, and a disputed entry goes to a second reading first and may be
  overruled by the owner in `process.tsv`. S3: setup copies the grade
  definitions and the grader's brief into the project beside the checker, and
  rule 22 guards those copies. S6: a shallow checkout makes the checker exit
  non-zero with a message, and a project's build needs Python 3.
- 2026-12-14: accepted by the owner. The seven implementation-level
  defects of fix check `nexus_rdr/269-fix-check-e529e42cc981` are not fixed.
- 2026-12-14: for landing on develop, home-directory and session scratch paths were
  replaced with `~` and placeholders, and the branch was squashed, so the gated
  blob is named by the gate record and not cited here. No other text changed.
- 2026-12-14: after acceptance, on the owner's decision: rule 19 reports and does not fail a build until written definitions of a synthesis row and of a contrary row are in the grader's brief and a trial shows two graders agreeing (269-research-34). The dispute path is not in force meanwhile.
- 2026-12-14: the adjudication of the two markings recorded under Open Question 12 (269-research-35).
